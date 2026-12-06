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

TEXT_CEILING = 10
VOICE_CEILING = 10
VIDEO_CENTS_PER_SECOND = 8
XAI = "https://api.x.ai/v1/videos"
GOOGLE = "https://generativelanguage.googleapis.com/v1beta/models"
GOOGLE_SPEECH = "https://generativelanguage.googleapis.com/v1beta/interactions"


class ProviderError(Exception):
    pass


class DefiniteRejection(ProviderError):
    """A documented client-error response; this is not billing proof."""


class SpendRestricted(DefiniteRejection):
    """The provider reports an account spending restriction."""


class InvalidOutput(ProviderError):
    """A synchronous response contained no usable result; never auto-buy it again."""


REJECTION = {
    400:"request was rejected as invalid",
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


def body(url, payload=None, headers=None, limit=8_000_000):
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(url,data,{"Content-Type":"application/json",**(headers or {})})
    try:
        with build_opener(NoRedirect()).open(req,timeout=100) as response:
            data = response.read(limit+1)
            if len(data)>limit:
                raise ProviderError("Provider response exceeded the configured size limit.")
            return data
    except HTTPError as error:
        status=error.code
        restriction=False
        try:
            if status in (402,403) and urlsplit(url).hostname=="api.x.ai":
                detail=error.read(8192).decode("utf-8",errors="ignore").lower()
                restriction=bool(re.search(r"spend(?:ing)? limit|insufficient (?:prepaid )?credits|out of credits|credit balance",detail))
        except (OSError,HTTPException,ValueError):
            pass
        finally:
            error.close()
        if restriction:
            raise SpendRestricted("xAI reported an account spending restriction. Check the team’s credits and spending limit. Saved work was kept.") from None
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


class Live:
    def __init__(self):
        self.google = os.getenv("CUTLINE_GEMINI_KEY")
        self.xai = os.getenv("CUTLINE_XAI_KEY")

    @property
    def enabled(self):
        return bool(self.google and self.xai and os.getenv("CUTLINE_ENABLE_LIVE")=="1")

    def gemini(self, model, text, config, instruction=None):
        req = {"contents":[{"parts":[{"text":text}]}],"generationConfig":config}
        if instruction:
            req["systemInstruction"] = {"parts":[{"text":instruction}]}
        response = json_body(f"{GOOGLE}/{model}:generateContent",req,{"x-goog-api-key":self.google})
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

    def script(self,path,topic):
        parts = self.gemini("gemini-3.8-flash",topic,{"maxOutputTokens":4096,"responseMimeType":"application/json","responseJsonSchema":SCRIPT_SCHEMA},
            'Create a factual 30-second vertical explainer based on the brief. Produce four consecutive beats in the specified schema. '
            'Use 18 to 20 spoken words per beat, plain punctuation, and no headings. Each visual prompt describes full motion, a continuous editorial style, '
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

    def narrate(self,path,text,voice):
        # Keep performance direction out of the spoken text.
        response = json_body(GOOGLE_SPEECH,{
            "model":"gemini-3.8-flash-tts",
            "input":[{"type":"user_input","content":[{"type":"text","text":text,
                "annotations":[{"type":"speech_metadata","style":"Warm and curious documentary narration, natural pace, light emphasis on the reveal."}]}]}],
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
        response = json_body(f"{XAI}/generations",
            {"model":"grok-imagine-video-1.5","prompt":shot["prompt"],"duration":shot["seconds"],
             "aspect_ratio":"9:16","resolution":"480p","generate_audio":False},
            {"Authorization":f"Bearer {self.xai}"})
        rid = response.get("request_id")
        if not isinstance(rid,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{8,128}",rid):
            raise ProviderError("xAI did not return a usable request ID.")
        return rid

    def poll(self,rid):
        return json_body(f"{XAI}/{rid}",headers={"Authorization":f"Bearer {self.xai}"})

    def download(self,path,result):
        video = result.get("video")
        url = video.get("url") if isinstance(video,dict) else None
        parsed = urlsplit(url or "")
        if (parsed.scheme!="https" or parsed.netloc!="vidgen.x.ai" or parsed.username or parsed.password):
            raise ProviderError("The video is not on the documented xAI asset host.")
        path.write_bytes(body(url,limit=60_000_000))
