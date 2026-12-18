"""Bounded native preparation for an exact completed synthetic fixture run."""
from dataclasses import dataclass, replace
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import struct
from tempfile import TemporaryDirectory
import wave

from ..db import Conflict
from .assets import AssetStore
from .audio import SAMPLE_RATE
from .execution import digest_json
from .measured_edit import _read_verified
from .media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, disk_preflight
from .mix_evidence import _completed_mix_snapshot
from .offline_mix_plan import compile_offline_mix_plan
from .offline_pcm_assembly import PreparedFixtureSpeech, _verify_prepared


_SOURCE_BYTES = 24 * 1024 * 1024
_TIMELINE_BYTES = 262_144
_GAIN_DEN = 1_000_000
_LIMITS = replace(DEFAULT_LIMITS, max_input_bytes=_SOURCE_BYTES, max_output_bytes=SAMPLE_RATE * 60 * 4,
                  max_temporary_bytes=36 * 1024 * 1024, max_memory_bytes=1_073_741_824,
                  max_process_seconds=25, max_operation_seconds=30, max_tool_output_bytes=16_384, threads=1)
_ARGS_PREFIX = ("-nostdin", "-v", "error", "-n", "-threads", "1", "-filter_threads", "1",
                "-xerror", "-err_detect", "explode", "-protocol_whitelist", "file",
                "-f", "wav", "-i", "source.wav", "-map", "0:a:0", "-vn")


@dataclass(frozen=True)
class NativeFixtureSpeech:
    prepared: PreparedFixtureSpeech
    timeline_sha256: str
    plan_sha256: str
    source_peak_s16: int
    normalized_peak_s16: int
    attenuation_parts_per_million: int
    normalized_samples_per_channel: int


def _cancelled(cancel):
    if cancel():
        raise MediaError("MEDIA_CANCELLED", "The local fixture preparation was cancelled.")


def _pcm_peak(raw):
    return max((abs(sample) for (sample,) in struct.iter_unpack("<h", raw)), default=0)


def _source_peak(original, pin, cancel):
    # The fixture adapter is intentionally narrower than the plan/assembler.
    if pin["sample_width_bytes"] != 2:
        raise MediaError("MIX_PREP_SOURCE", "The native fixture requires a pinned s16 PCM take.")
    try:
        with wave.open(io.BytesIO(original), "rb") as source:
            remaining = pin["samples"][1]
            if (source.getframerate(), source.getnchannels(), source.getsampwidth(),
                    source.getnframes(), source.getcomptype()) != (pin["sample_rate"], pin["channels"], 2, remaining, "NONE"):
                raise MediaError("MIX_PREP_SOURCE", "The original speech profile or count differs from the exact source plan.")
            peak = 0
            while remaining:
                _cancelled(cancel)
                frames = min(remaining, 4_096)
                chunk = source.readframes(frames)
                if len(chunk) != frames * pin["channels"] * 2:
                    raise MediaError("MIX_PREP_SOURCE", "The original speech bytes do not cover the full pinned take.")
                peak = max(peak, _pcm_peak(chunk))
                remaining -= frames
    except (EOFError, OSError, wave.Error, struct.error):
        raise MediaError("MIX_PREP_SOURCE", "The exact source is not readable s16 PCM.") from None
    if not 1 < peak < 32_767:
        raise MediaError("MIX_PREP_SOURCE_SIGNAL", "The exact source is silent or has clipped samples.")
    return peak


def _checked_file(path, limit, *, digest_only=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as opened:
        info = os.fstat(opened.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
            raise OSError("invalid fixture scratch descriptor")
        if digest_only:
            digest, remaining = hashlib.sha256(), info.st_size
            while remaining:
                chunk = opened.read(min(65_536, remaining))
                if not chunk:
                    raise OSError("incomplete fixture scratch bytes")
                digest.update(chunk)
                remaining -= len(chunk)
            if opened.read(1):
                raise OSError("fixture scratch bytes changed")
            return digest.hexdigest()
        data = opened.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise OSError("incomplete fixture scratch bytes")
        return data


def _prepare_native(work_root, plan, window, asset, original, cancel):
    _cancelled(cancel)
    pin = window["source"]
    maximum = window["resampled_count_max"] * 4
    if len(original) > _SOURCE_BYTES or len(original) + maximum > _LIMITS.max_temporary_bytes:
        raise MediaError("MIX_PREP_SIZE", "The native fixture exceeds its scratch envelope.")
    if (asset.kind != "audio" or asset.provenance != "synthetic_offline"
            or asset.asset_id != pin["asset_id"] or asset.revision_id != pin["revision_id"]
            or asset.size_bytes != len(original) or asset.sha256 != pin["sha256"]
            or hashlib.sha256(original).hexdigest() != pin["sha256"]):
        raise MediaError("MIX_PREP_SOURCE", "The retained fixture source does not match the exact speech pin.")
    before_peak = _source_peak(original, pin, cancel)
    ceiling = plan["gain_policy"]["sample_peak_ceiling_s16"]
    gain = min(_GAIN_DEN, (ceiling * _GAIN_DEN) // before_peak)
    gain_text = f"{gain // _GAIN_DEN}.{gain % _GAIN_DEN:06d}"
    # Keep the resampler and gain in floating point until final PCM quantization.
    # No tempo or duration filter, no automatic normalization, no gain increase.
    filters = f"aformat=sample_fmts=fltp,aresample=48000:async=0:osf=fltp,volume={gain_text}:precision=double"
    disk_preflight(work_root, required_bytes=len(original) + maximum, limits=_LIMITS)
    with TemporaryDirectory(prefix="speech-prep-", dir=work_root) as name:
        scratch = Path(name)
        source_path = scratch / "source.wav"
        with source_path.open("xb") as output:
            output.write(original)
        if _checked_file(source_path, _SOURCE_BYTES, digest_only=True) != pin["sha256"]:
            raise MediaError("MIX_PREP_SOURCE", "The private speech snapshot changed before preparation.")
        runner = ToolRunner(limits=_LIMITS, cancelled=cancel)
        runner.run("ffmpeg", [*_ARGS_PREFIX, "-af", filters, "-ac", "2", "-ar", "48000",
                             "-c:a", "pcm_s16le", "-f", "s16le", "prepared.pcm"],
                   cwd=scratch, timeout=25, output_limit=16_384, file_limit=maximum)
        _cancelled(cancel)
        if _checked_file(source_path, _SOURCE_BYTES, digest_only=True) != pin["sha256"]:
            raise MediaError("MIX_PREP_SOURCE", "The private speech snapshot changed during preparation.")
        raw = _checked_file(scratch / "prepared.pcm", maximum)
    take = PreparedFixtureSpeech(asset, original, raw, hashlib.sha256(raw).hexdigest(), SAMPLE_RATE, 2, 2)
    _verify_prepared(take, window, ceiling)
    _cancelled(cancel)
    return NativeFixtureSpeech(take, plan["timeline_sha256"], plan["plan_sha256"], before_peak,
                               _pcm_peak(raw), gain, len(raw) // 4)


def prepare_scoped_fixture_speech(run_id, placement_id, *, asset_store, cancelled=None):
    """Read one actual same-run fixture take; no provider, publish or route."""
    if type(asset_store) is not AssetStore or (cancelled is not None and not callable(cancelled)):
        raise MediaError("MIX_PREP_SCOPE", "Existing authorized local fixture scope is required.")
    store = asset_store.store

    def stop():
        if cancelled is not None and cancelled():
            return True
        state = store.get_run(run_id) or {}
        return state.get("state") != "review" or state.get("cancel_requested", True)

    try:
        revision, complete, artifacts, producer_requests = _completed_mix_snapshot(store, run_id)
        _cancelled(stop)
        timeline_asset = artifacts["_timeline"]
        timeline = json.loads(_read_verified(asset_store, timeline_asset, limit=_TIMELINE_BYTES))
        if digest_json(timeline) != timeline_asset.metadata["timeline_digest"]:
            raise MediaError("MIX_PREP_SOURCE", "The finished fixture timeline differs from its original pin.")
        plan = compile_offline_mix_plan(timeline)
        window = next((w for w in plan["windows"] if w["placement_id"] == placement_id and w["kind"] == "narration"), None)
        if window is None:
            raise MediaError("MIX_PREP_WINDOW", "Select an exact narration window in the completed fixture.")
        pin = window["source"]
        if complete.get(pin["asset_id"]) != pin["revision_id"]:
            raise MediaError("MIX_PREP_SOURCE", "The speech input is not the same run's exact source.")
        asset = asset_store.get(pin["revision_id"])
        original = _read_verified(asset_store, asset, limit=_SOURCE_BYTES)
        work = asset_store.private_directory("work")
        prepared = _prepare_native(work, plan, window, asset, original, stop)
        _cancelled(stop)
        asset_store.path(asset, verify=True)
        current_revision, current_assets, current_artifacts, current_producers = _completed_mix_snapshot(store, run_id)
        if (current_revision.digest, current_assets, current_artifacts, current_producers) != (
                revision.digest, complete, artifacts, producer_requests):
            raise MediaError("MIX_PREP_SOURCE", "The scoped source or its producer binding changed during preparation.")
        _cancelled(stop)
        return prepared
    except MediaError:
        raise
    except (Conflict, OSError, ValueError, TypeError, KeyError, RecursionError):
        raise MediaError("MIX_PREP_UNAVAILABLE", "The local fixture could not be prepared within its exact pins.") from None
