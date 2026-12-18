"""Render and reassess the actual media bound to a parked private #83 gain.

The context lends a sealed scratch candidate only after native verification.
It grants no claim, active child, durable result, Review or publication.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
from tempfile import TemporaryDirectory

from ..db import Conflict
from .assets import AssetStore
from .hard_cut_final_audio_clock import observe_private_decoded_audio_clock
from .hard_cut_native_audio_observer import _audio_probe_args, _read_pcm
from .hard_cut_native_gain_evidence import PrivateGainFacts, observe_private_narration_gain
from .hard_cut_native_normalize import _check, _live, _sealed_bytes, _tick
from .hard_cut_normalized_evidence import SealedIntermediate
from .media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, disk_preflight
from .measured_edit import _read_verified
from .offline_mix_plan import compile_offline_mix_plan
from .offline_narration_gain import attenuate_offline_fixture_narration
from .offline_native_speech import _prepare_native
from .offline_pcm_assembly import assemble_offline_fixture_pcm
from .private_gain_revision import (GAIN_COMPILER, PrivateGainRevision, _guard_gain_parent_rows, _is, _ID,
                                    compile_private_gain_execution, is_parked_gain_admission)
from .private_gain_vault import existing_private_gain_assets, existing_private_gain_directory
from .store import V3Store


_MOV = ("-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0")
_PARENT = "parent.mp4"
_CANDIDATE = "gain.mp4"
_WAV = "mix.wav"
_PCM = "verified.pcm"
_MP4_LIMIT = 134_217_728
_CAPTION_LIMIT = 1_048_576
_VIDEO_BYTES = 720 * 1280 * 3 // 2
_HEX = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class PrivateGainMedia:
    execution_sha256: str
    parent_receipt_sha256: str
    video_frame_sequence_sha256: str
    video_frames: int
    program_samples: int
    caption_revision_id: str
    caption_sha256: str
    candidate_seal: SealedIntermediate
    facts: PrivateGainFacts
    candidate: Path


def _read_bound(assets, manifest, name):
    pin = manifest["inputs"][name]
    asset = assets.get(pin["revision_id"])
    if ((asset.sha256, asset.size_bytes) != (pin["sha256"], pin["size_bytes"])
            or asset.provenance != "synthetic_offline"):
        raise Conflict("The exact private gain input is unavailable.")
    return asset


def _recompile_binding(assets, revision, live):
    parent = revision.manifest["parent"]
    live()
    if compile_private_gain_execution(
            parent_run_id=parent["run_id"], parent_verify_attempt_id=parent["attempt_id"],
            parent_receipt_sha256=parent["receipt_sha256"], asset_store=assets) != revision:
        raise Conflict("The exact private gain parent changed.")
    live()


def _confirm_binding_rows(store, run_id, revision):
    # Close the parked-child and parent SQL checks together, last, in
    # one snapshot so a changed child during recompile cannot lend bytes.
    with store.tx(False) as cx:
        if store._read_revision(cx, run_id) != revision or not is_parked_gain_admission(cx, run_id):
            raise Conflict("An exact parked private gain request is required.")
        _guard_gain_parent_rows(cx, revision, root=store.root)


def _prepare_gain_source(directory, assets, revision, runner):
    manifest = revision.manifest
    timeline = json.loads(_read_verified(assets, _read_bound(assets, manifest, "_timeline"), limit=262_144))
    plan = compile_offline_mix_plan(timeline)
    voice = _read_bound(assets, manifest, "_original_voice")
    placements = [window for window in plan["windows"] if window["kind"] == "narration"]
    _check(len(placements) == 1 and placements[0]["placement_id"] == manifest["placement_id"],
           "FINAL_GAIN_PARENT", "The prior narration placement changed.")

    def stop():
        _live(runner)
        return False

    placement = placements[0]
    take = _prepare_native(directory, plan, placement, voice, _read_verified(assets, voice, limit=24 * 1024 ** 2), stop)
    prepared = {placement["placement_id"]: take.prepared}
    original = assemble_offline_fixture_pcm(timeline, prepared)
    _check(original.plan_sha256 == manifest["mix_plan_sha256"]
           and original.pcm_sha256 == manifest["original_pcm_sha256"]
           and original.samples_per_channel == manifest["duration_frames"] * 1600,
           "FINAL_GAIN_INPUT", "The exact previous audio assembly changed.")
    return timeline, prepared, original


def _prepare_pcm(directory, assets, revision, runner):
    timeline, prepared, original = _prepare_gain_source(directory, assets, revision, runner)
    manifest = revision.manifest
    adjusted = attenuate_offline_fixture_narration(timeline, prepared,
        expected_plan_sha256=manifest["mix_plan_sha256"],
        expected_original_pcm_sha256=manifest["original_pcm_sha256"],
        placement_id=manifest["placement_id"], gain_q15=manifest["gain_q15"])
    _check(original.samples_per_channel == adjusted.samples_per_channel == manifest["duration_frames"] * 1600,
           "FINAL_GAIN_CLOCK", "The exact previous program sample clock changed.")
    return original, adjusted


def _write_program_wav(directory, pcm, runner):
    raw = pcm.pcm_s16le
    size = pcm.samples_per_channel * 4
    _check(len(raw) == size and sha256(raw).hexdigest() == pcm.pcm_sha256,
           "FINAL_GAIN_INPUT", "The strict PCM does not match the expected program.")
    # No extra tags, resampling or duration filter; exact 48 kHz stereo PCM.
    header = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + size, b"WAVE",
        b"fmt ", 16, 1, 2, 48000, 192000, 4, 16, b"data", size)
    with (directory / _WAV).open("xb") as target:
        target.write(header)
        target.write(raw)
    seal = _sealed_bytes(directory / _WAV, size + 44, runner, seal_private_source=True)
    _check(seal.size_bytes == size + 44 and seal.sha256 == sha256(header + raw).hexdigest(),
           "FINAL_GAIN_INPUT", "The scratch gain WAV does not match the exact assembled PCM.")
    return seal


def _same_native_stream_profile(runner, cwd, name, frames, samples):
    probe = runner.run("ffprobe", ["-v", "error", "-threads", "1", *_MOV, "-show_entries",
        "stream=codec_type,codec_name,pix_fmt,width,height,sample_aspect_ratio,time_base,"
        "start_pts,duration_ts,sample_rate,channels", "-of", "json", name], cwd=cwd, timeout=20)
    try:
        video, audio = json.loads(probe)["streams"]
        matches = ((video["codec_type"], video["codec_name"], video["pix_fmt"], video["width"],
                    video["height"], video["sample_aspect_ratio"], video["time_base"], _tick(video["start_pts"]),
                    _tick(video["duration_ts"])) == ("video", "h264", "yuv420p", 720, 1280, "1:1", "1/15360", 0, frames * 512)
                   and (audio["codec_type"], audio["codec_name"], audio["time_base"], _tick(audio["sample_rate"]),
                        audio["channels"], _tick(audio["start_pts"]), _tick(audio["duration_ts"])) ==
                   ("audio", "aac", "1/48000", 48000, 2, 0, samples))
    except (KeyError, TypeError, ValueError):
        matches = False
    _check(matches, "FINAL_GAIN_CLOCK", "The native video or audio does not match the exact previous program clock.")


def _native_video_frames(runner, cwd, name, frames):
    # Decode all frames into a bounded SHA-256 inventory, not a raw frame dump.
    # Preserve decoded input timing; do not use CFR to fill or drop frames.
    wire = runner.run("ffmpeg", ["-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
        "-copyts", "-threads", "1", *_MOV, "-i", name, "-map", "0:v:0", "-an", "-c:v", "rawvideo",
        "-threads:v", "1", "-fps_mode:v", "passthrough", "-enc_time_base:v", "1:15360",
        "-f", "framehash", "-hash", "sha256", "-"],
        cwd=cwd, timeout=60, output_limit=256_000)
    try:
        lines = wire.decode("ascii").splitlines()
        headers = ("#format: frame checksums", "#hash: SHA256", "#tb 0: 1/15360", "#media_type 0: video",
                   "#codec_id 0: rawvideo", "#dimensions 0: 720x1280")
        if any(lines.count(header) != 1 for header in headers):
            raise ValueError
        time_base = Fraction(1, 15360)
        rows = []
        for line in lines:
            if not line or line.startswith("#"):
                continue
            stream, dts, pts, duration, extent, digest = (item.strip() for item in line.split(","))
            index = len(rows)
            if not (stream == "0" and int(dts) * time_base == int(pts) * time_base == Fraction(index, 30)
                    and int(duration) * time_base == Fraction(1, 30) and int(extent) == _VIDEO_BYTES
                    and _HEX.fullmatch(digest)):
                raise ValueError
            rows.append(digest)
        if len(rows) != frames:
            raise ValueError
    except (ValueError, ZeroDivisionError):
        raise MediaError("FINAL_GAIN_VIDEO", "The decoded output frame sequence is incomplete or changed.") from None
    return sha256("".join(rows).encode("ascii")).hexdigest()


@contextmanager
def open_verified_private_gain_media(*, asset_store, run_id, cancelled=None):
    """Loan verified candidate bytes in private scratch (mode plus digest).

    No kernel seal, caller-supplied payload, alternate source, path or profile.
    The owner of any future durable worker must authenticate a live claim,
    independently Verify exact bytes in that claim and bind its own complete.
    The scratch lease is successful only when the context exits cleanly.
    """
    if (type(asset_store) is not AssetStore or type(asset_store.store) is not V3Store
            or asset_store.store._private_compiler != GAIN_COMPILER or not _is(run_id, _ID)
            or (cancelled is not None and not callable(cancelled))):
        raise Conflict("An exact parked private gain request is required.")
    bound_assets = existing_private_gain_assets(asset_store.store)
    if (asset_store.root, asset_store.directory) != (bound_assets.root, bound_assets.directory):
        raise Conflict("An exact parked private gain request is required.")
    asset_store = bound_assets
    revision = asset_store.store.load_revision(run_id)
    if type(revision) is not PrivateGainRevision:
        raise Conflict("An exact parked private gain request is required.")
    manifest = revision.manifest
    frames = manifest["duration_frames"]
    samples, pcm_limit = frames * 1600, (frames * 1600 + 1024) * 4
    runner = ToolRunner(limits=DEFAULT_LIMITS, cancelled=cancelled)

    def live():
        _live(runner)

    # File scope is private and already established by the authentic parent.
    # Reject a different claim/run before creating the scratch tree.
    _recompile_binding(asset_store, revision, live)
    _confirm_binding_rows(asset_store.store, run_id, revision)
    directory = existing_private_gain_directory(asset_store.root, "work")
    parent = _read_bound(asset_store, manifest, "_parent_render")
    captions = _read_bound(asset_store, manifest, "_captions")
    caption_wire = _read_verified(asset_store, captions, limit=_CAPTION_LIMIT)
    parent_source = asset_store.path(parent, verify=True)
    disk_needed = parent.size_bytes + _MP4_LIMIT + 2 * pcm_limit + 36 * 1024 ** 2 + 44
    _check(disk_needed <= DEFAULT_LIMITS.max_temporary_bytes,
           "FINAL_GAIN_STORAGE", "The private gain candidate does not fit its scratch envelope.")
    memory_needed = 6 * pcm_limit + 32 * DEFAULT_LIMITS.max_tool_output_bytes + 80 * 1024 ** 2
    _check(memory_needed <= DEFAULT_LIMITS.max_memory_bytes // 2,
           "FINAL_GAIN_STORAGE", "The private gain program does not fit its assembly envelope.")
    disk_preflight(directory, required_bytes=disk_needed)
    with TemporaryDirectory(dir=directory, prefix="gain-verified-") as name:
        cwd = Path(name)
        retained = _sealed_bytes(parent_source, _MP4_LIMIT, runner, copy_to=cwd / _PARENT)
        _check((retained.sha256, retained.size_bytes) == (parent.sha256, parent.size_bytes),
               "FINAL_GAIN_PARENT", "The exact previous presentation bytes changed.")
        source_seal = _sealed_bytes(cwd / _PARENT, _MP4_LIMIT, runner)
        _check((source_seal.sha256, source_seal.size_bytes) == (parent.sha256, parent.size_bytes),
               "FINAL_GAIN_PARENT", "The private snapshot changed during the exact previous copy.")
        original, adjusted = _prepare_pcm(cwd, asset_store, revision, runner)
        wave = _write_program_wav(cwd, adjusted, runner)
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", *_MOV, "-i", _PARENT,
            "-protocol_whitelist", "file", "-f", "wav", "-i", _WAV,
            "-map", "0:v:0", "-map", "1:a:0", "-map_metadata", "-1", "-map_chapters", "-1",
            "-c:v", "copy", "-video_track_timescale", "15360", "-c:a", "aac", "-b:a", "256k",
            "-ar", "48000", "-ac", "2", "-threads:a", "1", "-use_editlist", "1", "-f", "mp4", _CANDIDATE],
            cwd=cwd, timeout=60, file_limit=_MP4_LIMIT)
        path = cwd / _CANDIDATE
        seal = _sealed_bytes(path, _MP4_LIMIT, runner, seal_private_source=True)
        for basename in (_PARENT, _CANDIDATE):
            _same_native_stream_profile(runner, cwd, basename, frames, samples)
        frame_sha = _native_video_frames(runner, cwd, _PARENT, frames)
        _check(frame_sha == _native_video_frames(runner, cwd, _CANDIDATE, frames),
               "FINAL_GAIN_VIDEO", "The gain candidate changed the exact previous decoded visual sequence.")
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-xerror", "-err_detect", "explode",
            "-threads", "1", *_MOV, "-i", _CANDIDATE, "-map", "0:a:0", "-vn",
            "-c:a", "pcm_s16le", "-f", "s16le", _PCM], cwd=cwd, timeout=45, file_limit=pcm_limit)
        pcm_seal = _sealed_bytes(cwd / _PCM, pcm_limit, runner, seal_private_source=True)
        pcm = _read_pcm(cwd / _PCM, pcm_seal.size_bytes, runner)
        probe = runner.run("ffprobe", _audio_probe_args(_CANDIDATE, 1), cwd=cwd, timeout=45)
        clock = observe_private_decoded_audio_clock(probe, pcm, sealed_pcm=pcm_seal,
            probe_limit_bytes=DEFAULT_LIMITS.max_tool_output_bytes, pcm_limit_bytes=pcm_limit)
        facts = observe_private_narration_gain(original, adjusted, pcm,
            expected_original_pcm_sha256=manifest["original_pcm_sha256"], audio_clock=clock, live=live)
        _check(facts.outcome == "gain_verified",
               "FINAL_GAIN_UNVERIFIED", "The exact offline attenuation could not be independently verified.")
        _recompile_binding(asset_store, revision, live)
        _check(_sealed_bytes(path, _MP4_LIMIT, runner) == seal
               and _sealed_bytes(cwd / _PARENT, _MP4_LIMIT, runner) == source_seal
               and _sealed_bytes(cwd / _PCM, pcm_limit, runner) == pcm_seal
               and _sealed_bytes(cwd / _WAV, pcm_limit + 44, runner) == wave,
               "FINAL_GAIN_BINDING", "The exact native observation bytes changed.")
        _check(_read_verified(asset_store, captions, limit=_CAPTION_LIMIT) == caption_wire,
               "FINAL_GAIN_CAPTIONS", "The exact retained sidecar changed.")
        _confirm_binding_rows(asset_store.store, run_id, revision)
        yield PrivateGainMedia(revision.digest, manifest["parent"]["receipt_sha256"], frame_sha, frames, samples,
                               captions.revision_id, captions.sha256, seal, facts, path)
        _recompile_binding(asset_store, revision, live)
        _check(_sealed_bytes(path, _MP4_LIMIT, runner) == seal,
               "FINAL_GAIN_BINDING", "The exact scratch candidate changed while borrowed.")
        _confirm_binding_rows(asset_store.store, run_id, revision)
