"""Local checks for NEW model output, independent of provider transport or billing.

These are structural/editorial heuristics, not factual verification, semantic
alignment, safety classification, or a guarantee of the generated video quality.
Persisted legacy render pairs are deliberately not recompiled.
"""
import json
import math
import re
import unicodedata

from .media import MAX_NARRATION_CHARS, MIN_NARRATION_CHARS

MAX_STRUCTURED_CHARS = 100_000


_WORD = re.compile(r"[^\W_]+(?:['’\-][^\W_]+)*", re.UNICODE)
_URL = re.compile(r"(?:https?://|www\.)", re.I)
_LABEL = re.compile(r"^(?:beat\s*\d+|hook|setup|reveal|payoff|narration|voiceover|voice-over|speaker|system|assistant)\s*:", re.I)
_PLACEHOLDER = re.compile(r"^(?:n/?a|none|tbd|todo|placeholder|same as (?:above|before|previous)|unchanged)[.!]?$", re.I)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field.")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("Non-JSON numeric constant.")


def _finite_number(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number.")
    return number


def structured_output(parts):
    """Parse exactly one JSON document; exclude provider reasoning parts."""
    if not isinstance(parts, list) or not all(isinstance(p, dict) for p in parts):
        raise ValueError("Invalid response parts.")
    text = [p["text"] for p in parts if "text" in p and not p.get("thought")]
    if not text or not all(isinstance(part, str) for part in text):
        raise ValueError("Missing structured response text.")
    if sum(map(len, text)) > MAX_STRUCTURED_CHARS:
        raise ValueError("Structured response was too large.")
    try:
        document = json.loads("".join(text), object_pairs_hook=_unique_object,
                              parse_constant=_invalid_constant, parse_float=_finite_number)
    except RecursionError:
        raise ValueError("Structured response was too deeply nested.") from None
    pending = [(document, 0)]
    while pending:
        value, depth = pending.pop()
        if depth > 8:
            raise ValueError("Structured response was too deeply nested.")
        if isinstance(value, dict):
            pending.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, list):
            pending.extend((item, depth + 1) for item in value)
    return document


def exact_fields(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ValueError("Unexpected structured fields.")


def plain_text(value, *, wrap=False, visual=False):
    """Keep the model from embedding markup, hidden controls or shot delimiters."""
    if not isinstance(value, str):
        raise ValueError("Expected text.")
    for char in value:
        category = unicodedata.category(char)
        if category in ("Cc", "Cs", "Zl", "Zp"):
            if not (wrap and char in "\t\r\n"):
                raise ValueError("Unexpected control or line separator.")
        # Joiners are meaningful in some writing systems used by suggestions.
        if category == "Cf" and char not in ("\u200c", "\u200d"):
            raise ValueError("Unexpected invisible formatting.")
    text = " ".join(value.split())
    if (not text or _URL.search(text) or "\x60" in text or
            re.search(r"<[^>]*>", text) or _PLACEHOLDER.fullmatch(text)
            or (visual and "|" in text)):
        raise ValueError("Expected plain, usable text.")
    return text


def narration_text(value):
    text = plain_text(value, wrap=True)
    # Preserve the renderer's character envelope. Word counts are editorial
    # guidance, not a timing estimator for dates, units and compounds.
    if _LABEL.match(text) or not MIN_NARRATION_CHARS <= len(text) <= MAX_NARRATION_CHARS:
        raise ValueError("Narration does not fit the spoken-beat contract.")
    return text


def word_count(text):
    return len(_WORD.findall(text))


def comparison_key(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return tuple(_WORD.findall(normalized))


def has_progression(values):
    keys = [comparison_key(value) for value in values]
    return all(keys) and len(set(keys)) > 1
