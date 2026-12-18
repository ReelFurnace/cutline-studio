"""Opt-in offline #86 mux rehearsal; no public publication or render admission."""
from dataclasses import dataclass, fields
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import time
from typing import TYPE_CHECKING

from ..db import Conflict
from .execution import digest_json
from .hard_cut_native_normalize import (
    _check, _live, _open_normalized_attempt, _resolve_rehearsal, _sealed_bytes, _tick,
)
from .hard_cut_normalized_evidence import CheckedNormalizedSlot, SealedIntermediate
from .measured_edit import _read_verified, legacy_cut_projection
from .media_probe import DEFAULT_LIMITS, MediaError, disk_preflight
from .mix_evidence import _completed_mix_snapshot
from .offline_mix_plan import compile_offline_mix_plan
from .offline_native_speech import _LIMITS as _SPEECH_PREP_LIMITS
from .offline_native_speech import _SOURCE_BYTES, _prepare_native
from .offline_pcm_assembly import assemble_offline_fixture_pcm

if TYPE_CHECKING:
    from .hard_cut_final_audio_clock import PrivateDecodedAudioClock
    from .hard_cut_final_markers import PrivateBoundaryCropFacts
    from .hard_cut_final_waveform import PrivateWaveformFacts
    from .hard_cut_native_vtt import _PrivateVttFacts


_PER_FRAME = 512
_RATE, _FRAME_BYTES, _MAX_TAIL = 48_000, 4, 1_024
_DOCUMENT_CAP = 262_144
_RUN_ID = re.compile(r"[A-Za-z0-9_.-]{1,128}\Z")


@dataclass(frozen=True)
class RehearsedHardCut:
    """Read-only diagnostics. A candidate hash is not export authorization."""

    edit_sha256: str
    recipe_sha256: str
    mix_plan_sha256: str
    speech_source_sha256: str | None
    slots: tuple[CheckedNormalizedSlot, ...]
    mixed_pcm_sha256: str
    mixed_wav: SealedIntermediate
    candidate: SealedIntermediate
    video_frames: int
    exclusive_video_end_ticks: int
    audio_program_samples_per_channel: int
    decoded_audio_samples_per_channel: int


@dataclass(frozen=True)
class _RehearsedNativeAudioClock:
    rehearsal: RehearsedHardCut
    audio: "PrivateDecodedAudioClock"


@dataclass(frozen=True)
class _RehearsedNativeVisualMarkers:
    rehearsal: RehearsedHardCut
    markers: "PrivateBoundaryCropFacts"


@dataclass(frozen=True)
class _RehearsedNativeAVWitness:
    """Private observations made in one owned attempt, not a durable receipt."""

    rehearsal: RehearsedHardCut
    audio: "PrivateDecodedAudioClock"
    markers: "PrivateBoundaryCropFacts"


@dataclass(frozen=True)
class _RehearsedNativeAVVttWitness:
    """Private joint media and sidecar facts, not an export or receipt."""

    av: _RehearsedNativeAVWitness
    captions: "_PrivateVttFacts"


@dataclass(frozen=True)
class _RehearsedNativePairedWitness:
    """One owned candidate and all technical media facts; no durable receipt."""

    av: _RehearsedNativeAVWitness
    captions: "_PrivateVttFacts"
    waveform: "PrivateWaveformFacts"
    visual_intervals: "PrivateVisualIntervals | None" = None


def _require_speech_envelope(limits):
    # The reusable #83 adapter starts its own fixed ToolRunner. The absolute
    # deadline/cancellation guard still applies, but does not reduce address
    # space, child CPU/file caps, diagnostic bytes, threads, or disk reserve.
    # Decline every narrower inherited knob, rather than silently widening it.
    # min_free_bytes is a lower bound; a larger required reserve is tighter.
    def covers(name):
        inherited, adapter = getattr(limits, name), getattr(_SPEECH_PREP_LIMITS, name)
        return inherited <= adapter if name == "min_free_bytes" else inherited >= adapter

    _check(all(covers(field.name) for field in fields(_SPEECH_PREP_LIMITS)),
           "NATIVE_MUX_SPEECH_LIMITS",
           "The reviewed native speech preparation cannot fit the inherited media limits.")


def _origin(asset_store, run_id):
    snapshot = _completed_mix_snapshot(asset_store.store, run_id)
    revision, complete, artifacts, producers = snapshot
    timeline_asset = artifacts["_timeline"]
    timeline = json.loads(_read_verified(asset_store, timeline_asset, limit=_DOCUMENT_CAP))
    plan = compile_offline_mix_plan(timeline)
    _check(plan["timeline_sha256"] == timeline_asset.metadata["timeline_digest"] == digest_json(timeline),
           "NATIVE_MUX_ORIGIN", "The retained speech timeline differs from the completed run.")
    return (revision.digest, complete, artifacts, producers), plan


def _assemble(timeline, plan, speech, origin, run_id, asset_store, attempt, guard):
    if speech is None:
        return assemble_offline_fixture_pcm(timeline, {})
    snapshot, source_plan = origin
    recipe = attempt.recipe
    source = next(slot for slot in recipe.inputs if slot.revision_id == speech["source"]["revision_id"])
    disk_preflight(attempt.cwd, required_bytes=source.size_bytes + recipe.resampled_take_limit_bytes,
                   limits=recipe.media_limits)
    pin = speech["source"]
    _check(snapshot[1].get(pin["asset_id"]) == source.revision_id
           and 0 < source.size_bytes <= _SOURCE_BYTES,
           "NATIVE_MUX_ORIGIN", "The retained source is not the exact completed take.")
    asset = asset_store.get(source.revision_id)
    original = _read_verified(asset_store, asset, limit=_SOURCE_BYTES)
    guard()
    # The same native adapter used by the #83 scoped wrapper, but nested under
    # the one private mux attempt. Origin authority was checked before entry;
    # recheck completed state and exact bytes on the way out.
    take = _prepare_native(attempt.cwd, source_plan, speech, asset, original, guard)
    guard()
    asset_store.path(asset, verify=True)
    _check((take.plan_sha256, take.timeline_sha256) == (
               source_plan["plan_sha256"], source_plan["timeline_sha256"])
           and _origin(asset_store, run_id) == origin,
           "NATIVE_MUX_ORIGIN", "The prepared narration is not the exact completed take.")
    guard()
    return assemble_offline_fixture_pcm(timeline, {speech["placement_id"]: take.prepared})


def _assemble_claimed_narration(timeline, plan, speech, active, attempt, guard):
    guard()
    source_plan, raw, _ = active.read()
    asset = active.expected.pin.narration.asset
    source = next((slot for slot in attempt.recipe.inputs if slot.revision_id == asset.revision_id), None)
    _check(source is not None and source_plan == plan and speech["source"]["revision_id"] == asset.revision_id
           and source.sha256 == asset.sha256 and source.size_bytes == asset.size_bytes == len(raw)
           and 0 < len(raw) <= _SOURCE_BYTES, "NATIVE_MUX_CLAIMED_SOURCE",
           "The active raw narration does not match its exact retained mix window.")
    disk_preflight(attempt.cwd, required_bytes=source.size_bytes + attempt.recipe.resampled_take_limit_bytes,
                   limits=attempt.recipe.media_limits)
    take = _prepare_native(attempt.cwd, source_plan, speech, asset, raw, guard)
    del raw
    guard()
    active.read()
    _check((take.plan_sha256, take.timeline_sha256) == (plan["plan_sha256"], plan["timeline_sha256"]),
           "NATIVE_MUX_CLAIMED_SOURCE", "The prepared narration does not match the active timeline.")
    guard()
    return assemble_offline_fixture_pcm(timeline, {speech["placement_id"]: take.prepared})


def _prepare_claimed_vtt(edit, timeline, plan, active, limits):
    from .hard_cut_native_vtt import _PrivateVttPlan, _VTT_LIMIT

    source_plan, _, wire = active.read()
    checked = active.expected
    pin = checked.pin
    proof = (pin.timeline.asset.revision_id, pin.timeline.asset.sha256,
             checked.caption_report_sha256, pin.execution_sha256)
    document = edit.to_dict()
    caption = document["captions"]
    cues = timeline["captions"]
    _check(document["request"]["caption_run_id"] == pin.run_id and source_plan == plan
           and caption["status"] == "complete" and bool(cues)
           and (len(cues), cues[-1]["end_ms"]) == (checked.cue_count, checked.last_cue_end_ms)
           and caption["proof"] == dict(zip(("timeline_revision_id", "timeline_sha256", "report_sha256",
                                            "execution_sha256"), proof, strict=True))
           and 0 < len(wire) <= min(_VTT_LIMIT, limits.max_input_bytes, limits.max_output_bytes),
           "FINAL_VTT_PROOF", "The active completed Captions producer does not match this measured edit.")
    return _PrivateVttPlan(wire, "complete", checked.cue_count, checked.last_cue_end_ms,
                           digest_json(timeline), proof)


def _write_mix(attempt, pcm, plan):
    recipe, runner = attempt.recipe, attempt.runner
    raw, required = pcm.pcm_s16le, recipe.planned_audio_samples * _FRAME_BYTES
    _check((pcm.plan_sha256, pcm.samples_per_channel, len(raw)) ==
           (plan["plan_sha256"], recipe.planned_audio_samples, required)
           and required + 44 <= recipe.mix_output_limit_bytes,
           "NATIVE_MUX_MIX", "The assembled PCM does not cover the exact output sample envelope.")
    # Emit deterministic basic PCM WAV and independently seal the wrapper.
    header = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", required + 36, b"WAVE",
                         b"fmt ", 16, 1, 2, _RATE, _RATE * _FRAME_BYTES, _FRAME_BYTES,
                         16, b"data", required)
    disk_preflight(attempt.cwd, required_bytes=required + len(header), limits=recipe.media_limits)
    wav = attempt.cwd / recipe.mix_output_name
    raw_hash, wav_hash = hashlib.sha256(), hashlib.sha256(header)
    with wav.open("xb") as output:
        output.write(header)
        data = memoryview(raw)
        for offset in range(0, required, 65_536):
            _live(runner)
            chunk = data[offset:offset + 65_536]
            output.write(chunk)
            raw_hash.update(chunk)
            wav_hash.update(chunk)
        output.flush()
        os.fchmod(output.fileno(), 0o400)
    seal = _sealed_bytes(wav, recipe.mix_output_limit_bytes, runner)
    _check(raw_hash.hexdigest() == pcm.pcm_sha256 and seal.sha256 == wav_hash.hexdigest()
           and seal.size_bytes == required + len(header),
           "NATIVE_MUX_MIX", "The private WAV does not match the exact assembled samples.")
    return seal


def _inspect_candidate(attempt, candidate, silent):
    recipe, runner, cwd = attempt.recipe, attempt.runner, attempt.cwd
    command, program = recipe.mux, recipe.planned_audio_samples
    seal = _sealed_bytes(candidate, command.file_limit_bytes, runner, seal_private_source=True)
    args = ("-v", "error", "-threads", str(runner.limits.threads), "-protocol_whitelist", "file",
            "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0")
    name = candidate.name
    try:
        stream_json = runner.run("ffprobe", [*args, "-show_entries",
            "stream=codec_type,codec_name,pix_fmt,width,height,sample_aspect_ratio,time_base,"
            "start_pts,duration_ts,sample_rate,channels", "-of", "json", name], cwd=cwd, timeout=30)
        streams = json.loads(stream_json)["streams"]
        _check(len(streams) == 2 and [s["codec_type"] for s in streams] == ["video", "audio"],
               "NATIVE_MUX_STREAMS", "The candidate must contain exactly one video and one audio stream.")
        video, audio = streams
        _check((video["codec_name"], video["pix_fmt"], video["width"], video["height"],
                video["sample_aspect_ratio"], video["time_base"], _tick(video["start_pts"]),
                _tick(video["duration_ts"])) ==
               ("h264", "yuv420p", 720, 1280, "1:1", "1/15360", 0, command.expected_video_frames * _PER_FRAME),
               "NATIVE_MUX_VIDEO_CLOCK", "The video stream disagrees with the bounded zero-origin profile.")
        _check((audio["codec_name"], _tick(audio["sample_rate"]), audio["channels"], audio["time_base"],
                _tick(audio["start_pts"]), _tick(audio["duration_ts"])) == ("aac", _RATE, 2, "1/48000", 0, program),
               "NATIVE_MUX_AUDIO_CLOCK", "The audio stream disagrees with the exact program sample clock.")
        runner.run("ffmpeg", ["-nostdin", "-xerror", "-err_detect", "explode", *args, "-i", name,
                             "-map", "0:v:0", "-an", "-f", "null", "-"], cwd=cwd, timeout=45)
        frames_raw = runner.run("ffprobe", [*args, "-select_streams", "v:0", "-show_frames",
            "-show_entries", "frame=best_effort_timestamp,duration,pkt_duration", "-of", "json", name],
            cwd=cwd, timeout=45)
        frames = json.loads(frames_raw)["frames"]
        _check(len(frames) == command.expected_video_frames and all(
                _tick(frame["best_effort_timestamp"]) == index * _PER_FRAME
                for index, frame in enumerate(frames)),
               "NATIVE_MUX_VIDEO_CLOCK", "Decoded candidate frames do not cover the exact output clock.")
        durations = tuple(_tick(frames[-1][key]) for key in ("duration", "pkt_duration")
                          if frames[-1].get(key) is not None)
        _check(bool(durations) and all(duration == _PER_FRAME for duration in durations),
               "NATIVE_MUX_VIDEO_CLOCK", "The final decoded frame does not prove its planned endpoint.")
    except MediaError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError, IndexError, RecursionError):
        raise MediaError("NATIVE_MUX_METADATA", "The native candidate observations are incomplete.") from None

    cap = (program + _MAX_TAIL) * _FRAME_BYTES
    _check(cap <= recipe.verification_pcm_limit_bytes,
           "NATIVE_MUX_MIX", "The decoded audio cannot fit the verification envelope.")
    disk_preflight(cwd, required_bytes=cap, limits=recipe.media_limits)
    decoded = cwd / "verified.pcm"
    runner.run("ffmpeg", ["-nostdin", "-n", "-xerror", "-err_detect", "explode", *args, "-i", name,
                         "-map", "0:a:0", "-vn", "-c:a", "pcm_s16le", "-f", "s16le", decoded.name],
               cwd=cwd, timeout=45, file_limit=cap)
    proof = _sealed_bytes(decoded, cap, runner)
    count, remainder = divmod(proof.size_bytes, _FRAME_BYTES)
    _check(remainder == 0 and program <= count <= program + _MAX_TAIL,
           "NATIVE_MUX_AUDIO_CLOCK", "Complete decoded PCM is short or has an excessive AAC tail.")
    if silent:
        # A fully silent synthetic input cannot hide a visual-source audio stream.
        _check(proof.sha256 == _silent_pcm_sha256(count, runner),
               "NATIVE_MUX_UNEXPECTED_AUDIO", "A fully silent candidate contains decoded sound.")
    _check(seal == _sealed_bytes(candidate, command.file_limit_bytes, runner), "NATIVE_MUX_BYTES",
           "The sealed candidate changed during native checks.")
    return seal, len(frames), _tick(frames[-1]["best_effort_timestamp"]) + durations[0], count, proof


def _silent_pcm_sha256(count, runner):
    digest, left, zeros = hashlib.sha256(), count * _FRAME_BYTES, b"\0" * 65_536
    while left:
        _live(runner)
        n = min(left, len(zeros))
        digest.update(zeros[:n])
        left -= n
    return digest.hexdigest()


def rehearse_native_hard_cut(edit, *, asset_store, expected_recipe_sha256, speech_origin_run_id=None,
                             limits=DEFAULT_LIMITS, cancelled=None):
    """Consume a trusted, freshly reopened edit with one native-phase deadline.

    Support explicit silence or one completed synthetic narration window,
    unchanged in absolute placement and full source identity. Return no path,
    output bytes, approval, review record, worker handoff or public side effect.
    """
    return _rehearse_native_hard_cut(edit, asset_store=asset_store,
        expected_recipe_sha256=expected_recipe_sha256, speech_origin_run_id=speech_origin_run_id,
        limits=limits, cancelled=cancelled, observe_audio=False)


def _rehearse_native_hard_cut_audio_clock(edit, *, asset_store, expected_recipe_sha256, speech_origin_run_id=None,
                                         limits=DEFAULT_LIMITS, cancelled=None):
    """Rehearse the same synthetic render; privately retain measured AAC clock facts only."""
    return _rehearse_native_hard_cut(edit, asset_store=asset_store,
        expected_recipe_sha256=expected_recipe_sha256, speech_origin_run_id=speech_origin_run_id,
        limits=limits, cancelled=cancelled, observe_audio=True)


def _rehearse_native_hard_cut_visual_markers(edit, *, asset_store, expected_recipe_sha256, speech_origin_run_id=None,
                                            limits=DEFAULT_LIMITS, cancelled=None):
    """Collect fixed synthetic boundary marks while the private hard-cut bytes remain owned."""
    return _rehearse_native_hard_cut(edit, asset_store=asset_store,
        expected_recipe_sha256=expected_recipe_sha256, speech_origin_run_id=speech_origin_run_id,
        limits=limits, cancelled=cancelled, observe_audio=False, observe_visual=True)


def _owned_witness_identity(path):
    # Identity only during the private owning context. It is not an attempt
    # receipt, and does not promise protection against a same-user writer.
    try:
        info = path.lstat()
    except OSError:
        raise MediaError("FINAL_AV_CUSTODY", "The exact private witness file is no longer present.") from None
    _check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
           "FINAL_AV_CUSTODY", "The private witness file is not a singly linked regular file.")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _claimed_spool_preflight(recipe, directory, *, candidate_bytes=None):
    """Bound the extra verified spool and later ordinary ingestion copy."""
    cap = recipe.mux.file_limit_bytes
    limits = recipe.media_limits
    if candidate_bytes is None:
        # Native intermediate files coexist with the worker spool. After the
        # native directory is gone, normal AssetStore ingestion temporarily
        # holds the same bytes in both the worker spool and its assets temp.
        required = max(recipe.total_scratch_bytes + cap, 2 * cap)
        _check(required <= limits.max_temporary_bytes, "CLAIMED_SPOOL_STORAGE",
               "The retained worker candidate would exceed the cumulative scratch envelope.")
    else:
        _check(type(candidate_bytes) is int and 0 < candidate_bytes <= cap,
               "CLAIMED_SPOOL_STORAGE", "The sealed candidate size exceeds its spool envelope.")
        # Recheck measured free space while the native intermediates are still
        # on disk, conservatively allowing space for the later ingestion copy.
        required = 2 * candidate_bytes
    disk_preflight(directory, required_bytes=required, limits=limits)


def _observe_owned_av_witness(edit, attempt, report, pcm_seal, recheck_authority, caption_plan=None, *,
                               waveform_source=None, worker_destination=None, observe_intervals=False):
    from .hard_cut_native_audio_observer import _PCM_NAME, _collect_retained_aac_clock
    from .hard_cut_native_visual_observer import _collect_retained_visual_boundaries

    _check(waveform_source is None or caption_plan is not None, "FINAL_WAVEFORM_INPUT",
           "A paired waveform needs the same private sidecar plan.")
    recipe, runner = attempt.recipe, attempt.runner
    pinned = ((attempt.cwd / recipe.mux.output_name, report.candidate, recipe.mux.file_limit_bytes),
              (attempt.cwd / _PCM_NAME, pcm_seal, recipe.verification_pcm_limit_bytes))
    identity = tuple(_owned_witness_identity(path) for path, _, _ in pinned)

    def recheck():
        for (path, expected, limit), original in zip(pinned, identity, strict=True):
            _live(runner)
            _check(_owned_witness_identity(path) == original
                   and _sealed_bytes(path, limit, runner) == expected
                   and _owned_witness_identity(path) == original,
                   "FINAL_AV_CUSTODY", "The retained candidate or strict PCM changed around joint observation.")
        _live(runner)

    recheck()
    audio = _collect_retained_aac_clock(attempt, report.candidate, pcm_seal)
    recheck()
    markers = _collect_retained_visual_boundaries(edit, attempt, report.candidate)
    visual_intervals = None
    if observe_intervals:
        from .hard_cut_native_intervals import observe_private_visual_intervals

        def recheck_visual_inputs():
            recheck_authority()
            recheck()

        visual_intervals = observe_private_visual_intervals(attempt, report, recheck_visual_inputs)
    if caption_plan is not None:
        from .hard_cut_native_vtt import _write_private_vtt

        # The marker collector removed its framehash. One bounded sidecar
        # now uses the same reserved control space, not a second spool.
        vtt = _write_private_vtt(attempt, caption_plan, report, audio)
    if waveform_source is not None:
        from .hard_cut_native_waveform import _collect_retained_waveform

        reference, audio_policy = waveform_source
        waveform = _collect_retained_waveform(attempt, report, pcm_seal, audio, reference, policy=audio_policy)
    recheck_authority()
    recheck()
    _check((audio.decoded_pcm_sha256, audio.audio_samples, audio.audio_samples * _FRAME_BYTES) ==
           (pcm_seal.sha256, report.decoded_audio_samples_per_channel, pcm_seal.size_bytes)
           and (markers.candidate_sha256, markers.candidate_bytes) ==
           (report.candidate.sha256, report.candidate.size_bytes),
           "FINAL_AV_BINDING", "Audio and visual observations are not bound to the same private candidate.")
    av = _RehearsedNativeAVWitness(report, audio, markers)
    if caption_plan is None:
        return av
    from .hard_cut_native_vtt import _inspect_private_vtt

    captions = _inspect_private_vtt(attempt, caption_plan, vtt)
    if waveform_source is not None:
        if worker_destination is not None:
            # The caller already fenced the exact worker claim and destination.
            # Check the same source descriptor while copying, never re-encode.
            _claimed_spool_preflight(recipe, worker_destination.parent,
                                     candidate_bytes=report.candidate.size_bytes)
            _check(_sealed_bytes(attempt.cwd / recipe.mux.output_name, recipe.mux.file_limit_bytes,
                                 runner, copy_to=worker_destination) == report.candidate,
                   "FINAL_AV_CUSTODY", "The worker spool did not receive the exact native candidate.")
            recheck_authority()
            _inspect_private_vtt(attempt, caption_plan, vtt)
            recheck()
        return _RehearsedNativePairedWitness(av, captions, waveform, visual_intervals)
    return _RehearsedNativeAVVttWitness(av, captions)


def _rehearse_native_hard_cut_av_witness(edit, *, asset_store, expected_recipe_sha256, speech_origin_run_id=None,
                                       limits=DEFAULT_LIMITS, cancelled=None):
    """Collect AAC and selected native frame facts from one owned synthetic attempt."""
    return _rehearse_native_hard_cut(edit, asset_store=asset_store,
        expected_recipe_sha256=expected_recipe_sha256, speech_origin_run_id=speech_origin_run_id,
        limits=limits, cancelled=cancelled, observe_audio=True, observe_visual=True)


def _rehearse_native_hard_cut_av_vtt_witness(edit, *, asset_store, expected_recipe_sha256, speech_origin_run_id=None,
                                           limits=DEFAULT_LIMITS, cancelled=None):
    """Rehearse a private canonical sidecar with the jointly observed synthetic candidate."""
    return _rehearse_native_hard_cut(edit, asset_store=asset_store,
        expected_recipe_sha256=expected_recipe_sha256, speech_origin_run_id=speech_origin_run_id, limits=limits,
        cancelled=cancelled, observe_audio=True, observe_visual=True, observe_vtt=True)


def _rehearse_native_hard_cut_paired_witness(edit, *, asset_store, expected_recipe_sha256, speech_origin_run_id=None,
                                            limits=DEFAULT_LIMITS, cancelled=None):
    """Rehearse exact audio waveform, visual cuts and VTT on one private render."""
    return _rehearse_native_hard_cut(edit, asset_store=asset_store,
        expected_recipe_sha256=expected_recipe_sha256, speech_origin_run_id=speech_origin_run_id, limits=limits,
        cancelled=cancelled, observe_audio=True, observe_visual=True, observe_vtt=True, observe_waveform=True)


def _rehearse_native_hard_cut_to_claimed_spool(edit, *, asset_store, expected_recipe_sha256, destination,
                                               cancelled, current_narration=None, observe_intervals=False):
    """Internal paired render for a verified local worker destination."""
    if current_narration is not None:
        from .private_narrated_handoff import CurrentNarratedRender

        _check(type(current_narration) is CurrentNarratedRender
               and current_narration.context.assets is asset_store,
               "NATIVE_MUX_CLAIMED_SOURCE", "An exact active private Render authority is required.")
    _check(isinstance(destination, Path) and destination.name == "output.mp4"
           and destination.parent.name.startswith("node-") and destination.parent.is_dir()
           and destination.parent.resolve() == destination.parent
           and destination.parent.parent == asset_store.private_directory("work"),
           "FINAL_AV_CUSTODY", "A current private worker spool is required.")
    try:
        devices = {path.stat().st_dev for path in (destination.parent, destination.parent.parent,
                                                   asset_store.directory)}
    except OSError:
        raise MediaError("CLAIMED_SPOOL_STORAGE", "The private candidate storage cannot be measured.") from None
    _check(len(devices) == 1, "CLAIMED_SPOOL_STORAGE",
           "The native attempt, worker spool and retained assets must share measured storage.")
    return _rehearse_native_hard_cut(edit, asset_store=asset_store,
        expected_recipe_sha256=expected_recipe_sha256, speech_origin_run_id=None, limits=DEFAULT_LIMITS,
        cancelled=cancelled, observe_audio=True, observe_visual=True, observe_vtt=True,
        observe_waveform=True, worker_destination=destination, current_narration=current_narration,
        observe_intervals=observe_intervals)


def _rehearse_native_hard_cut(edit, *, asset_store, expected_recipe_sha256, speech_origin_run_id,
                             limits, cancelled, observe_audio, observe_visual=False, observe_vtt=False,
                             observe_waveform=False, worker_destination=None, current_narration=None,
                             observe_intervals=False):
    _check(type(observe_intervals) is bool and (not observe_intervals or
           (worker_destination is not None and observe_waveform)), "FINAL_VISUAL_INTERVAL_SCOPE",
           "The visual interval scan requires a trusted private paired worker destination.")
    _check(not observe_waveform or (observe_audio and observe_visual and observe_vtt), "FINAL_WAVEFORM_INPUT",
           "A paired waveform requires all private observations.")
    _check(cancelled is None or callable(cancelled), "NATIVE_MUX_SCOPE", "The local cancellation guard is invalid.")
    if cancelled is not None and cancelled():
        raise MediaError("MEDIA_CANCELLED", "The local mux rehearsal was cancelled.")
    _, _, recipe = _resolve_rehearsal(edit, asset_store, expected_recipe_sha256, limits)
    deadline = time.monotonic() + recipe.operation_timeout_seconds

    def stop():
        if time.monotonic() >= deadline:
            raise MediaError("MEDIA_TIMEOUT", "The local mux rehearsal exhausted its shared deadline.")
        if cancelled is not None and cancelled():
            raise MediaError("MEDIA_CANCELLED", "The local mux rehearsal was cancelled.")
        return False

    try:
        stop()
        if current_narration is None:
            timeline = legacy_cut_projection(edit)
        else:
            from .private_narrated_handoff import project_claimed_narrated_edit

            timeline = project_claimed_narrated_edit(edit)
        plan = compile_offline_mix_plan(timeline)
        speech_slots = [item for item in plan["windows"] if item["kind"] == "narration"]
        if current_narration is None:
            _check(len(speech_slots) <= 1 and (speech_origin_run_id is None if not speech_slots else
                   type(speech_origin_run_id) is str and _RUN_ID.fullmatch(speech_origin_run_id)),
                   "NATIVE_MUX_ORIGIN", "Select exactly one completed speech origin or no origin for silence.")
        else:
            _check(len(speech_slots) == 1 and speech_origin_run_id is None and worker_destination is not None
                   and observe_waveform and observe_vtt, "NATIVE_MUX_CLAIMED_SOURCE",
                   "The current claimed speech requires one paired native worker rehearsal.")
        _check(plan["program_samples_per_channel"] == recipe.planned_audio_samples
               and len(plan["windows"]) == len(recipe.mix_windows)
               and all(tuple(p["output_samples"]) == r.program_samples and
                       ((p["kind"] == "narration") == (r.kind == "narration"))
                       for p, r in zip(plan["windows"], recipe.mix_windows, strict=True)),
               "NATIVE_MUX_MIX", "The sample plan differs from the measured hard-cut recipe.")
        origin = speech = None
        if speech_slots:
            _require_speech_envelope(recipe.media_limits)
            speech, = speech_slots
            if current_narration is None:
                origin = _origin(asset_store, speech_origin_run_id)
                original_plan = origin[1]
                original = [w for w in original_plan["windows"] if w["kind"] == "narration"]
                _check(original == [speech] and original_plan["gain_policy"] == plan["gain_policy"],
                       "NATIVE_MUX_ORIGIN", "The completed whole take does not match this exact speech placement.")
        caption_plan = None
        if observe_vtt:
            if current_narration is None:
                from .hard_cut_native_vtt import _prepare_private_vtt

                caption_plan = _prepare_private_vtt(edit, timeline, asset_store, speech_origin_run_id, origin, limits)
            else:
                caption_plan = _prepare_claimed_vtt(edit, timeline, plan, current_narration, limits)
        # The recipe caps native files separately. Account for Python assembly
        # buffers and immutable source handoff, not only child address space.
        speech_source_bytes = sum(slot.size_bytes for slot in recipe.inputs if slot.name.endswith(".wav"))
        python_envelope = (2 * recipe.planned_audio_samples * _FRAME_BYTES + 2 * speech_source_bytes
                           + 2 * recipe.resampled_take_limit_bytes + 8 * 1024 * 1024)
        _check(python_envelope <= limits.max_memory_bytes, "NATIVE_MUX_MIX",
               "The exact retained PCM would exceed the local assembly envelope.")
        work = asset_store.private_directory("work")
        if worker_destination is None:
            disk_preflight(work, required_bytes=recipe.total_scratch_bytes, limits=limits)
        else:
            _claimed_spool_preflight(recipe, work)
        stop()
        with _open_normalized_attempt(edit, asset_store=asset_store,
                expected_recipe_sha256=expected_recipe_sha256, limits=limits, cancelled=stop) as attempt:
            _check(tuple(s.ordinal for s in attempt.slots) == tuple(range(len(recipe.normalize))),
                   "NATIVE_MUX_SOURCE", "All exact normalized slots must be retained in recipe order.")
            attempt.runner.deadline = min(attempt.runner.deadline, deadline)
            if current_narration is None:
                pcm = _assemble(timeline, plan, speech, origin, speech_origin_run_id, asset_store, attempt, stop)
            else:
                pcm = _assemble_claimed_narration(timeline, plan, speech, current_narration, attempt, stop)
            wave_seal = _write_mix(attempt, pcm, plan)
            command = recipe.mux
            candidate = attempt.cwd / command.output_name

            def recheck_inputs():
                attempt.recheck_retained_bytes()
                _check(_sealed_bytes(attempt.cwd / recipe.mix_output_name,
                                     recipe.mix_output_limit_bytes, attempt.runner) == wave_seal,
                       "NATIVE_MUX_BYTES", "The retained WAV changed during the private rehearsal.")

            disk_preflight(attempt.cwd, required_bytes=command.file_limit_bytes + recipe.verification_pcm_limit_bytes,
                           limits=limits)
            recheck_inputs()
            attempt.runner.run("ffmpeg", command.argv, cwd=attempt.cwd, timeout=command.timeout_seconds,
                               file_limit=command.file_limit_bytes)
            recheck_inputs()
            sealed, frames, endpoint, decoded, pcm_seal = _inspect_candidate(attempt, candidate, speech is None)
            recheck_inputs()
            if current_narration is not None:
                current_narration.read()
            elif origin is not None:
                _check(_origin(asset_store, speech_origin_run_id) == origin, "NATIVE_MUX_ORIGIN",
                       "The completed speech binding changed during the private rehearsal.")
            stop()
            report = RehearsedHardCut(edit.digest, recipe.sha256, plan["plan_sha256"],
                                     None if speech is None else speech["source"]["sha256"], attempt.slots,
                                     pcm.pcm_sha256, wave_seal, sealed, frames, endpoint,
                                     recipe.planned_audio_samples, decoded)
            if observe_audio and observe_visual:
                def recheck_authority():
                    recheck_inputs()
                    if current_narration is not None:
                        current_narration.read()
                    elif origin is not None:
                        _check(_origin(asset_store, speech_origin_run_id) == origin, "NATIVE_MUX_ORIGIN",
                               "The completed speech binding changed during the private joint observation.")
                    stop()

                if observe_waveform:
                    return _observe_owned_av_witness(edit, attempt, report, pcm_seal, recheck_authority,
                        caption_plan, waveform_source=(pcm, timeline["audio_policy"]),
                        worker_destination=worker_destination, observe_intervals=observe_intervals)
                return _observe_owned_av_witness(edit, attempt, report, pcm_seal, recheck_authority, caption_plan)
            if observe_visual:
                from .hard_cut_native_visual_observer import _collect_retained_visual_boundaries

                markers = _collect_retained_visual_boundaries(edit, attempt, sealed)
                recheck_inputs()
                if origin is not None:
                    _check(_origin(asset_store, speech_origin_run_id) == origin, "NATIVE_MUX_ORIGIN",
                           "The completed speech binding changed during the private marker observation.")
                stop()
                return _RehearsedNativeVisualMarkers(report, markers)
            if not observe_audio:
                return report
            from .hard_cut_native_audio_observer import _collect_retained_aac_clock

            audio = _collect_retained_aac_clock(attempt, sealed, pcm_seal)
            _check(audio.audio_samples == decoded, "FINAL_AUDIO_PCM_COUNT",
                   "The observed decoded clock does not match the original strict PCM count.")
            recheck_inputs()
            if origin is not None:
                _check(_origin(asset_store, speech_origin_run_id) == origin, "NATIVE_MUX_ORIGIN",
                       "The completed speech binding changed during the private clock observation.")
            stop()
            return _RehearsedNativeAudioClock(report, audio)
    except MediaError:
        raise
    except (Conflict, OSError, TypeError, KeyError, ValueError, RecursionError):
        raise MediaError("NATIVE_MUX_UNAVAILABLE", "The scoped mux rehearsal could not complete safely.") from None
