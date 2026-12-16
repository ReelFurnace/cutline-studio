"""Deterministic integer-frame edits bound to measured immutable source bytes."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import hashlib
import html
import json
from pathlib import Path
import re
import textwrap

from .media_probe import DEFAULT_LIMITS, MediaError, canonical, local_file, probe_audio, probe_video


SCHEMA_VERSION = "cutline.timeline.v1"
_VIDEO = {"id", "asset_id", "asset_revision_id", "start_frame", "duration_frames", "source_in_frame"}
_AUDIO = {"id", "kind", "asset_id", "asset_revision_id", "start_frame", "duration_frames", "source_in_sample", "sample_count", "sample_rate"}
_TOP = {"schema_version", "fps", "width", "height", "duration_frames", "video", "audio", "captions",
        "source_revisions", "source_hashes", "source_metadata", "audio_policy", "diagnostics", "caption_status", "caption_precision"}


@dataclass(frozen=True)
class CompiledTimeline:
    _json: str
    digest: str

    def to_dict(self):
        return json.loads(self._json)


def _integer(value, low=0, high=1800):
    return type(value) is int and low <= value <= high


def _coverage(entries, duration, *, maximum):
    if type(entries) is not list or not 1 <= len(entries) <= maximum:
        raise MediaError("TIMELINE_COUNT", "The timeline track has an invalid placement count.")
    cursor, ids = 0, set()
    for entry in entries:
        if type(entry) is not dict or not isinstance(entry.get("id"), str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", entry["id"]) or entry["id"] in ids:
            raise MediaError("TIMELINE_ENTRY", "A placement is malformed or has a duplicate ID.")
        ids.add(entry["id"])
        if not _integer(entry.get("start_frame")) or not _integer(entry.get("duration_frames"), 1) or entry["start_frame"] != cursor:
            raise MediaError("TIMELINE_COVERAGE", "The timeline contains a gap, overlap or invalid timing.")
        cursor += entry["duration_frames"]
    if cursor != duration:
        raise MediaError("TIMELINE_COVERAGE", "The track does not cover the declared duration exactly.")


def compile_timeline(manifest, *, assets, asset_store, runner=None, limits=DEFAULT_LIMITS):
    """Compile an already validated draft, rechecking the rendering boundary.

    Measures actual immutable files; source metadata and model-authored measured
    durations never replace a byte probe. Unsupported retiming is a safe hold.
    """
    try:
        if manifest["schema_version"] != "cutline.v3" or manifest["stage"] != "draft":
            raise MediaError("TIMELINE_VERSION", "Only the supported draft can compile into a timeline.")
        duration = manifest["timeline"]["duration_frames"]
        policy = manifest["duration_policy"]
        if not _integer(duration, 450) or duration > policy["maximum_frames"] or (policy["minimum_frames"] is not None and duration < policy["minimum_frames"]):
            raise MediaError("TIMELINE_DURATION", "The final duration violates the declared minimum or maximum.")
        video_source, audio_source = manifest["timeline"]["video"], manifest["timeline"]["audio"]
        _coverage(video_source, duration, maximum=24)
        _coverage(audio_source, duration, maximum=32)
        definitions = {item["id"]: item for item in manifest["audio"]}
        shots = {item["id"]: item for item in manifest["shots"]}
        if not 1 <= len(shots) <= 24 or not 1 <= len(definitions) <= 32:
            raise MediaError("TIMELINE_COUNT", "The draft exceeds the supported source count.")
        data = {"schema_version": SCHEMA_VERSION, "fps": 30, "width": 720, "height": 1280,
            "duration_frames": duration, "video": [], "audio": [], "captions": [],
            "source_revisions": {}, "source_hashes": {}, "source_metadata": {}, "diagnostics": [],
            "audio_policy": "fully_silent", "caption_status": "not_applicable", "caption_precision": "utterance_window"}

        def resolve(logical, kind):
            if logical not in assets or assets[logical].kind != kind:
                raise MediaError("TIMELINE_ASSET", "A required measured source revision is unavailable.")
            asset = assets[logical]
            if logical not in data["source_metadata"]:
                path = asset_store.path(asset, verify=True)
                measured = probe_video(path, runner=runner, limits=limits) if kind == "video" else probe_audio(path, limits=limits)
                fields = ("width", "height", "fps_num", "fps_den", "frame_count", "duration_num", "duration_den") if kind == "video" else ("sample_rate", "sample_count", "channels", "sample_width")
                if any(asset.metadata.get(key) != measured[key] for key in fields):
                    raise MediaError("MEASUREMENT_MISMATCH", "Stored measurements disagree with the verified source bytes.")
                data["source_revisions"][logical] = asset.revision_id
                data["source_hashes"][logical] = asset.sha256
                data["source_metadata"][logical] = measured
            return asset, data["source_metadata"][logical]

        for entry in video_source:
            if set(entry) != {"id", "shot_id", "start_frame", "duration_frames", "source_in_frame"} or entry["shot_id"] not in shots or not _integer(entry["source_in_frame"]):
                raise MediaError("VIDEO_PLACEMENT", "The source video placement is malformed.")
            asset, measured = resolve(entry["shot_id"], "video")
            available = Fraction(measured["duration_num"] * 30, measured["duration_den"])
            if entry["source_in_frame"] + entry["duration_frames"] > available:
                raise MediaError("VIDEO_SHORT", "Measured video is too short for its placement; freeze padding is forbidden.")
            data["video"].append({"id": entry["id"], "asset_id": entry["shot_id"], "asset_revision_id": asset.revision_id,
                "start_frame": entry["start_frame"], "duration_frames": entry["duration_frames"], "source_in_frame": entry["source_in_frame"]})
            if (measured["fps_num"], measured["fps_den"]) != (30, 1):
                data["diagnostics"].append({"code": "NORMALIZE_FRAME_RATE", "asset_id": entry["shot_id"], "policy": "preserve_seconds_then_trim_at_30fps"})

        for entry in audio_source:
            if set(entry) != {"id", "audio_id", "start_frame", "duration_frames", "source_in_frame"} or entry["audio_id"] not in definitions or not _integer(entry["source_in_frame"]):
                raise MediaError("AUDIO_PLACEMENT", "The source audio placement is malformed.")
            definition = definitions[entry["audio_id"]]
            output = {"id": entry["id"], "kind": definition["kind"], "asset_id": None, "asset_revision_id": None,
                "start_frame": entry["start_frame"], "duration_frames": entry["duration_frames"],
                "source_in_sample": 0, "sample_count": entry["duration_frames"] * 1600, "sample_rate": 48000}
            if definition["kind"] == "silence":
                if definition["text"]:
                    raise MediaError("SILENCE_INTENT", "An explicit silence interval cannot contain narration.")
            elif definition["kind"] == "narration":
                asset, measured = resolve(entry["audio_id"], "audio")
                if entry["source_in_frame"] != 0:
                    raise MediaError("SPEECH_TRIM_UNVERIFIED", "Speech trimming requires reviewed alignment; the offline profile retains whole utterances.")
                seconds = Fraction(measured["sample_count"], measured["sample_rate"])
                remaining = Fraction(entry["duration_frames"], 30) - seconds
                if remaining < 0 or remaining > Fraction(1, 30):
                    raise MediaError("SPEECH_TIMING_HOLD", "Measured speech differs from its planned window by more than allowed rounding.", "Revise the edit using measured samples; do not stretch speech or buy another take automatically.")
                if not measured["nonzero_samples"] or measured["clipped_samples"]:
                    raise MediaError("SPEECH_SIGNAL", "The narration is silent or clipped.")
                output.update(asset_id=entry["audio_id"], asset_revision_id=asset.revision_id,
                    sample_count=measured["sample_count"], sample_rate=measured["sample_rate"])
                data["audio_policy"] = "external_narration"
                if remaining:
                    data["diagnostics"].append({"code": "AUDIO_FRAME_ROUNDING", "asset_id": entry["audio_id"],
                        "silence_num": remaining.numerator, "silence_den": remaining.denominator})
                cues, status = _caption_cues(asset.metadata.get("alignment"), definition["text"], output)
                data["captions"].extend(cues)
                if data["caption_status"] != "inconclusive":
                    data["caption_status"] = status
            else:
                raise MediaError("AUDIO_POLICY", "Ambience, music and native dialogue are unsupported without an admitted rights-backed track.")
            data["audio"].append(output)
        validate_timeline(data)
        encoded = canonical(data)
        return CompiledTimeline(encoded, hashlib.sha256(encoded.encode()).hexdigest())
    except (KeyError, TypeError, AttributeError) as exc:
        raise MediaError("TIMELINE_CONTRACT", "The draft or source bindings do not match the media contract.") from None


def _caption_cues(alignment, text, entry):
    # The manifest supplies the pinned transcript. A matching outer digest does
    # not bind the independently stored cue strings to that transcript. Compare
    # full ordered coverage before publishing any cue; only whitespace used for
    # wrapping may differ. Never fold case, punctuation, Unicode or repetitions.
    if not isinstance(text, str) or not text.split():
        return [], "inconclusive"
    try:
        transcript_digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    except UnicodeError:
        return [], "inconclusive"
    if type(alignment) is not dict or alignment.get("precision") != "utterance_window" or alignment.get("method") != "offline-flite-measured-utterances-v1" or alignment.get("transcript_sha256") != transcript_digest:
        return [], "inconclusive"
    cues = alignment.get("cues")
    if type(cues) is not list or not 1 <= len(cues) <= 32:
        return [], "inconclusive"
    if any(type(cue) is not dict or set(cue) != {"text", "start_sample", "end_sample"}
           or not isinstance(cue["text"], str) or not cue["text"].split() for cue in cues):
        return [], "inconclusive"
    if [token for cue in cues for token in cue["text"].split()] != text.split():
        return [], "inconclusive"
    output, previous, status = [], 0, "measured_utterance_windows"
    for index, cue in enumerate(cues):
        start, end = cue["start_sample"], cue["end_sample"]
        if not _integer(start, 0, entry["sample_count"]) or not _integer(end, 1, entry["sample_count"]) or not previous <= start < end or not isinstance(cue["text"], str):
            return [], "inconclusive"
        previous = end
        lines = textwrap.wrap(" ".join(cue["text"].split()), width=42, break_long_words=False, break_on_hyphens=False)
        if not lines or len(lines) > 2 or any(len(line) > 42 for line in lines) or Fraction(end - start, entry["sample_rate"]) < Fraction(1, 2):
            status = "inconclusive"
            continue
        origin = Fraction(entry["start_frame"], 30)
        absolute_start = (origin + Fraction(start, entry["sample_rate"])) * 1000
        absolute_end = (origin + Fraction(end, entry["sample_rate"])) * 1000
        output.append({"id": f"{entry['id']}_cue_{index}", "asset_id": entry["asset_id"],
            "start_ms": absolute_start.numerator // absolute_start.denominator,
            "end_ms": -(-absolute_end.numerator // absolute_end.denominator),
            "text": "\n".join(lines), "precision": "utterance_window"})
    return output, status


def validate_timeline(data):
    try:
        if type(data) is not dict or set(data) != _TOP or data["schema_version"] != SCHEMA_VERSION:
            raise MediaError("TIMELINE_VERSION", "The compiled timeline schema is unsupported.")
        if data["fps"] != 30 or data["width"] != 720 or data["height"] != 1280 or not _integer(data["duration_frames"], 450):
            raise MediaError("OUTPUT_PROFILE", "The compiled output profile is unsupported.")
        _coverage(data["video"], data["duration_frames"], maximum=24)
        _coverage(data["audio"], data["duration_frames"], maximum=32)
        references = data["source_revisions"]
        if type(references) is not dict or len(references) > 56 or any(not isinstance(k, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", k) or not isinstance(v, str) or not re.fullmatch(r"asset_[0-9a-f]{32}", v) for k, v in references.items()):
            raise MediaError("TIMELINE_REVISION", "Source revision identifiers are malformed.")
        for field in ("source_hashes", "source_metadata"):
            if type(data[field]) is not dict or set(data[field]) != set(references):
                raise MediaError("TIMELINE_REVISION", "The source revision evidence is incomplete.")
        if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in data["source_hashes"].values()):
            raise MediaError("TIMELINE_REVISION", "A source checksum is malformed.")
        for kind, fields in (("video", _VIDEO), ("audio", _AUDIO)):
            for entry in data[kind]:
                if set(entry) != fields:
                    raise MediaError("TIMELINE_ENTRY", "A compiled placement has unknown or missing fields.")
                if kind == "audio" and entry["kind"] == "silence":
                    if entry["asset_id"] is not None or entry["asset_revision_id"] is not None or entry["source_in_sample"] != 0 or entry["sample_rate"] != 48000 or entry["sample_count"] != entry["duration_frames"] * 1600:
                        raise MediaError("SILENCE_INTENT", "The silence placement contains an undeclared audio source.")
                    continue
                logical = entry["asset_id"]
                if not isinstance(logical, str) or entry["asset_revision_id"] != data["source_revisions"][logical]:
                    raise MediaError("TIMELINE_REVISION", "A source revision is missing or inconsistent.")
                measured = data["source_metadata"][logical]
                if kind == "video":
                    if type(measured) is not dict or any(not _integer(measured.get(key), 1, 10**12) for key in ("width", "height", "fps_num", "fps_den", "frame_count", "duration_num", "duration_den")):
                        raise MediaError("VIDEO_MEASUREMENT", "Source video measurements are malformed.")
                    if not _integer(entry["source_in_frame"]) or entry["source_in_frame"] + entry["duration_frames"] > Fraction(measured["duration_num"] * 30, measured["duration_den"]):
                        raise MediaError("VIDEO_SHORT", "The video trim exceeds measured source coverage.")
                else:
                    if type(measured) is not dict or any(not _integer(measured.get(key), 1, 10**12) for key in ("sample_rate", "sample_count", "channels", "sample_width")):
                        raise MediaError("AUDIO_MEASUREMENT", "Source audio measurements are malformed.")
                    if entry["kind"] != "narration" or entry["source_in_sample"] != 0 or entry["sample_count"] != measured["sample_count"] or entry["sample_rate"] != measured["sample_rate"]:
                        raise MediaError("AUDIO_PLACEMENT", "The audio placement conflicts with measured samples.")
                    remaining = Fraction(entry["duration_frames"], 30) - Fraction(entry["sample_count"], entry["sample_rate"])
                    if not 0 <= remaining <= Fraction(1, 30):
                        raise MediaError("SPEECH_TIMING_HOLD", "Measured speech does not fit its compiled window.")
        expected = "external_narration" if any(e["kind"] == "narration" for e in data["audio"]) else "fully_silent"
        if data["audio_policy"] != expected or type(data["captions"]) is not list or len(data["captions"]) > 1024:
            raise MediaError("AUDIO_POLICY", "The soundtrack or caption policy is inconsistent.")
        if data["caption_status"] not in ("not_applicable", "inconclusive", "measured_utterance_windows") or data["caption_precision"] != "utterance_window" or type(data["diagnostics"]) is not list or len(data["diagnostics"]) > 56:
            raise MediaError("CAPTION_CONTRACT", "The caption precision or diagnostic contract is unsupported.")
        previous, cue_ids = 0, set()
        for cue in data["captions"]:
            if set(cue) != {"id", "asset_id", "start_ms", "end_ms", "text", "precision"} or not _integer(cue["start_ms"], 0, 60000) or not _integer(cue["end_ms"], 1, 60000) or not previous <= cue["start_ms"] < cue["end_ms"] or cue["end_ms"] > Fraction(data["duration_frames"] * 1000, 30) or not isinstance(cue["text"], str) or len(cue["text"]) > 100:
                raise MediaError("CAPTION_TIMING", "A caption is malformed, overlaps or outlives the output.")
            if not isinstance(cue["id"], str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,90}", cue["id"]) or cue["id"] in cue_ids or cue["precision"] != "utterance_window" or any(ord(char) < 32 and char != "\n" for char in cue["text"]):
                raise MediaError("CAPTION_CONTRACT", "Caption identifiers or content are unsafe or unsupported.")
            windows = [entry for entry in data["audio"] if entry["asset_id"] == cue["asset_id"] and entry["kind"] == "narration"]
            if not any(Fraction(entry["start_frame"] * 1000, 30) - 1 <= cue["start_ms"] and cue["end_ms"] <= (Fraction(entry["start_frame"], 30) + Fraction(entry["sample_count"], entry["sample_rate"])) * 1000 + 1 for entry in windows):
                raise MediaError("CAPTION_AUDIO_BOUNDARY", "A caption outlives its measured narration window.")
            cue_ids.add(cue["id"])
            previous = cue["end_ms"]
        return data
    except (KeyError, TypeError, ZeroDivisionError, ValueError) as exc:
        if isinstance(exc, MediaError):
            raise
        raise MediaError("TIMELINE_CONTRACT", "The compiled timeline is malformed.") from None


def read_timeline(path):
    path = local_file(Path(path))
    if path.stat().st_size > 262_144:
        raise MediaError("TIMELINE_SIZE", "The compiled timeline exceeds its byte limit.")
    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise ValueError()
            result[key] = value
        return result
    try:
        return validate_timeline(json.loads(path.read_bytes(), object_pairs_hook=pairs,
            parse_constant=lambda value: (_ for _ in ()).throw(ValueError())))
    except (ValueError, RecursionError, UnicodeError) as exc:
        if isinstance(exc, MediaError):
            raise
        raise MediaError("TIMELINE_JSON", "The timeline is not strict bounded JSON.") from None


def webvtt(timeline):
    validate_timeline(timeline)
    def stamp(value):
        return f"{value // 3600000:02}:{value // 60000 % 60:02}:{value // 1000 % 60:02}.{value % 1000:03}"
    lines = ["WEBVTT", "", f"NOTE Precision: utterance windows; caption status: {timeline['caption_status']}; no word alignment.", ""]
    for cue in timeline["captions"]:
        lines.extend([cue["id"], f"{stamp(cue['start_ms'])} --> {stamp(cue['end_ms'])}", html.escape(cue["text"], quote=False), ""])
    return "\n".join(lines) + "\n"
