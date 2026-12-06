import base64
import json
import os
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

from .media import wav_pcm

TEXT_CEILING = 10
VOICE_CEILING = 10
VIDEO_CENTS_PER_SECOND = 8
XAI = "https://api.x.ai/v1/videos"
GOOGLE = "https://generativelanguage.googleapis.com/v1beta/models"


class ProviderError(Exception):
    pass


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
    except (OSError, ValueError):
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
            return response["candidates"][0]["content"]["parts"]
        except (IndexError,KeyError,TypeError):
            raise ProviderError("Gemini did not return usable content.") from None

    def script(self,path,topic):
        parts = self.gemini("gemini-3.8-flash",topic,{"maxOutputTokens":1600,"responseMimeType":"application/json"},
            'Create a factual 30-second vertical explainer based on the brief. Return exactly four JSON arrays, each ["narration", "visual prompt"]. '
            'Use 14 to 17 spoken words per beat, plain punctuation, and no headings. Each visual prompt describes full motion, a continuous editorial style, '
            'and a composition for mobile. Include no on-screen text. Do not output markdown.')
        try:
            plan = json.loads("".join(p["text"] for p in parts if "text" in p and not p.get("thought")))
        except (TypeError,ValueError):
            raise ProviderError("Gemini did not return four structured script beats.") from None
        path.write_text(json.dumps(plan,ensure_ascii=False))

    def narrate(self,path,text,voice):
        parts = self.gemini("gemini-3.8-flash-tts",
            "Read only the following narration clearly at a natural, brisk studio pace:\n"+text,
            {"responseModalities":["AUDIO"],"speechConfig":{"voiceConfig":{"prebuiltVoiceConfig":{"voiceName":voice}}}})
        try:
            part = next(p["inlineData"] for p in parts if "inlineData" in p)
            mime = part["mimeType"].lower().replace(" ","")
            if not mime.startswith(("audio/l16;","audio/pcm;")) or "rate=24000" not in mime:
                raise ValueError
            wav_pcm(path,base64.b64decode(part["data"],validate=True))
        except (StopIteration,KeyError,TypeError,ValueError):
            raise ProviderError("Gemini returned an unsupported narration encoding.") from None

    def submit(self,shot):
        response = json_body(f"{XAI}/generations",
            {"model":"grok-imagine-video-1.5","prompt":shot["prompt"],"duration":shot["seconds"],
             "aspect_ratio":"9:16","resolution":"480p","generate_audio":False},
            {"Authorization":f"Bearer {self.xai}"})
        rid = response.get("request_id")
        import re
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
