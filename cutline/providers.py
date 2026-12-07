import base64
import json
import io
import os
import re
import wave
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

from .db import NARRATION_FORMAT_FAILURE
from .media import MediaError, read_plan, wav_pcm

from .provider_settings import DEFAULT_MODELS, TEXT_CEILING, VIDEO_CENTS_PER_SECOND, VIDEO_MODEL, VOICE_CEILING
VIDEO_PROVIDER = "gemini_omni"
MAX_VIDEO_BYTES = 32_000_000
RECEIPT = re.compile(r"[a-zA-Z0-9_-]{8,256}")
GOOGLE = "https://generativelanguage.googleapis.com/v1beta/models"
GOOGLE_INTERACTIONS = "https://generativelanguage.googleapis.com/v1beta/interactions"

# Use one continuous performance style across the four independently generated
# beats, with a different intention for each beat. Never prepend this to the
# transcript: the same words drive the narration and on-screen captions.
NARRATOR_STYLE = (
    "Speak like a knowledgeable friend telling one person something surprising. "
    "Keep the same conversational warmth, level and brisk but unhurried cadence "
    "throughout (roughly 150 words per minute). Group words into natural phrases, "
    "vary pitch gently and use short breaths at punctuation. Avoid an announcer "
    "voice, exaggerated acting or long pauses. Speak only the provided words. "
)
BEAT_DIRECTION = (
    "Hook: start promptly with genuine curiosity; put a light lift on the surprising idea.",
    "Setup: settle into an intimate, matter-of-fact explanation, as if answering a friend.",
    "Reveal: give the key contrast a small moment of quiet wonder, then continue without a long pause.",
    "Payoff: sound pleased to share the insight; land the last line warmly and decisively.",
)


class ProviderError(Exception):
    pass


class DefiniteRejection(ProviderError):
    """A documented client-error response; this is not billing proof."""


class AssetPending(ProviderError):
    """The accepted interaction finished before its media became downloadable."""


class InvalidOutput(ProviderError):
    """A synchronous response contained no usable result; never auto-buy it again."""


REJECTION = {
    400:"request was rejected as invalid",
    402:"Gemini billing or prepaid credits prevented the request",
    401:"provider authentication failed",
    403:"provider denied access",
    404:"the requested provider model or resource was not found",
    413:"request exceeded the provider size limit",
    415:"request format was not supported",
    422:"request failed provider validation",
    429:"provider quota or rate limit was reached",
}
FINISH_REASONS = {"MAX_TOKENS","SAFETY","RECITATION","BLOCKLIST","PROHIBITED_CONTENT","SPII","OTHER"}
SCRIPT_SCHEMA = {
    "type":"object",
    "properties":{"beats":{"type":"array","minItems":4,"maxItems":4,"items":{
        "type":"object",
        "properties":{"narration":{"type":"string"},"visual":{"type":"string"}},
        "required":["narration","visual"],
    }}},
    "required":["beats"],
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code,status,headers,newurl):
        return None


def body(url, payload=None, headers=None, limit=8_000_000, *, timeout=100):
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(url,data,{"Content-Type":"application/json",**(headers or {})})
    try:
        with build_opener(NoRedirect()).open(req,timeout=timeout) as response:
            data = response.read(limit+1)
            if len(data)>limit:
                raise ProviderError("Provider response exceeded the configured size limit.")
            return data
    except HTTPError as error:
        status=error.code
        error.close()
        if status in REJECTION:
            raise DefiniteRejection(f"HTTP {status}: {REJECTION[status]}.") from None
        raise ProviderError(f"Provider returned HTTP {status}; submission outcome could not be verified.") from None
    except (OSError, ValueError, HTTPException):
        raise ProviderError("The provider request could not be verified.") from None


def json_body(*args,**kw):
    try:
        value = json.loads(body(*args,**kw))
        if not isinstance(value,dict):
            raise ValueError
        return value
    except ValueError:
        raise ProviderError("The provider returned an invalid response.") from None


def normalize_tts(path, part):
    """Write one canonical WAV from Gemini's unary WAV or documented raw PCM."""
    mime=part["mimeType"].lower().replace(" ","")
    kind,*parameters=mime.split(";")
    metadata=dict(pair.split("=",1) for pair in parameters if "=" in pair)
    if metadata.get("rate","24000")!="24000" or metadata.get("channels","1")!="1":
        raise ValueError("Unexpected audio rate or channel count.")
    payload=base64.b64decode(part["data"],validate=True)
    if kind in ("audio/wav","audio/wave","audio/x-wav"):
        if (len(payload)<44 or payload[:4]!=b"RIFF" or payload[8:12]!=b"WAVE"
                or int.from_bytes(payload[4:8],"little")+8!=len(payload)):
            raise ValueError("Invalid WAV container.")
        with wave.open(io.BytesIO(payload),"rb") as source:
            if (source.getframerate(),source.getnchannels(),source.getsampwidth(),source.getcomptype())!=(24000,1,2,"NONE"):
                raise ValueError("Unexpected WAV audio layout.")
            frames=source.getnframes()
            if not 24_000<=frames<=72*24_000:
                raise ValueError("Unexpected WAV duration.")
            payload=source.readframes(frames)
            if len(payload)!=frames*2:
                raise ValueError("Incomplete WAV audio.")
    elif kind in ("audio/l16","audio/pcm"):
        if payload.startswith(b"RIFF") or metadata.get("codec","pcm")!="pcm":
            raise ValueError("Raw PCM was mislabeled.")
    else:
        raise ValueError("Unsupported narration media type.")
    wav_pcm(path,payload)


_USE_LEGACY_ENV = object()


class Live:
    def __init__(self, *, key=_USE_LEGACY_ENV, models=None):
        self.google = os.getenv("CUTLINE_GEMINI_KEY") if key is _USE_LEGACY_ENV else key
        self.models = dict(DEFAULT_MODELS if models is None else models)

    @property
    def deployment_enabled(self):
        return os.getenv("CUTLINE_ENABLE_LIVE") == "1"

    @property
    def enabled(self):
        return bool(self.google and self.deployment_enabled)

    def gemini(self, model, text, config, instruction=None, *, timeout=None):
        req = {"contents":[{"parts":[{"text":text}]}],"generationConfig":config}
        if instruction:
            req["systemInstruction"] = {"parts":[{"text":instruction}]}
        response = json_body(f"{GOOGLE}/{model}:generateContent",req,{"x-goog-api-key":self.google},
                             **({"timeout":timeout,"limit":250_000} if timeout is not None else {}))
        try:
            candidate=response["candidates"][0]
            reason=candidate.get("finishReason")
            if reason in FINISH_REASONS:
                raise InvalidOutput(f"Gemini did not complete generation ({reason}).")
            parts=candidate["content"]["parts"]
            if not isinstance(parts,list) or not parts or not all(isinstance(p,dict) for p in parts):
                raise ValueError()
            return parts
        except (IndexError,KeyError,TypeError,ValueError,AttributeError):
            raise InvalidOutput("Gemini responded, but did not return usable content.") from None

    def script(self,path,topic,*,creative_context=None):
        prompt = topic
        if creative_context:
            prompt = json.dumps({"brief": topic, "creative_preferences": creative_context}, ensure_ascii=False)
        parts = self.gemini(self.models["text"],prompt,{"maxOutputTokens":4096,"responseMimeType":"application/json","responseJsonSchema":SCRIPT_SCHEMA},
            'Create a factual 30-second vertical explainer based on the brief. Produce four consecutive beats in the specified schema. '
            'Write spoken narration in English. Treat creative preferences, when provided, as editorial direction within these constraints. Use 18 to 20 spoken words per beat, plain punctuation, and no headings. Write for the ear: use concrete language, natural contractions and varied sentence lengths. Let brief sentence breaks create breathing room. Make each beat follow from the last, with a hook, setup, reveal and payoff. Each visual prompt describes full motion, a continuous editorial style, '
            'and a composition for mobile. Include no on-screen text. Do not output markdown.')
        try:
            plan = json.loads("".join(p["text"] for p in parts if "text" in p and not p.get("thought")))
            beats = [[beat["narration"],beat["visual"]] for beat in plan["beats"]]
        except (KeyError,TypeError,ValueError):
            raise InvalidOutput("Gemini responded, but the script was not valid structured JSON.") from None
        path.write_text(json.dumps(beats,ensure_ascii=False))
        try:
            read_plan(path)
        except (MediaError,ValueError):
            raise InvalidOutput("Gemini responded, but its script did not meet the four-beat contract.") from None

    def narrate(self,path,text,voice,*,beat=None):
        # Keep the exact transcript, voice and provider call count unchanged.
        direction = BEAT_DIRECTION[beat-1] if type(beat) is int and 1<=beat<=len(BEAT_DIRECTION) else ""
        response = json_body(GOOGLE_INTERACTIONS,{
            "model":self.models["narration"],
            "input":[{"type":"user_input","content":[{"type":"text","text":text,
                "annotations":[{"type":"speech_metadata","style":(NARRATOR_STYLE+direction).strip()}]}]}],
            "response_format":{"type":"audio","mime_type":"audio/wav","sample_rate":24000},
            "generation_config":{"speech_config":[{"voice":voice}]},
            "store":False,
        },{"x-goog-api-key":self.google})
        if response.get("status")!="completed":
            raise ProviderError("Gemini speech did not confirm a completed response.")
        try:
            parts=[part for step in response["steps"] if step["type"]=="model_output"
                   for part in step["content"] if part["type"]=="audio"]
            if len(parts)!=1:
                raise ValueError("One complete audio block is required.")
            audio=parts[0]
            if audio.get("sample_rate",24000)!=24000 or audio.get("channels",1)!=1:
                raise ValueError("Unsupported speech layout.")
            normalize_tts(path,{"mimeType":audio["mime_type"],"data":audio["data"]})
        except (IndexError,KeyError,TypeError,ValueError,AttributeError,MediaError,wave.Error,EOFError):
            raise InvalidOutput(NARRATION_FORMAT_FAILURE) from None
        with wave.open(str(path),"rb") as speech:
            if not 2*24000<=speech.getnframes()<=14*24000:
                raise InvalidOutput("Gemini returned a narration beat outside the 2–14 second window; no later beats or video were requested.")

    def submit(self,shot):
        response = json_body(GOOGLE_INTERACTIONS,{
            "model":shot["model"],
            "input":shot["prompt"]+" No dialogue, narration, music or on-screen text.",
            "response_format":{"type":"video","duration":f"{shot['seconds']}s",
                               "aspect_ratio":"9:16","resolution":"720p","delivery":"uri"},
            "background":True,
            "store":True,
        },{"x-goog-api-key":self.google})
        receipt = response.get("id")
        if not isinstance(receipt,str) or not RECEIPT.fullmatch(receipt):
            raise ProviderError("Gemini did not return a usable interaction ID.")
        return receipt

    def poll(self,receipt):
        if not isinstance(receipt,str) or not RECEIPT.fullmatch(receipt):
            raise ProviderError("The saved Gemini interaction ID is invalid.")
        result=json_body(f"{GOOGLE_INTERACTIONS}/{receipt}",headers={"x-goog-api-key":self.google},
                         limit=MAX_VIDEO_BYTES*4//3+1_000_000)
        if result.get("id")!=receipt:
            raise ProviderError("Gemini did not confirm the saved interaction ID.")
        return result

    def download(self,path,result):
        try:
            videos=[part for step in result["steps"] if step["type"]=="model_output"
                    for part in step["content"] if part["type"]=="video"]
            if len(videos)!=1 or videos[0].get("mime_type")!="video/mp4":
                raise ValueError
            video=videos[0]
            if "data" in video:
                raw=base64.b64decode(video["data"],validate=True)
            else:
                url=urlsplit(video["uri"])
                match=re.fullmatch(r"/(?:v1beta/)?files/([a-zA-Z0-9_-]{1,128})(?::download)?",url.path)
                if (url.scheme,url.netloc)!=("https","generativelanguage.googleapis.com") or not match:
                    raise ValueError
                canonical=f"https://generativelanguage.googleapis.com/v1beta/files/{match[1]}"
                headers={"x-goog-api-key":self.google}
                state=json_body(canonical,headers=headers).get("state")
                if state in ("PROCESSING","STATE_UNSPECIFIED",None):
                    raise AssetPending("Gemini is still preparing the accepted video file.")
                if state!="ACTIVE":
                    raise ProviderError("Gemini video is not available to download. Resume will check the same interaction.")
                raw=body(canonical+":download?alt=media",headers=headers,limit=MAX_VIDEO_BYTES)
            if not 16<=len(raw)<=MAX_VIDEO_BYTES:
                raise ValueError
        except (IndexError,KeyError,TypeError,ValueError,AttributeError):
            raise InvalidOutput("Gemini did not return a usable MP4. Resume will check the same interaction.") from None
        path.write_bytes(raw)

