"""Versioned, offline measured edit. This module never admits or dispatches a run."""
from dataclasses import dataclass
from fractions import Fraction
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path

from ..db import Conflict
from .assets import AssetStore
from .caption_alignment import verify_pinned_caption_report
from .execution import canonical
from .media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, disk_preflight, probe_audio, probe_video
from .timeline import SCHEMA_VERSION as LEGACY_SCHEMA, read_timeline, validate_timeline

REQUEST_SCHEMA = "cutline.measured-edit-request.v1"
SCHEMA = "cutline.measured-edit.v1"
# Compiler-measurement limits, not an enabled product or renderer profile.
FPS = 30
MAX_PROGRAM_FRAMES = 3600
MAX_SHOTS = 24
MAX_AUDIO = 32
MAX_TRANSITION = 30
MAX_DOCUMENT_BYTES = 262144
MAX_SOURCE_BYTES = 2 * DEFAULT_LIMITS.max_input_bytes
_ID = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
_RUN = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
_REV = re.compile(r"asset_[0-9a-f]{32}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_VIDEO_META = ("width", "height", "fps_num", "fps_den", "frame_count", "duration_num", "duration_den")
_AUDIO_META = ("sample_rate", "sample_count", "channels", "sample_width")


@dataclass(frozen=True)
class MeasuredEdit:
    _json: str
    digest: str

    def to_dict(self):
        return json.loads(self._json)


def _matches(regex, value):
    return isinstance(value, str) and regex.fullmatch(value) is not None


def _frames(value, low=0, high=MAX_PROGRAM_FRAMES):
    return type(value) is int and low <= value <= high


def _reason(value):
    return (isinstance(value, str) and 1 <= len(value) <= 240 and bool(value.strip())
            and not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value))


def _require(ok, code, message, action):
    if not ok:
        raise MediaError(code, message, action)


def _keys(value, *keys):
    return type(value) is dict and set(value) == set(keys)


def _precheck(request):
    edit = "Change the named placement or select a measured source; no new media is requested."
    _require(_keys(request, "schema_version", "duration", "video", "audio", "sources", "caption_run_id")
             and request["schema_version"] == REQUEST_SCHEMA, "EDIT_REQUEST", "The measured edit request is unsupported.", edit)
    policy, video, audio, pins = (request[k] for k in ("duration", "video", "audio", "sources"))
    caption_run = request["caption_run_id"]
    _require(caption_run is None or _matches(_RUN, caption_run), "EDIT_CAPTION_PIN",
             "The caption evidence has no valid pinned run.", "Select an intact local caption-evidence run.")
    _require(_keys(policy, "minimum_frames", "target_frames", "maximum_frames")
             and all(v is None or _frames(v, 1, (1 << 53) - 1) for v in policy.values()),
             "EDIT_POLICY", "The edit must use optional exact frame values for duration.", "Set or clear each duration value explicitly.")
    floor, target, maximum = (policy[k] for k in ("minimum_frames", "target_frames", "maximum_frames"))
    _require(floor is None or maximum is None or floor <= maximum, "EDIT_POLICY",
             "The minimum exceeds the stated maximum.", "Raise or remove the maximum, or lower the minimum.")
    _require(target is None or ((floor is None or floor <= target) and (maximum is None or target <= maximum)),
             "EDIT_POLICY", "The target is outside the declared bounds.", "Move or clear the target before choosing placements.")
    _require(type(video) is list and 1 <= len(video) <= MAX_SHOTS and type(audio) is list and 1 <= len(audio) <= MAX_AUDIO
             and type(pins) is dict and 1 <= len(pins) <= MAX_SHOTS + MAX_AUDIO, "EDIT_COUNT",
             "The edit exceeds the bounded placement or source count.", "Split the edit or remove unused sources.")
    _require(all(_matches(_ID, k) and _keys(v, "revision_id", "sha256")
                 and _matches(_REV, v["revision_id"]) and _matches(_SHA, v["sha256"]) for k, v in pins.items()),
             "EDIT_SOURCE_PIN", "A source lacks an exact revision and checksum.", "Select a retained immutable video or PCM revision.")
    ids, used, occurrences = set(), {}, {}

    def placement(p, fields):
        _require(_keys(p, "id", "start_frame", "end_frame", "purpose", *fields) and _matches(_ID, p["id"])
                 and p["id"] not in ids and _frames(p["start_frame"]) and _frames(p["end_frame"], 1)
                 and p["start_frame"] < p["end_frame"] and _reason(p["purpose"]),
                 "EDIT_PLACEMENT", "A placement is invalid or repeats a placement ID.", edit)
        ids.add(p["id"])

    def source(logical, kind):
        _require(_matches(_ID, logical) and logical in pins and used.get(logical, kind) == kind,
                 "EDIT_SOURCE_PIN", "A placement lacks the required measured source pin.", edit)
        used[logical] = kind

    previous, previous_overlap = None, 0
    for p in video:
        placement(p, ("source_id", "source_in_frame", "transition", "repeat_of"))
        source(p["source_id"], "video")
        _require(_frames(p["source_in_frame"]), "EDIT_TRIM", "The video has an invalid source offset.", edit)
        t = p["transition"]
        _require(_keys(t, "kind", "frames") and t["kind"] in ("cut", "crossfade") and
                 ((t["kind"] == "cut" and _frames(t["frames"], 0, 0))
                  or (t["kind"] == "crossfade" and _frames(t["frames"], 1, MAX_TRANSITION))),
                 "EDIT_TRANSITION", "The transition is not a bounded explicit cut or crossfade.", edit)
        overlap = t["frames"]
        if previous is None:
            valid = p["start_frame"] == 0 and overlap == 0
        else:
            valid = (p["start_frame"] == previous["end_frame"] - overlap
                     and previous["start_frame"] < p["start_frame"]
                     and previous["end_frame"] < p["end_frame"]
                     and previous_overlap + overlap < previous["end_frame"] - previous["start_frame"])
        _require(valid, "EDIT_VIDEO_COVERAGE", "The video has a gap, undeclared overlap or crowded transition.", edit)
        ident = pins[p["source_id"]]["revision_id"]
        first = occurrences.setdefault(ident, p["id"])
        _require((first == p["id"] and p["repeat_of"] is None) or
                 (first != p["id"] and p["repeat_of"] == first), "EDIT_REPETITION",
                 "A repeated source revision is not declared as an intentional motif.", edit)
        previous, previous_overlap = p, overlap

    end = previous["end_frame"]
    cursor, voiced = 0, {}
    for p in audio:
        placement(p, ("kind", "source_id", "repeat_of"))
        _require(p["start_frame"] == cursor, "EDIT_AUDIO_COVERAGE",
                 "The audio track has a gap or overlap.", "Place whole measured narration or declare an explicit silent interval.")
        if p["kind"] == "narration":
            source(p["source_id"], "audio")
            first = voiced.setdefault(pins[p["source_id"]]["revision_id"], p["id"])
            _require((first == p["id"] and p["repeat_of"] is None) or
                     (first != p["id"] and p["repeat_of"] == first), "EDIT_REPETITION",
                     "Reusing the same speech take must be an explicit editorial decision.", edit)
        else:
            _require(p["kind"] == "silence" and p["source_id"] is None and p["repeat_of"] is None, "EDIT_AUDIO_KIND",
                     "Only whole narration and explicit silence are supported.", "Do not attach a source to silence or imply licensed audio support.")
        cursor = p["end_frame"]
    _require(cursor == end, "EDIT_AUDIO_COVERAGE", "The speech/silence track and visual edit have different endpoints.",
             "Match explicit speech and silence to the measured visual edit. Audio cannot extend video coverage.")
    _require(used.keys() == pins.keys(), "EDIT_UNUSED_PIN", "The edit contains undeclared source pins.", "Remove unused source revisions.")
    _require(floor is None or end >= floor, "EDIT_DURATION_FLOOR", "The visual edit falls below the declared minimum.",
             "Choose a longer measured visual edit or lower the minimum. Do not pad with audio or frozen frames.")
    _require(maximum is None or end <= maximum, "EDIT_DURATION_MAXIMUM", "The visual edit exceeds the chosen maximum.",
             "Trim measured visual coverage or raise or remove the maximum explicitly.")
    return end, used


def _bound_asset(asset_store, pin, kind):
    try:
        asset = asset_store.get(pin["revision_id"])
        _require(asset.kind == kind and asset.sha256 == pin["sha256"], "EDIT_SOURCE_PIN",
                 "A retained source no longer matches its kind or checksum.", "Restore or explicitly replace the pinned revision.")
        _require(type(asset.size_bytes) is int and 0 < asset.size_bytes <= DEFAULT_LIMITS.max_input_bytes,
                 "EDIT_SOURCE_BYTES", "A retained source exceeds the per-file byte envelope.",
                 "Choose a supported measured source revision.")
        return asset
    except (Conflict, OSError):
        raise MediaError("EDIT_SOURCE_UNAVAILABLE", "A retained source could not be verified in this workspace.",
                         "Restore the exact original bytes or select a new revision.") from None


def _read_verified(asset_store, asset, *, limit, destination=None):
    """Authenticate the exact bytes read from a bounded no-follow descriptor.

    For a decoder, publish only to a caller-owned private temporary directory.
    The live source pathname is not passed to or reopened by the decoder.
    Workspace parent directories and the scratch area must be trusted private
    storage; this is not authority or inode fencing against a privileged writer.
    """
    path = asset_store.path(asset, verify=False)
    size = asset.size_bytes
    if type(size) is not int or not 0 < size <= limit:
        raise OSError("Invalid retained source size")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as incoming:
        observed = os.fstat(incoming.fileno())
        if not stat.S_ISREG(observed.st_mode) or observed.st_size != size:
            raise OSError("Invalid retained descriptor")
        if destination is None:
            data = incoming.read(size + 1)
            if len(data) != size or hashlib.sha256(data).hexdigest() != asset.sha256:
                raise OSError("Retained bytes do not match")
            return data
        checksum, remaining = hashlib.sha256(), size
        with destination.open("xb") as output:
            while remaining:
                block = incoming.read(min(1024 * 1024, remaining))
                if not block:
                    raise OSError("Retained bytes were truncated")
                output.write(block)
                checksum.update(block)
                remaining -= len(block)
            if incoming.read(1) or checksum.hexdigest() != asset.sha256:
                raise OSError("Retained bytes do not match")
    return None


def _snapshot_dir(asset_store, size):
    parent = asset_store.private_directory("work")
    disk_preflight(parent, required_bytes=size, limits=DEFAULT_LIMITS)
    return tempfile.TemporaryDirectory(prefix="measured-read-", dir=parent)


def _probe(asset_store, asset, pin, kind, runner):
    try:
        _require(time.monotonic() < runner.deadline, "EDIT_MEASURE_TIMEOUT", "The source measurement budget expired.",
                 "Choose fewer retained sources or split the edit.")
        with _snapshot_dir(asset_store, asset.size_bytes) as directory:
            path = Path(directory) / ("measured.mp4" if kind == "video" else "measured.wav")
            _read_verified(asset_store, asset, limit=DEFAULT_LIMITS.max_input_bytes, destination=path)
            measured = probe_video(path, runner=runner) if kind == "video" else probe_audio(path)
        fields = _VIDEO_META if kind == "video" else _AUDIO_META
        known = asset.metadata
        _require(all(type(known.get(key)) is int and known[key] == measured[key] for key in fields),
                 "EDIT_MEASUREMENT", "The retained and decoded source measurements differ.",
                 "Restore the source and measurement; do not guess from container duration.")
        _require(time.monotonic() < runner.deadline, "EDIT_MEASURE_TIMEOUT", "The source measurement budget expired.",
                 "Choose fewer retained sources or split the edit.")
        return {**pin, "kind": kind, "provenance": asset.provenance, "measurements": measured}
    except (Conflict, OSError, AttributeError, UnicodeError, RecursionError, json.JSONDecodeError):
        raise MediaError("EDIT_SOURCE_UNAVAILABLE", "A retained source could not be verified in this workspace.",
                         "Restore the exact original bytes or select a new revision.") from None


def _caption_track(asset_store, run_id, audio, sources):
    narration = [p for p in audio if p["kind"] == "narration"]
    if run_id is None:
        return {"status": "not_assessed" if narration else "not_applicable",
                "proof": None, "cues": [], "auditory_transcript": "not_assessed", "word_alignment": False}
    try:
        saved = asset_store.get(asset_store.store.artifact_for_run(run_id, "_timeline"))
        revision = asset_store.store.load_revision(run_id)
        _require(saved.kind == "json" and 0 < saved.size_bytes <= MAX_DOCUMENT_BYTES,
                 "EDIT_CAPTION_PIN", "The retained caption timeline is not a bounded JSON artifact.",
                 "Select an intact local caption-evidence run.")
        with _snapshot_dir(asset_store, saved.size_bytes) as directory:
            path = Path(directory) / "caption-proof.json"
            _read_verified(asset_store, saved, limit=MAX_DOCUMENT_BYTES, destination=path)
            data = read_timeline(path)
        report = verify_pinned_caption_report(data, saved.metadata.get("pinned_caption_evidence"), revision)
        original = [p for p in data["audio"] if p["kind"] == "narration"]
        keys = ("id", "asset_id", "asset_revision_id", "start_frame", "duration_frames", "sample_rate", "sample_count")
        def expected(p):
            logical = p["source_id"]
            return (p["id"], logical, sources[logical]["revision_id"], p["start_frame"],
                    p["end_frame"] - p["start_frame"], p["sample_rate"], p["sample_count"])
        _require([tuple(p[k] for k in keys) for p in original] == [expected(p) for p in narration]
                 and all(data["source_hashes"][p["source_id"]] == sources[p["source_id"]]["sha256"] for p in narration),
                 "EDIT_CAPTION_PIN", "The caption proof does not match this whole measured speech track.",
                 "Select proof for these exact source revisions and speech placements; no cues were inferred.")
        return {"status": report["coverage"], "cues": data["captions"],
                "proof": {"timeline_revision_id": saved.revision_id, "timeline_sha256": saved.sha256,
                          "report_sha256": report["report_sha256"], "execution_sha256": revision.digest},
                "auditory_transcript": report["auditory_transcript"], "word_alignment": False}
    except (Conflict, AttributeError, KeyError, OSError):
        raise MediaError("EDIT_CAPTION_PIN", "The retained caption evidence is unavailable.",
                         "Select an intact local caption-evidence run or omit captions as not assessed.") from None


def compile_measured_edit(request, *, asset_store):
    """Use scoped retained sources and bounded scratch; no durable writes or dispatch authority."""
    _require(type(asset_store) is AssetStore, "EDIT_SCOPE", "An established scoped asset store is required.",
             "Resolve existing workspace authority before compiling the edit.")
    end, used = _precheck(request)
    # One deadline for all subprocesses, including when tracks share sources.
    runner = ToolRunner(limits=DEFAULT_LIMITS)
    bindings, unique = {}, {}
    for logical in sorted(used):
        pin, kind = request["sources"][logical], used[logical]
        key = (pin["revision_id"], pin["sha256"], kind)
        if key not in unique:
            unique[key] = _bound_asset(asset_store, pin, kind)
        bindings[logical] = key
    _require(sum(s.size_bytes for s in unique.values()) <= MAX_SOURCE_BYTES, "EDIT_SOURCE_BYTES",
             "The complete source inventory exceeds the aggregate byte envelope.",
             "Choose fewer retained sources or split the edit.")
    measured = {key: _probe(asset_store, asset, {"revision_id": key[0], "sha256": key[1]}, key[2], runner)
                for key, asset in unique.items()}
    sources = {logical: measured[key] for logical, key in bindings.items()}
    video, audio, notes = [], [], []
    for p in request["video"]:
        source = sources[p["source_id"]]
        m = source["measurements"]
        length = p["end_frame"] - p["start_frame"]
        source_out = p["source_in_frame"] + length
        _require(source_out * m["duration_den"] <= FPS * m["duration_num"],
                 "EDIT_VIDEO_SHORT", "A source trim ends beyond decoded video coverage.",
                 "Reduce the trim or select a longer measured video; no frozen frames are inserted.")
        video.append({**p, "source_out_frame": source_out, "asset_revision_id": source["revision_id"]})
        if (m["fps_num"], m["fps_den"]) != (FPS, 1):
            notes.append({"placement_id": p["id"], "code": "NORMALIZE_FRAME_RATE", "source_fps": [m["fps_num"], m["fps_den"]]})
    for p in request["audio"]:
        entry = {**p, "asset_revision_id": None, "source_in_sample": None, "source_out_sample": None,
                 "sample_count": None, "sample_rate": None}
        if p["kind"] == "narration":
            source = sources[p["source_id"]]
            m = source["measurements"]
            sample_rate, count = m["sample_rate"], m["sample_count"]
            extra = Fraction(p["end_frame"] - p["start_frame"], FPS) - Fraction(count, sample_rate)
            _require(0 <= extra <= Fraction(1, FPS), "EDIT_SPEECH_TIMING_HOLD",
                     "Whole original-rate speech does not fit this measured window.",
                     "Revise timing with explicit silence; do not stretch, clip, or repurchase speech.")
            _require(m["nonzero_samples"] > 0 and m["clipped_samples"] == 0, "EDIT_SPEECH_SIGNAL",
                     "The purported narration is silent or clipped.", "Use a valid retained narration source or declare silence.")
            entry.update(asset_revision_id=source["revision_id"], source_in_sample=0, source_out_sample=count,
                         sample_count=count, sample_rate=sample_rate)
            if extra:
                notes.append({"placement_id": p["id"], "code": "FRAME_ROUNDING", "seconds": [extra.numerator, extra.denominator]})
        audio.append(entry)
    caption = _caption_track(asset_store, request["caption_run_id"], audio, sources)
    target = request["duration"]["target_frames"]
    result = {"schema_version": SCHEMA, "scope": asset_store.store.scope.to_dict(),
              "timebase": {"video": [1, FPS], "audio": "native_samples", "captions": "milliseconds"},
              "request": request, "duration_frames": end, "target_delta_frames": None if target is None else end - target,
              "audio_policy": "external_narration" if any(p["kind"] == "narration" for p in audio) else "fully_silent",
              "visual_source_audio": "discard", "sources": sources, "video": video, "audio": audio, "captions": caption,
              "diagnostics": notes, "provider_dispatch_authorized": False, "production_qualified": False}
    encoded = canonical(result)
    data = encoded.encode("utf-8")
    _require(len(data) <= MAX_DOCUMENT_BYTES, "EDIT_SIZE", "The measured revision exceeds its byte limit.",
             "Split the plan into smaller edits.")
    return MeasuredEdit(encoded, hashlib.sha256(data).hexdigest())


def persist_measured_edit(request, *, asset_store):
    """Save only a validated immutable JSON asset; this creates no run or ledger entry."""
    edit = compile_measured_edit(request, asset_store=asset_store)
    with tempfile.TemporaryDirectory(prefix="measured-edit-", dir=asset_store.private_directory("work")) as directory:
        path = Path(directory) / "edit.json"
        path.write_bytes(edit._json.encode("utf-8"))
        saved = asset_store.ingest(path, asset_id="_measured_edit", kind="json", provenance="derived_offline",
                                  metadata={"schema_version": SCHEMA, "timeline_digest": edit.digest})
    return saved, edit


def reopen_measured_edit(revision_id, expected_digest, *, asset_store):
    """Re-probe against the exact saved digest without mutating any retained record."""
    try:
        saved = asset_store.get(revision_id)
        _require(_matches(_SHA, expected_digest) and saved.kind == "json" and saved.asset_id == "_measured_edit"
                 and saved.size_bytes <= MAX_DOCUMENT_BYTES and saved.sha256 == expected_digest
                 and saved.metadata == {"schema_version": SCHEMA, "timeline_digest": expected_digest},
                 "EDIT_REPLAY", "The retained edit does not match its version or identity.", "Select the exact compatible revision.")
        raw = _read_verified(asset_store, saved, limit=MAX_DOCUMENT_BYTES)
        document = json.loads(raw)
        current = compile_measured_edit(document["request"], asset_store=asset_store)
        _require(current.digest == expected_digest and current._json.encode("utf-8") == raw, "EDIT_REPLAY",
                 "The retained edit no longer reproduces its measured revision.", "Restore the original source pins or save a new edit.")
        return current
    except (Conflict, KeyError, TypeError, OSError, UnicodeError, RecursionError, json.JSONDecodeError):
        raise MediaError("EDIT_REPLAY", "The retained measured edit is unavailable.", "Restore the exact measured edit bytes.") from None


def affected_placements(before, after):
    """Compare two verified revisions: includes crossfade neighbours and changed cue IDs."""
    old, new = before.to_dict(), after.to_dict()
    _require(old["scope"] == new["scope"], "EDIT_SCOPE", "Cross-workspace edit comparison is unsupported.",
             "Compare revisions from the same workspace.")
    result = {}
    for track in ("video", "audio"):
        sides = [{p["id"]: p for p in d[track]} for d in (old, new)]
        changed = {pid for pid in sides[0].keys() | sides[1].keys() if sides[0].get(pid) != sides[1].get(pid)}
        direct = frozenset(changed)
        if track == "video":
            for d in (old, new):
                for left, right in zip(d[track], d[track][1:]):
                    if right["transition"]["frames"] and (left["id"] in direct or right["id"] in direct):
                        changed.update((left["id"], right["id"]))
        result[track] = sorted(changed)
    old_cues, new_cues = ({p["id"]: p for p in d["captions"]["cues"]} for d in (old, new))
    speech_ids = {p["id"] for d in (old, new) for p in d["audio"] if p["kind"] == "narration"}
    # Cue text and timestamps can be byte-identical while evidence changes. A
    # whole-track report binds every cue; when it is invalidated, so are all
    # its old/new cues, including coverage-only changes with no visible rows.
    metadata = [{k: v for k, v in d["captions"].items() if k != "cues"} for d in (old, new)]
    proof_changed = metadata[0] != metadata[1] or (
        any(e["proof"] is not None for e in metadata) and bool(speech_ids.intersection(result["audio"])))
    result["caption_proof_invalidated"] = proof_changed
    result["captions"] = sorted(pid for pid in old_cues.keys() | new_cues.keys()
                                if proof_changed or old_cues.get(pid) != new_cues.get(pid))
    return result


def legacy_cut_projection(edit):
    """Bridge to the existing offline renderer only for its already supported cut profile."""
    d = edit.to_dict()
    _require(450 <= d["duration_frames"] <= 1800 and all(not p["transition"]["frames"] for p in d["video"]),
             "EDIT_RENDERER_UNSUPPORTED", "The legacy renderer does not support this duration or transition.",
             "Keep the measured edit for a compatible renderer; do not remove transitions or change duration silently.")
    video = [{"id": p["id"], "asset_id": p["source_id"], "asset_revision_id": p["asset_revision_id"],
              "start_frame": p["start_frame"], "duration_frames": p["end_frame"] - p["start_frame"],
              "source_in_frame": p["source_in_frame"]} for p in d["video"]]
    audio = []
    for p in d["audio"]:
        length = p["end_frame"] - p["start_frame"]
        audio.append({"id": p["id"], "kind": p["kind"], "asset_id": p["source_id"],
                      "asset_revision_id": p["asset_revision_id"], "start_frame": p["start_frame"], "duration_frames": length,
                      "source_in_sample": 0, "sample_count": length * 1600 if p["kind"] == "silence" else p["sample_count"],
                      "sample_rate": 48000 if p["kind"] == "silence" else p["sample_rate"]})
    pins = d["sources"]
    _require(all(p["source_in_frame"] <= 1800 for p in video), "EDIT_RENDERER_UNSUPPORTED",
             "The legacy renderer cannot represent that source offset.", "Use a compatible renderer; do not trim silently.")
    return validate_timeline({"schema_version": LEGACY_SCHEMA, "fps": FPS, "width": 720, "height": 1280,
                "duration_frames": d["duration_frames"], "video": video, "audio": audio, "captions": d["captions"]["cues"],
                "source_revisions": {k: v["revision_id"] for k, v in pins.items()},
                "source_hashes": {k: v["sha256"] for k, v in pins.items()},
                "source_metadata": {k: v["measurements"] for k, v in pins.items()}, "diagnostics": [],
                "audio_policy": d["audio_policy"], "caption_precision": "utterance_window",
                "caption_status": {"complete": "measured_utterance_windows", "not_applicable": "not_applicable"}.get(
                    d["captions"]["status"], "inconclusive")})
