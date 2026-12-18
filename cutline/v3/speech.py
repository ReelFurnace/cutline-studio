"""Pinned V3 speech request for the synthetic offline fixture; no transport."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from .media_probe import MediaError

SPEECH_SCHEMA = "cutline.speech.v1"
SPEECH_COMPILER_VERSION = "offline-compiler-speech-1"
CAPTION_COMPILER_VERSION = "offline-compiler-speech-caption-1"
SPEECH_COMPILERS = frozenset((SPEECH_COMPILER_VERSION, CAPTION_COMPILER_VERSION))
CAPTION_METHOD = "offline-pinned-native-utterance-windows-v1"
MODEL = "flite-offline-fixture-v1"
VOICE = "offline-flite-slt"
NATIVE_RATE = 16000
JOIN_PAUSE_SAMPLES = 3200
_MAX_BYTES = 4096
_MAX_UTTERANCES = 32
_ABBREVIATIONS = frozenset(("dr.", "mr.", "mrs.", "ms.", "prof.", "e.g.", "i.e.", "vs."))
_INITIALS = re.compile(r"(?:[a-z]\.)+\Z")
_TERMINAL = re.compile(r"""([.!?]+)(["'”’»)]*)\s+""")


def _bytes(text):
    if not isinstance(text, str) or not text.strip() or any(
            unicodedata.category(c) in ("Cc", "Cf") and c not in "\n\r\t" for c in text):
        raise MediaError("SPEECH_TEXT", "Narration requires nonempty text without hidden controls.")
    try:
        encoded = text.encode("utf-8")
    except UnicodeError:
        raise MediaError("SPEECH_TEXT", "The narration transcript must contain valid Unicode.") from None
    if len(encoded) > _MAX_BYTES:
        raise MediaError("SPEECH_TEXT", "The fixture narration exceeds its supported UTF-8 byte limit.",
                         "Split into separate deliberate narration segments without editing the transcript.")
    return encoded


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _ranges(text):
    """Return exact non-whitespace source spans, not normalized dialogue."""
    start = 0
    spans = []
    for match in _TERMINAL.finditer(text):
        punctuation, closing = match.groups()
        token = text[start:match.end(1)].rsplit(maxsplit=1)[-1].lstrip("\"'“‘«(").casefold()
        if punctuation == "." and not closing and (token in _ABBREVIATIONS or _INITIALS.fullmatch(token)):
            continue
        # Conservatively retain a lowercase quoted-dialogue attribution with
        # its quote. This is an English fixture rule, not multilingual NLP.
        if closing and match.end() < len(text) and text[match.end()].islower():
            continue
        spans.append((start, match.end(2)))
        start = match.end()
    spans.append((start, len(text)))
    result = []
    for start, end in spans:
        part = text[start:end]
        if part.strip():
            result.append((start + len(part) - len(part.lstrip()), start + len(part.rstrip())))
    if len(result) > _MAX_UTTERANCES:
        raise MediaError("UTTERANCE_LIMIT", "The fixture narration has too many utterances.",
                         "Use multiple deliberate narration segments; do not split by shot count.")
    return result


def compile_speech(audio_id, text):
    """Bind speech content and local settings without inspecting any shot."""
    encoded = _bytes(text)
    plan = {
        "schema_version": SPEECH_SCHEMA, "audio_segment_id": audio_id,
        "speaker_id": "narrator-main", "text": text,
        "transcript_sha256": hashlib.sha256(encoded).hexdigest(),
        "engine": "local_fixture", "model": MODEL, "voice": VOICE,
        "language": "en-US", "delivery_intent": "neutral_single_narrator",
        "pronunciation_notes": [], "supported_custom_controls": [],
        "credential_version": None, "auto_paid_retry": False,
        "settings": {"sample_rate": NATIVE_RATE, "channels": 1, "sample_width": 2,
                     "join_pause_samples": JOIN_PAUSE_SAMPLES, "boundary_policy": "english_sentence_v1"},
        "utterances": [],
    }
    for index, (start, end) in enumerate(_ranges(text)):
        exact = text[start:end]
        key = _digest([audio_id, start, end, exact])
        plan["utterances"].append({"utterance_id": "utterance_" + key[:32],
            "text": exact, "start_char": start, "end_char": end,
            "pause_before_samples": JOIN_PAUSE_SAMPLES if index else 0})
    return {**plan, "request_sha256": _digest(plan)}


def verify_speech(plan, *, audio_id, text):
    """Refuse unsupported controls or changed pins before synthesis."""
    expected = compile_speech(audio_id, text)
    # Python equality would accept a bool in an integer setting.
    try:
        matches = type(plan) is dict and _digest(plan) == _digest(expected)
    except (ValueError, TypeError, RecursionError):
        matches = False
    if not matches:
        raise MediaError("SPEECH_PIN_UNSUPPORTED", "This worker cannot honor the saved fixture speech request.",
                         "Use the originally pinned settings or review a new offline revision.")
    return expected


def matches_raw_speech(asset, plan):
    metadata = asset.metadata
    evidence = metadata.get("speech")
    return (asset.kind == "audio" and asset.provenance == "synthetic_offline"
            and metadata.get("raw_pcm") is True and metadata.get("normalization_applied") is False
            and metadata.get("decode_complete") is True and metadata.get("voice") == plan["voice"]
            and all(metadata.get(field) == plan["settings"][field] for field in ("sample_rate", "channels", "sample_width"))
            and type(evidence) is dict and evidence.get("request_sha256") == plan["request_sha256"]
            and evidence.get("audio_segment_id") == plan["audio_segment_id"] == asset.asset_id
            and evidence.get("content_sha256") == asset.sha256
            and evidence.get("artifact_role") == "raw_native_joined"
            and evidence.get("duration_num") == metadata.get("sample_count")
            and evidence.get("duration_den") == metadata.get("sample_rate"))
