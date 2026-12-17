"""Fixed private WebVTT witness for a single synthetic hard-cut attempt."""
from dataclasses import dataclass
from fractions import Fraction
import hashlib
import json
import os
import stat

from .caption_alignment import pinned_webvtt, verify_pinned_caption_report
from .execution import digest_json
from .hard_cut_native_normalize import _check, _live, _sealed_bytes
from .measured_edit import _read_verified
from .media_probe import MediaError, disk_preflight


_VTT_NAME = "candidate.vtt"
# The measured recipe reserves 16 KiB for control files. This 8 KiB
# sidecar is written only after all marker framehash files were removed.
_VTT_LIMIT = 8192
_TIMELINE_LIMIT = 262144
_AUDIO_SAMPLE_RATE = 48000
_VIDEO_TICKS_PER_SECOND = 15360


@dataclass(frozen=True)
class _PrivateVttPlan:
    wire: bytes
    coverage: str
    cue_count: int
    last_cue_end_ms: int
    projected_timeline_sha256: str
    source_caption_proof: tuple[str, str, str, str] | None


@dataclass(frozen=True)
class _PrivateVttFacts:
    sha256: str
    size_bytes: int
    coverage: str
    cue_count: int
    last_cue_end_ms: int
    projected_timeline_sha256: str
    source_timeline_revision_id: str | None
    source_timeline_sha256: str | None
    source_caption_report_sha256: str | None
    source_execution_sha256: str | None


def _prepare_private_vtt(edit, timeline, asset_store, speech_origin_run_id, origin, limits):
    """Resolve expected canonical bytes from the retained scope, not a supplied sidecar."""
    document = edit.to_dict()
    caption = document["captions"]
    pin, cues = caption["proof"], timeline["captions"]
    proof = None
    if timeline["audio_policy"] == "fully_silent":
        _check(origin is None and speech_origin_run_id is None and document["request"]["caption_run_id"] is None
               and pin is None and caption["status"] == "not_applicable" and not cues,
               "FINAL_VTT_PROOF", "The silent output must have no narrated caption proof or cues.")
        coverage = "not_applicable"
    else:
        _check(origin is not None and document["request"]["caption_run_id"] == speech_origin_run_id
               and caption["status"] == "complete" and bool(cues),
               "FINAL_VTT_PROOF", "Narrated private captions require a complete proof from the exact speech origin.")
        (execution_digest, _, artifacts, _), _ = origin
        source = artifacts["_timeline"]
        revision = asset_store.store.load_revision(speech_origin_run_id)
        original = json.loads(_read_verified(asset_store, source, limit=_TIMELINE_LIMIT))
        evidence = verify_pinned_caption_report(original, source.metadata.get("pinned_caption_evidence"), revision)
        _check(revision.digest == execution_digest and evidence["coverage"] == "complete"
               and evidence["timeline_sha256"] == source.sha256 and original["captions"] == cues
               and pin == {"timeline_revision_id": source.revision_id, "timeline_sha256": source.sha256,
                           "report_sha256": evidence["report_sha256"], "execution_sha256": execution_digest},
               "FINAL_VTT_PROOF", "The caption cues no longer match the exact completed speech proof.")
        proof = (source.revision_id, source.sha256, evidence["report_sha256"], execution_digest)
        coverage = "complete"
    wire = pinned_webvtt(timeline).encode("utf-8")
    _check(0 < len(wire) <= min(_VTT_LIMIT, limits.max_input_bytes, limits.max_output_bytes),
           "FINAL_VTT_LIMIT", "The canonical WebVTT exceeds the private control file budget.")
    return _PrivateVttPlan(wire, coverage, len(cues), cues[-1]["end_ms"] if cues else 0,
                           digest_json(timeline), proof)


def _identity(info):
    _check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
           "FINAL_VTT_BYTES", "The private sidecar is not a singly linked regular file.")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _write_private_vtt(attempt, plan, report, audio):
    runner = attempt.runner
    _live(runner)
    _check(audio.audio_clock == "continuous" and audio.audio_first_sample == 0
           and (audio.decoded_peak == 0 if plan.coverage == "not_applicable" else audio.decoded_peak > 0)
           and plan.last_cue_end_ms <=
               Fraction(report.exclusive_video_end_ticks * 1000, _VIDEO_TICKS_PER_SECOND)
           and plan.last_cue_end_ms <=
               Fraction(report.audio_program_samples_per_channel * 1000, _AUDIO_SAMPLE_RATE),
           "FINAL_VTT_CLOCK", "The sidecar cue endpoint or narration policy disagrees with the observed media clock.")
    disk_preflight(attempt.cwd, required_bytes=len(plan.wire), limits=attempt.recipe.media_limits)
    try:
        with (attempt.cwd / _VTT_NAME).open("xb") as output:
            _check(output.write(plan.wire) == len(plan.wire), "FINAL_VTT_BYTES",
                   "The private sidecar write is incomplete.")
            output.flush()
            os.fchmod(output.fileno(), 0o400)
            return _identity(os.fstat(output.fileno()))
    except OSError:
        raise MediaError("FINAL_VTT_BYTES", "The private sidecar could not be created exclusively.") from None


def _inspect_private_vtt(attempt, plan, original_identity):
    runner, path = attempt.runner, attempt.cwd / _VTT_NAME
    expected = (hashlib.sha256(plan.wire).hexdigest(), len(plan.wire))
    _live(runner)
    try:
        _check(_identity(path.lstat()) == original_identity,
               "FINAL_VTT_BYTES", "The private sidecar was replaced before verification.")
        observed = _sealed_bytes(path, len(plan.wire), runner)
        _check((observed.sha256, observed.size_bytes) == expected and _identity(path.lstat()) == original_identity,
               "FINAL_VTT_BYTES", "The retained sidecar does not match the canonical caption bytes.")
    except OSError:
        raise MediaError("FINAL_VTT_BYTES", "The private sidecar became unavailable.") from None
    _live(runner)
    proof = plan.source_caption_proof or (None, None, None, None)
    return _PrivateVttFacts(observed.sha256, observed.size_bytes, plan.coverage, plan.cue_count,
                            plan.last_cue_end_ms, plan.projected_timeline_sha256, *proof)
