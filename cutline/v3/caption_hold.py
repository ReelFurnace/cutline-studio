"""Private witness for the opted-in offline caption compiler's placement holds."""
from contextlib import ExitStack
from dataclasses import dataclass
from io import BytesIO
import hashlib
import json
import os
import re
import sqlite3
import stat
import wave

from ..db import Conflict
from .assets import AssetRevision
from .execution import canonical, digest_json
from .media_probe import MediaError
from .speech import CAPTION_COMPILER_VERSION, CAPTION_METHOD, NATIVE_RATE, matches_raw_speech


_SHORT = "SPEECH_WINDOW_SHORT"
_EXCESS = "SPEECH_WINDOW_EXTRA_SILENCE"
_IDS = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
_REVISION = re.compile(r"asset_[0-9a-f]{32}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_DISPLAY = re.compile(r"The (?P<planned>[1-9][0-9]{0,3})-frame narration slot "
                      r"(?:(?P<short>is) (?P<short_ms>[0-9]{1,5}(?:\.[0-9]{1,3})?) ms too short|"
                      r"leaves (?P<excess_ms>[0-9]{1,5}(?:\.[0-9]{1,3})?) ms of unexplained silence)\. "
                      r"The saved audio needs (?P<required>[1-9][0-9]{0,3}) frames at 30 fps\. "
                      r"Review the edit; the original audio was kept\.\Z")
_FPS = 30
# The current pinned local fixture, not a new product or provider duration limit.
_MAX_FRAMES = 1800
_MAX_SAMPLES = 60 * NATIVE_RATE


@dataclass(frozen=True)
class SpeechWindowEvidence:
    placement_id: str
    audio_id: str
    asset_revision_id: str
    asset_sha256: str
    speech_request_sha256: str
    planned_frames: int
    sample_count: int
    sample_rate: int

    def code(self):
        names = ((self.placement_id, _IDS), (self.audio_id, _IDS),
                 (self.asset_revision_id, _REVISION), (self.asset_sha256, _SHA),
                 (self.speech_request_sha256, _SHA))
        if (any(type(value) is not str or not pattern.fullmatch(value) for value, pattern in names)
                or type(self.planned_frames) is not int or not 1 <= self.planned_frames <= _MAX_FRAMES
                or type(self.sample_count) is not int or not 1 <= self.sample_count <= _MAX_SAMPLES
                or type(self.sample_rate) is not int or self.sample_rate != NATIVE_RATE):
            return None
        delta = self.sample_count * _FPS - self.planned_frames * self.sample_rate
        return _SHORT if delta > 0 else _EXCESS if delta < -self.sample_rate else None

    def public_message(self, code):
        # No identifiers, raw exception text or signed data reach the reader.
        delta = abs(self.sample_count * _FPS - self.planned_frames * self.sample_rate)
        denominator = _FPS * self.sample_rate
        micros = (delta * 2_000_000 + denominator) // (2 * denominator)
        millis, sub = divmod(micros, 1000)
        frames = (self.sample_count * _FPS + self.sample_rate - 1) // self.sample_rate
        magnitude = f"{millis}.{sub:03d}".rstrip("0").rstrip(".")
        change = f"is {magnitude} ms too short" if code == _SHORT else f"leaves {magnitude} ms of unexplained silence"
        return (f"{code}: The {self.planned_frames}-frame narration slot {change}. "
                f"The saved audio needs {frames} frames at 30 fps. Review the edit; the original audio was kept.")


class PinnedSpeechWindowMismatch(MediaError):
    def __init__(self, evidence, code, message, action):
        self.window = evidence
        super().__init__(code, message, action)


def _window_code(message):
    if not isinstance(message, str):
        return None
    return next((code for code in (_SHORT, _EXCESS) if message.startswith(code + ": The ")), None)


def public_timing_hold(result):
    """Read-only presentation of a previously validated, still-current hold.

    The stored message was generated from checked PCM/placement evidence by
    this module. Recognize only that bounded format and the current failed
    timeline node. Historical events remain generic and no source IDs leak.
    """
    message = result["public_error"]
    code = _window_code(message)
    if code is None or result["state"] != "hold" or result["cancel_requested"]:
        return None
    match = _DISPLAY.fullmatch(message.split(": ", 1)[1])
    if match is None or bool(match["short"]) != (code == _SHORT):
        return None
    node = next((node for node in result["nodes"] if node["node_id"] == "compile:timeline"), None)
    generic = f"{code}: A local node stopped. Saved inputs were kept; review the issue before resuming."
    if node is None or node["kind"] != "timeline" or node["state"] != "failed" or node["reason"] != generic:
        return None
    planned, required = int(match["planned"]), int(match["required"])
    if not (1 <= planned <= _MAX_FRAMES and 1 <= required <= _MAX_FRAMES
            and (planned < required if code == _SHORT else planned > required)):
        return None
    millis = match["short_ms"] if code == _SHORT else match["excess_ms"]
    whole, _, fractional = millis.partition(".")
    micros = int(whole) * 1000 + int(fractional.ljust(3, "0"))
    # Reconcile rounded display magnitude with the frame counts. Original PCM
    # is not opened again during status polling; it is rechecked before edits.
    frames = abs(planned - required)
    if (code == _SHORT and not (frames - 1) * 1_000_000 < micros * _FPS <= frames * 1_000_000 + _FPS // 2
            or code == _EXCESS and not frames * 1_000_000 - _FPS // 2 <= micros * _FPS < (frames + 1) * 1_000_000):
        return None
    return {"schema_version": "cutline.speech-timing-hold.v1", "code": code,
            "planned_frames": planned, "required_frames": required, "fps": _FPS,
            "difference_microseconds": micros, "original_audio_retained": True,
            "automatic_correction": False}


def current_public_hold(result):
    """Do not expose a formerly current numeric hold after its state changes."""
    message = result["public_error"]
    code = _window_code(message)
    if code is None or public_timing_hold(result) is not None:
        return message
    return f"{code}: A local node stopped. Saved inputs were kept; review the issue before resuming."


def _verified_wav(root, asset, evidence):
    # This producer emits one canonical 16-bit PCM WAV. Verify the same
    # bounded byte stream that we parse, through descriptors which never
    # follow a substituted workspace subdirectory or asset symlink.
    name = evidence.asset_revision_id + ".wav"
    size = 44 + 2 * evidence.sample_count
    if asset.relative_path != "v3/assets/" + name or asset.size_bytes != size:
        return False
    root_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    file_flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC
    with ExitStack() as stack:
        directory = os.open(root, root_flags)
        stack.callback(os.close, directory)
        for component in ("v3", "assets"):
            directory = os.open(component, root_flags, dir_fd=directory)
            stack.callback(os.close, directory)
        fd = os.open(name, file_flags, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                return False
            raw = stream.read(size + 1)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != asset.sha256:
        return False
    with wave.open(BytesIO(raw), "rb") as pcm:
        return ((pcm.getnchannels(), pcm.getsampwidth(), pcm.getframerate(), pcm.getnframes(), pcm.getcomptype())
                == (1, 2, evidence.sample_rate, evidence.sample_count, "NONE")
                and len(pcm.readframes(evidence.sample_count)) == 2 * evidence.sample_count)


def checked_public_hold(store, cx, claim, code, evidence):
    """Called only after the caller's current-claim check, inside the same write transaction."""
    if (type(evidence) is not SpeechWindowEvidence or code not in (_SHORT, _EXCESS)
            or evidence.code() != code
            or claim.state != "running" or claim.node_id != "compile:timeline" or claim.receipt is not None):
        return None
    try:
        revision = store._read_revision(cx, claim.run_id)
        if (revision.compiler_version != CAPTION_COMPILER_VERSION or revision.mode != "offline"
                or revision.revision_id != claim.revision_id):
            return None
        nodes = {item.node_id: item for item in revision.nodes}
        timeline = nodes[claim.node_id]
        speech = nodes["audio:" + evidence.audio_id]
        if (timeline.request.get("caption_method") != CAPTION_METHOD
                or digest_json(timeline.to_dict()) != claim.node_digest or speech.node_id not in timeline.dependencies
                or speech.kind != "audio" or speech.asset_id != evidence.audio_id):
            return None
        placements = [p for p in revision.manifest["timeline"]["audio"] if p["id"] == evidence.placement_id]
        if (len(placements) != 1 or placements[0]["audio_id"] != speech.asset_id
                or placements[0]["duration_frames"] != evidence.planned_frames or placements[0]["source_in_frame"] != 0):
            return None
        plan = speech.request["speech"]
        if plan["request_sha256"] != evidence.speech_request_sha256:
            return None
        attempt = cx.execute("SELECT transport,receipt,asset_revision_id,request_json FROM v3_attempts WHERE id=?",
                             (claim.attempt_id,)).fetchone()
        if (attempt is None or tuple(attempt)[:3] != ("local", None, None)
                or not 0 < len(attempt["request_json"]) <= 65536):
            return None
        materialized = json.loads(attempt["request_json"])
        if (type(materialized) is not dict
                or set(materialized) != {"schema_version", "execution_revision_id", "node_digest", "input_assets", "provider_dispatch_authorized"}
                or materialized["schema_version"] != "cutline.node-request.v1"
                or canonical(materialized) != attempt["request_json"] or digest_json(materialized) != claim.request_digest
                or type(materialized["input_assets"]) is not list
                or materialized["execution_revision_id"] != claim.revision_id
                or materialized["node_digest"] != claim.node_digest or materialized["provider_dispatch_authorized"] is not False):
            return None
        saved = cx.execute("SELECT a.asset_id,a.revision_id,a.kind,a.sha256,a.size_bytes,a.relative_path,a.metadata_json,"
                           "a.provenance,a.producer_node_id,n.request_digest,t.run_id AS original_run,t.node_id AS original_node,"
                           "t.revision_id AS original_revision,t.state AS original_state,t.transport AS original_transport,"
                           "t.receipt AS original_receipt,t.asset_revision_id AS original_output "
                           "FROM v3_nodes n JOIN v3_assets a ON n.asset_revision_id=a.revision_id "
                           "JOIN v3_attempts t ON a.producer_attempt_id=t.id "
                           "WHERE n.run_id=? AND n.node_id=? AND n.state='done' AND n.kind='audio' AND a.revision_id=?",
                           (claim.run_id, speech.node_id, evidence.asset_revision_id)).fetchone()
        if (saved is None or saved["original_run"] != claim.run_id or saved["original_node"] != speech.node_id
                or saved["original_revision"] != claim.revision_id
                or (saved["original_state"], saved["original_output"]) not in
                (("completed", evidence.asset_revision_id), ("interrupted", None))
                or saved["original_transport"] != "local" or saved["original_receipt"] is not None
                or saved["producer_node_id"] != speech.node_id or saved["request_digest"] != digest_json(speech.to_dict())
                or saved["sha256"] != evidence.asset_sha256 or not 0 < len(saved["metadata_json"]) <= 262144):
            return None
        asset = AssetRevision(*tuple(saved)[:9])
        metadata = asset.metadata
        bound_input = {"revision_id": asset.revision_id, "sha256": asset.sha256, "kind": asset.kind,
                       "size_bytes": asset.size_bytes, "metadata_digest": digest_json(metadata)}
        if (canonical(metadata) != asset.metadata_json or not matches_raw_speech(asset, plan)
                or type(metadata["sample_count"]) is not int
                or metadata["sample_count"] != evidence.sample_count or type(metadata["sample_rate"]) is not int
                or metadata["sample_rate"] != evidence.sample_rate
                or materialized["input_assets"].count(bound_input) != 1 or not _verified_wav(store.root, asset, evidence)):
            return None
        return evidence.public_message(code)
    except (Conflict, OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError,
            wave.Error, EOFError, sqlite3.Error):
        # Diagnostic evidence is optional; never turn a malformed or stale
        # witness into either untrusted text or a new failure of the queue.
        return None
