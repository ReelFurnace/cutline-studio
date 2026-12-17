"""Combine two exact completed offline receipts, without new export authority."""
from contextlib import contextmanager
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from ..db import Conflict
from .assets import AssetStore
from .caption_alignment import pinned_webvtt
from .execution import TrustedScope, digest_json
from .hard_cut_final_audio_clock import observe_private_decoded_audio_clock
from .hard_cut_native_audio_observer import _audio_probe_args, _read_pcm
from .hard_cut_native_normalize import _check, _live, _sealed_bytes
from .hard_cut_native_vtt import _VTT_LIMIT
from .hard_cut_normalized_evidence import SealedIntermediate
from .measured_edit import _read_verified
from .media_probe import DEFAULT_LIMITS, ToolRunner, disk_preflight
from .private_claimed_export import reopen_completed_private_export_snapshot
from .private_dissolve_revision import DISSOLVE_COMPILER, PrivateDissolveRevision
from .private_gain_media import _MOV, _MP4_LIMIT, _native_video_frames, _same_native_stream_profile
from .private_gain_vault import existing_private_gain_directory
from .private_narrated_revision import NARRATED_EXPORT_COMPILER, PrivateNarratedRevision
from .store import V3Store
from .timeline import validate_timeline


PROFILE = "offline-private-narrated-dissolve-remux-450-1"
_SCOPE = TrustedScope("owner", "default")
_FRAMES, _START, _END = 450, 220, 230
_SAMPLES_PER_FRAME, _PCM_BYTES_PER_SAMPLE = 1600, 4
_SAMPLES = _FRAMES * _SAMPLES_PER_FRAME
_FRAME_PCM_BYTES = _SAMPLES_PER_FRAME * _PCM_BYTES_PER_SAMPLE
_PCM_CAP = (_SAMPLES + 1024) * _PCM_BYTES_PER_SAMPLE
_VIDEO, _AUDIO = "verified_dissolve.mp4", "verified_narration.mp4"
_OUTPUT, _VTT = "narrated_dissolve.mp4", "narrated_dissolve.vtt"
_PCM = "verified.pcm"
_FLAGS = ("-nostdin", "-v", "error", "-n", "-xerror")
_INPUT = ("-threads", "1", "-err_detect", "explode", *_MOV)
_ARGV = (*_FLAGS, "-copyts", *_INPUT, "-i", _VIDEO, *_INPUT, "-i", _AUDIO,
         "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-avoid_negative_ts", "disabled",
         "-use_editlist", "1", "-movie_timescale", "48000", "-video_track_timescale", "15360",
         "-map_metadata", "-1", "-map_chapters", "-1", "-f", "mp4", _OUTPUT)


@dataclass(frozen=True)
class PrivateNarratedDissolveMedia:
    """Ephemeral files/technical facts only; never a completed worker receipt."""

    profile: str
    candidate: Path
    sidecar: Path
    candidate_seal: SealedIntermediate
    sidecar_seal: SealedIntermediate
    visual_receipt_sha256: str
    narration_receipt_sha256: str
    video_frames: int
    video_end_ticks: int
    audio_program_samples: int
    decoded_samples: int
    decoded_pcm_sha256: str
    video_frame_sequence_sha256: str
    crossing_cue_ms: tuple[int, int]


def _receipt(store, assets, run_id, attempt_id, expected_class, expected_scope):
    with store.tx(False, share_reads=True, timeout=.25) as cx:
        return _receipt_in_snapshot(store, assets, cx, run_id, attempt_id, expected_class, expected_scope)


def _receipt_in_snapshot(store, assets, cx, run_id, attempt_id, expected_class, expected_scope):
    revision = store._read_revision(cx, run_id)
    receipt = reopen_completed_private_export_snapshot(store, cx, run_id, attempt_id, assets=assets)
    if (type(revision) is not expected_class or not receipt
            or receipt["technical_scope"] != expected_scope or not receipt["native_same_attempt_verified"]
            or receipt["technical_verdict"] != "pass" or receipt["publication_authorized"] is not False):
        raise Conflict("An exact completed private native proof is required.")
    return revision, receipt


def _asset(assets, receipt, key, kind, limit):
    pin = receipt["assets"][key]
    asset = assets.get(pin["asset_revision_id"])
    if (asset.kind != kind or asset.provenance != "synthetic_offline"
            or (asset.sha256, asset.size_bytes) != (pin["sha256"], pin["size_bytes"])
            or type(asset.size_bytes) is not int or not 0 < asset.size_bytes <= limit):
        raise Conflict("The exact retained private media changed.")
    return asset


def _source_projection(timeline, receipt):
    measured = {row["revision_id"]: row for row in receipt["measurements"]["source_assets"]}
    order = [row["asset_revision_id"] for row in timeline["video"]]
    voice = receipt["narration_handoff"]["narration"]
    if (len(set(order)) != 2 or len(order) != 2 or not set(order) <= set(measured)
            or set(measured) - set(order) != {voice["asset_revision_id"]}):
        raise Conflict("The paired dissolve requires the same two ordered retained source assets and one narration.")
    return [measured[ident] for ident in order]


def _copied(asset, assets, dst, runner):
    source = _sealed_bytes(assets.path(asset, verify=True), _MP4_LIMIT, runner, copy_to=dst)
    seal = _sealed_bytes(dst, _MP4_LIMIT, runner)
    _check((source.sha256, source.size_bytes) == (seal.sha256, seal.size_bytes) == (asset.sha256, asset.size_bytes),
           "NARRATED_DISSOLVE_CUSTODY", "Retained source media changed before the private remux.")
    return seal


def _actual_audio(runner, cwd, name):
    runner.run("ffmpeg", [*_FLAGS, *_INPUT, "-i", name, "-map", "0:a:0",
               "-vn", "-sn", "-dn", "-c:a", "pcm_s16le", "-f", "s16le", _PCM],
               cwd=cwd, timeout=45, file_limit=_PCM_CAP)
    raw = _sealed_bytes(cwd / _PCM, _PCM_CAP, runner)
    pcm = _read_pcm(cwd / _PCM, raw.size_bytes, runner)
    probe = runner.run("ffprobe", _audio_probe_args(name, 1), cwd=cwd, timeout=45)
    clock = observe_private_decoded_audio_clock(probe, pcm, sealed_pcm=raw,
        probe_limit_bytes=DEFAULT_LIMITS.max_tool_output_bytes, pcm_limit_bytes=_PCM_CAP)
    (cwd / _PCM).unlink()
    return clock, pcm


def _crossing_cue(timeline, wire, receipt):
    caption_clock = receipt["measurements"]["caption_clock"]
    cues = timeline["captions"]
    if (not cues or caption_clock != {"coverage": "complete", "cue_count": len(cues),
                                       "last_cue_end_ms": cues[-1]["end_ms"]}
            or cues[-1]["end_ms"] > _FRAMES * 1000 // 30
            or wire != pinned_webvtt(timeline).encode("utf-8")):
        raise Conflict("Complete canonical private cues on the unchanged program clock are required.")
    crossing = [(cue["start_ms"], cue["end_ms"]) for cue in cues
                if Fraction(cue["start_ms"], 1000) < Fraction(_START, 30)
                and Fraction(cue["end_ms"], 1000) > Fraction(_END, 30)]
    if len(crossing) != 1:
        raise Conflict("A retained narration cue must cross the entire dissolve window.")
    return crossing[0]


def _pair_media(bound, video_assets, audio_assets):
    (visual_revision, visual_receipt), (_, audio_receipt) = bound
    video = _asset(video_assets, visual_receipt, "_render", "video", _MP4_LIMIT)
    audio = _asset(audio_assets, audio_receipt, "_render", "video", _MP4_LIMIT)
    vtt = _asset(audio_assets, audio_receipt, "_captions", "captions", _VTT_LIMIT)
    timeline_asset = _asset(audio_assets, audio_receipt, "_timeline", "json", 262_144)
    timeline = validate_timeline(json.loads(_read_verified(audio_assets, timeline_asset, limit=262_144)))
    wire = _read_verified(audio_assets, vtt, limit=_VTT_LIMIT)
    crossing = _crossing_cue(timeline, wire, audio_receipt)
    if (timeline["duration_frames"] != _FRAMES or timeline["audio_policy"] != "external_narration"
            or visual_revision.manifest["source_placements"] != [[0, _END], [_START, _FRAMES]]
            or visual_revision.manifest["sources"] != _source_projection(timeline, audio_receipt)
            or audio_receipt["measurements"]["waveform"] != "pinned_waveform_verified"):
        raise Conflict("The private narration does not match the dissolve's exact ordered sources and clock.")

    return video, audio, vtt, wire, crossing


def _inspect_combined(runner, cwd, audio_receipt):
    _same_native_stream_profile(runner, cwd, _OUTPUT, _FRAMES, _SAMPLES)
    visual_digest = _native_video_frames(runner, cwd, _VIDEO, _FRAMES)
    _check(visual_digest == _native_video_frames(runner, cwd, _OUTPUT, _FRAMES),
           "NARRATED_DISSOLVE_VIDEO", "The actual decoded transition frames or timestamps changed.")
    parent_clock, parent_pcm = _actual_audio(runner, cwd, _AUDIO)
    clock, pcm = _actual_audio(runner, cwd, _OUTPUT)
    expected_audio = audio_receipt["measurements"]
    _check(parent_clock == clock and parent_pcm == pcm and clock.audio_first_sample == 0
           and clock.audio_clock == "continuous" and clock.decoded_peak > 0
           and clock.audio_samples == expected_audio["decoded_samples"]
           and _SAMPLES <= clock.audio_samples <= _SAMPLES + 1024
           and clock.decoded_pcm_sha256 == expected_audio["decoded_pcm_sha256"]
           and all(any(pcm[frame * _FRAME_PCM_BYTES:(frame + 1) * _FRAME_PCM_BYTES])
                   for frame in (_START, (_START + _END) // 2, _END - 1)),
           "NARRATED_DISSOLVE_AUDIO", "The remux did not preserve the exact narrated sample clock and bytes across the blend.")
    return clock, visual_digest


@contextmanager
def open_verified_private_narrated_dissolve(*, visual_store, visual_run, visual_verify,
                                           narrated_store, narrated_run, narrated_verify,
                                           cancelled=None):
    """Loan verified private scratch paths. No new run/artifact/receipt is persisted."""
    if (type(visual_store) is not V3Store or type(narrated_store) is not V3Store
            or visual_store._private_compiler != DISSOLVE_COMPILER
            or narrated_store._private_compiler != NARRATED_EXPORT_COMPILER
            or visual_store.scope != _SCOPE or narrated_store.scope != _SCOPE
            or visual_store.legacy is not narrated_store.legacy or visual_run == narrated_run
            or (cancelled is not None and not callable(cancelled))):
        raise Conflict("The private dissolve and narration must be from the same dedicated workspace.")
    root = existing_private_gain_directory(visual_store.root, "work")
    existing_private_gain_directory(visual_store.root, "assets")
    video_assets, audio_assets = AssetStore(visual_store), AssetStore(narrated_store)
    runner = ToolRunner(cancelled=cancelled)

    def proofs():
        return (_receipt(visual_store, video_assets, visual_run, visual_verify, PrivateDissolveRevision,
                         "fixed_synthetic_silent_native_dissolve"),
                _receipt(narrated_store, audio_assets, narrated_run, narrated_verify, PrivateNarratedRevision,
                         "fixed_synthetic_narrated_native_profile"))

    _live(runner)
    bound = proofs()
    video, audio, vtt, wire, crossing = _pair_media(bound, video_assets, audio_assets)
    (_, visual_receipt), (_, audio_receipt) = bound

    with TemporaryDirectory(prefix="private-narrated-dissolve-", dir=root) as name:
        cwd = Path(name)
        disk_preflight(cwd, required_bytes=video.size_bytes + audio.size_bytes + _MP4_LIMIT + _PCM_CAP + _VTT_LIMIT,
                       limits=DEFAULT_LIMITS)
        first = _copied(video, video_assets, cwd / _VIDEO, runner)
        second = _copied(audio, audio_assets, cwd / _AUDIO, runner)
        _same_native_stream_profile(runner, cwd, _VIDEO, _FRAMES, _SAMPLES)
        _same_native_stream_profile(runner, cwd, _AUDIO, _FRAMES, _SAMPLES)
        runner.run("ffmpeg", _ARGV, cwd=cwd, timeout=45, file_limit=_MP4_LIMIT)
        candidate = _sealed_bytes(cwd / _OUTPUT, _MP4_LIMIT, runner, seal_private_source=True)
        clock, visual_digest = _inspect_combined(runner, cwd, audio_receipt)
        sidecar = cwd / _VTT
        with sidecar.open("xb") as output:
            output.write(wire)
            output.flush()
            os.fchmod(output.fileno(), 0o400)
        caption_seal = _sealed_bytes(sidecar, _VTT_LIMIT, runner)

        def recheck():
            _live(runner)
            _check(proofs() == bound and
                   _sealed_bytes(cwd / _VIDEO, _MP4_LIMIT, runner) == first and
                   _sealed_bytes(cwd / _AUDIO, _MP4_LIMIT, runner) == second and
                   _sealed_bytes(cwd / _OUTPUT, _MP4_LIMIT, runner) == candidate and
                   _sealed_bytes(sidecar, _VTT_LIMIT, runner) == caption_seal and
                   (caption_seal.sha256, caption_seal.size_bytes) == (sha256(wire).hexdigest(), len(wire)),
                   "NARRATED_DISSOLVE_CUSTODY", "Private source or same-attempt output evidence changed.")

        recheck()
        yield PrivateNarratedDissolveMedia(PROFILE, cwd / _OUTPUT, sidecar, candidate, caption_seal,
            digest_json(visual_receipt), digest_json(audio_receipt), _FRAMES, _FRAMES * 512, _SAMPLES,
            clock.audio_samples, clock.decoded_pcm_sha256, visual_digest, crossing)
        recheck()
