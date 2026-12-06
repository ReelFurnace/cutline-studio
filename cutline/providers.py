import base64
import json
import os
import re
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

from .media import MediaError, read_plan, wav_pcm

TEXT_CEILING = 10
VOICE_CEILING = 10
VIDEO_CENTS_PER_SECOND = 8
XAI = "https://api.x.ai/v1/videos"
GOOGLE = "https://generativelanguage.googleapis.com/v1beta/models"


class ProviderError(Exception):
    pass


class DefiniteRejection(ProviderError):
    """A documented client-error response; this is not billing proof."""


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
        parts = self.gemini("gemini-3.8-flash-tts",
            "Read only the narration below. Sound like a curious documentary host talking to one person: warm, conversational, with light emphasis on the surprising detail. Keep a steady natural pace and don’t add words.\n"+text,
            {"responseModalities":["AUDIO"],"speechConfig":{"voiceConfig":{"prebuiltVoiceConfig":{"voiceName":voice}}}})
        try:
            part = next(p["inlineData"] for p in parts if "inlineData" in p)
            mime = part["mimeType"].lower().replace(" ","")
            if not mime.startswith(("audio/l16;","audio/pcm;")) or "rate=24000" not in mime:
                raise ValueError
            wav_pcm(path,base64.b64decode(part["data"],validate=True))
        except (StopIteration,KeyError,TypeError,ValueError,AttributeError,MediaError):
            raise InvalidOutput("Gemini responded, but the narration audio was invalid or unsupported.") from None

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
