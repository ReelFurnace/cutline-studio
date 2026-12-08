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

from .db import NARRATION_FORMAT_FAILURE, SCRIPT_BILLING_REJECTION, SCRIPT_CONTINUITY_FAILURE, SCRIPT_FIELD_FAILURES, SCRIPT_JSON_FAILURE
from .media import MAX_NARRATION_CHARS, MIN_NARRATION_CHARS, MediaError, validate_plan, wav_pcm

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
    402:SCRIPT_BILLING_REJECTION,
    401:"provider authentication failed",
    403:"provider denied access",
    404:"the requested provider model or resource was not found",
    413:"request exceeded the provider size limit",
    415:"request format was not supported",
    422:"request failed provider validation",
    429:"provider quota or rate limit was reached",
}
FINISH_REASONS = {"MAX_TOKENS","SAFETY","RECITATION","BLOCKLIST","PROHIBITED_CONTENT","SPII","OTHER"}
# One Gemini response directs the full sequence. The app, not the model, copies
# the same visual anchors and the preceding last-frame description into each
# independent text-to-video prompt before saving it.
VISUAL_ANCHOR_LIMITS = {"subject":160,"world":150,"style":100}
SHOT_FIELD_LIMITS = {"action":220,"end_state":130}
# Leave room for four complete beats after thinking. At the supported Flash
# model's published Standard rate of $7.50/M output tokens (including thinking),
# 10,240 tokens cost about 7.68 cents before bounded input, within TEXT_CEILING.
SCRIPT_MAX_OUTPUT_TOKENS = 10_240
# Gemini's JSON Schema subset supports descriptions but not string-length constraints.
# The same hard limits drive the descriptions and the local compiler.
NARRATION_DESCRIPTION = (
    f"Write one spoken line in English, {MIN_NARRATION_CHARS}–{MAX_NARRATION_CHARS} characters. "
    "Aim for about 18 short words and 80–150 characters. No labels or stage directions."
)
VISUAL_DESCRIPTIONS = {
    "subject": "Recognizable recurring subject with concrete appearance details.",
    "world": "Recurring location, lighting, and scale cues.",
    "style": "Recurring medium, palette, and camera style.",
    "action": "One continuous visible action that illustrates this beat’s narration.",
    "end_state": "Concrete final-frame state the next beat can pick up.",
}


def _script_schema_fields(limits):
    return {name:{"type":"string", "description":f"{VISUAL_DESCRIPTIONS[name]} Up to {limit} characters."}
            for name,limit in limits.items()}


SCRIPT_SCHEMA = {
    "type":"object",
    "properties":{
        "continuity":{
            "type":"object",
            "properties":_script_schema_fields(VISUAL_ANCHOR_LIMITS),
            "required":list(VISUAL_ANCHOR_LIMITS),
        },
        "beats":{"type":"array","minItems":4,"maxItems":4,"items":{
            "type":"object",
            "properties":{"narration":{"type":"string","description":NARRATION_DESCRIPTION}, **_script_schema_fields(SHOT_FIELD_LIMITS)},
            "required":["narration",*SHOT_FIELD_LIMITS],
        }},
    },
    "required":["continuity","beats"],
}
SCRIPT_DIRECTION = (
    "Create a factual 30-second vertical explainer based on the brief. Return exactly four consecutive beats. "
    f"{NARRATION_DESCRIPTION} "
    "Use plain punctuation and single-line strings. For each visual field, use a short phrase or sentence. "
    "Before returning JSON, check that every required field is present, nonempty and within the schema’s character limits. "
    "If a line is too long, simplify it while preserving its meaning; if narration is too short, add a relevant detail. "
    "Write for the ear: use concrete language, natural contractions and varied sentence lengths. "
    "Let brief sentence breaks create breathing room. Make each beat follow from the last: hook, setup, reveal, payoff. "
    "Open with a visible question, surprise or stakes. Plant a recognizable visual cue and use its change "
    "to show the consequence. The pictures should make the basic cause and effect clear with the sound off. "
    "Resolve the opening question in this Short, unless the brief explicitly asks for a serialized cliffhanger. "
    "Use creative preferences as editorial direction within these constraints. For what-if stories, distinguish the "
    "hypothetical premise from factual consequences. "
    "Direct the whole video as one visual sequence that shows what the matching narration says. First define "
    "continuity: subject (same recognizable person, object, group or mechanism), world (location and scale), "
    "and style (medium and camera language). Choose these anchors from the brief, "
    "not unrelated spectacle. Do not change the central subject's identity, species, appearance or wardrobe unless "
    "the brief explicitly calls for that exact change. Keep the same world and style; a scale or state change "
    "should retain recognizable visual cues. For example, a person growing taller stays the same person; use "
    "a familiar object or landmark to show the change, not a different character. "
    "For each beat write one full-motion action that visibly illustrates its narration, and one concrete "
    "last-frame state (end_state) the next beat can pick up. "
    "Have the next beat pick up that story state and advance it. Vary framing with purpose: establish geography "
    "wide, follow the same subject closer, or cut to an anchored prop or mechanism to explain a specific line."
    " A close-up need not show the whole subject. Supporting people or objects must have a clear role in the "
    "narration and never replace the central subject just because the reveal arrives. Do not copy characters "
    "or shot designs from a named creator. Do not invent new people, creatures or settings as visual filler. "
    "Use single continuous mobile-framed shots with no internal montage, "
    "dialogue or on-screen text. Do not output markdown."
)
SHOT_DIRECTION = (
    "One continuous vertical shot, no internal cuts or montage. "
    "If details conflict, prioritize the pinned subject and style; never substitute a different central subject. "
    "Change angle or framing only as needed to show the planned action or an anchored detail. "
    "No unrelated characters, sets or B-roll."
)


class ScriptContractError(ValueError):
    def __init__(self, field):
        super().__init__(SCRIPT_FIELD_FAILURES[field])


def _script_text(data, name, minimum, maximum):
    value = data.get(name) if isinstance(data,dict) else None
    allowed = "\t\r\n" if name=="narration" else "\t"
    if not isinstance(value,str) or any(
        (ord(c)<32 and c not in allowed) or 0xd800<=ord(c)<=0xdfff for c in value
    ):
        raise ScriptContractError(name)
    if name!="narration" and len(value.splitlines())!=1:
        raise ScriptContractError(name)
    # Collapse formatting only. Never cut words or invent a missing anchor.
    value = " ".join(value.split())
    if not minimum<=len(value)<=maximum:
        raise ScriptContractError(name)
    return value


def _visual_fields(data, limits):
    return [_script_text(data,name,1,limit) for name,limit in limits.items()]


def _compile_script(plan):
    if not isinstance(plan,dict) or not isinstance(plan.get("beats"),list) or len(plan["beats"])!=4:
        raise ScriptContractError("beats")
    subject, world, style = _visual_fields(plan.get("continuity"),VISUAL_ANCHOR_LIMITS)
    anchors = f"Subject: {subject} | World: {world} | Visual style: {style}"
    beats, previous = [], None
    for beat in plan["beats"]:
        action, end = _visual_fields(beat,SHOT_FIELD_LIMITS)
        opening = f"Continue this story state from the preceding shot (framing may change): {previous}" if previous else (
            "Establish these anchors in the opening frame."
        )
        beats.append([_script_text(beat,"narration",MIN_NARRATION_CHARS,MAX_NARRATION_CHARS),f"{anchors} | {opening} | Action: {action} | End state: {end} | {SHOT_DIRECTION}"])
        previous = end
    # Validate before writing any artifact. Old saved [narration, prompt] pairs
    # are handled by the same reader and are never recompiled on resume.
    return validate_plan(beats)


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
        config = {"maxOutputTokens":SCRIPT_MAX_OUTPUT_TOKENS,
                  "thinkingConfig":{"thinkingLevel":"LOW"},
                  "responseMimeType":"application/json","responseJsonSchema":SCRIPT_SCHEMA}
        parts = self.gemini(self.models["text"],prompt,config,SCRIPT_DIRECTION)
        try:
            plan = json.loads("".join(p["text"] for p in parts if "text" in p and not p.get("thought")))
        except (TypeError,ValueError):
            raise InvalidOutput(SCRIPT_JSON_FAILURE) from None
        try:
            beats = _compile_script(plan)
            artifact = json.dumps(beats,ensure_ascii=False).encode("utf-8")
        except ScriptContractError as error:
            raise InvalidOutput(str(error)) from None
        except (ValueError,MediaError):
            raise InvalidOutput(SCRIPT_CONTINUITY_FAILURE) from None
        path.write_bytes(artifact)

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
        prompt = shot["prompt"]+" No dialogue, narration, music or on-screen text."
        inputs = prompt
        if shot.get("reference_mode"):
            images = shot.get("reference_images")
            if not isinstance(images, list) or len(images) != 2:
                raise DefiniteRejection("Two saved continuity images are required; no request was sent.")
            inputs = [{"type":"image","mime_type":"image/jpeg","data":base64.b64encode(data).decode("ascii")}
                      for data in images]
            inputs.append({"type":"text","text":(
                "Treat both stills as subject and continuity references, not as interpolation frames. "
                "Use image one for the recurring subject, wardrobe and visual style. Use image two "
                "for the preceding story state and geography. Neither is a required opening or "
                "closing frame; reframe to show the new action. Use the planned action "
                "for changes such as growth, movement or time of day. " + prompt
            )})
        response = json_body(GOOGLE_INTERACTIONS,{
            "model":shot["model"],
            "input":inputs,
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

