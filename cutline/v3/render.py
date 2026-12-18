"""Actual offline motion/media handlers and a measured, no-clobber MP4 export."""
from __future__ import annotations

from dataclasses import asdict, replace
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import time
import wave

from .audio import mix_audio, synthesize_offline
from .caption_alignment import caption_delivery, compile_pinned_caption_timeline, pinned_webvtt, verify_pinned_caption_report
from .caption_audio_evidence import verify_rendered_speech
from .speech import CAPTION_COMPILER_VERSION, SPEECH_COMPILERS
from .speech_media import synthesize_pinned_fixture
from .ordinary_export_evidence import verify_mixed_signal, verify_placed_visuals
from .media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, canonical, disk_preflight, preflight_tools, probe_audio, probe_video, publish_new, sha256_file
from .timeline import CompiledTimeline, compile_timeline, read_timeline, validate_timeline, webvtt


RENDER_VERSION = "cutline.render.v1"


def generate_motion_fixture(shot, destination, *, runner=None, limits=DEFAULT_LIMITS, fps=24, native_audio=True):
    """A moving FFmpeg calibration pattern. It is never AI-generation evidence."""
    try:
        generation = shot["generation"]
        frames = generation["duration_frames"]
        width, height = generation["width"], generation["height"]
        if generation["mode"] != "text_to_video" or generation["reference_asset_ids"]:
            raise MediaError("CONDITIONING_UNSUPPORTED", "The offline motion fixture cannot execute identity or reference conditioning.")
        if type(frames) is not int or not 90 <= frames <= 450 or frames % 30 or type(fps) is not int or not 1 <= fps <= 60:
            raise MediaError("FIXTURE_DURATION", "The motion fixture request exceeds its envelope.")
        if type(width) is not int or type(height) is not int or (width, height) != (720, 1280):
            raise MediaError("FIXTURE_DIMENSIONS", "The motion fixture requires its pinned 720 by 1280 source profile.")
        hue = int(hashlib.sha256(shot["id"].encode()).hexdigest()[:4], 16) % 360
    except (KeyError, TypeError, AttributeError):
        raise MediaError("FIXTURE_REQUEST", "The synthetic motion request is malformed.") from None
    destination = Path(destination)
    runner = runner or ToolRunner(limits=limits)
    disk_preflight(destination.parent, limits=limits)
    preflight_tools(runner, destination.parent, generator=True)
    source_frames = math.ceil(Fraction(frames * fps, 30))
    seconds = source_frames / fps
    with tempfile.TemporaryDirectory(prefix="v3-motion-", dir=destination.parent) as temporary:
        directory = Path(temporary)
        result = directory / "motion.mp4"
        args = ["-nostdin", "-v", "error", "-n", "-threads", str(limits.threads), "-filter_threads", "1",
            "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={fps}:duration={seconds:.9f}"]
        if native_audio:
            args += ["-f", "lavfi", "-i", f"sine=frequency={220 + hue}:sample_rate=48000:duration={seconds:.9f}"]
        args += ["-map", "0:v:0", "-vf", f"hue=h={hue},format=yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
                 "-crf", "28", "-threads", str(limits.threads), "-frames:v", str(source_frames)]
        args += ["-map", "1:a:0", "-c:a", "aac", "-b:a", "96k"] if native_audio else ["-an"]
        args += ["-t", f"{seconds:.9f}", "-movflags", "+faststart", "-f", "mp4", str(result)]
        runner.run("ffmpeg", args, cwd=directory, timeout=30 + seconds * 2,
                   file_limit=limits.max_temporary_bytes)
        metadata = probe_video(result, runner=runner, limits=limits)
        if (metadata["width"], metadata["height"], metadata["fps_num"], metadata["fps_den"], metadata["frame_count"]) != (width, height, fps, 1, source_frames):
            raise MediaError("FIXTURE_MEASUREMENT", "The measured fixture does not match its pinned generation request.")
        metadata.update(provenance="synthetic_offline", fixture="moving_testsrc2", creative_quality="not_evaluated")
        publish_new(result, destination)
    return metadata


def _sources(timeline, assets, asset_store, *, runner, limits):
    paths = {}
    video_ids = {entry["asset_id"] for entry in timeline["video"]}
    for logical, revision in timeline["source_revisions"].items():
        if logical not in assets:
            raise MediaError("RENDER_SOURCE", "A pinned render source is unavailable.")
        asset = assets[logical]
        if asset.revision_id != revision or asset.sha256 != timeline["source_hashes"].get(logical):
            raise MediaError("RENDER_REVISION", "A source changed after timeline compilation.")
        path = asset_store.path(asset, verify=True)
        measured = probe_video(path, runner=runner, limits=limits) if logical in video_ids else probe_audio(path, limits=limits)
        if measured != timeline["source_metadata"][logical]:
            raise MediaError("RENDER_MEASUREMENT", "The source measurement changed after timeline compilation.")
        paths[logical] = path
    return paths


def validate_export(path, timeline, *, runner=None, limits=DEFAULT_LIMITS, verify_decoded_audio=None,
                    verify_decoded_video=None, verify_expected_mix=None):
    """Technical evidence only; sampled motion is not a creative-quality verdict."""
    validate_timeline(timeline)
    runner = runner or ToolRunner(limits=limits)
    path = Path(path)
    measured = probe_video(path, runner=runner, limits=limits)
    if (measured["width"], measured["height"], measured["fps_num"], measured["fps_den"], measured["frame_count"]) != (720, 1280, 30, 1, timeline["duration_frames"]):
        raise MediaError("EXPORT_VIDEO_PROFILE", "The actual export differs from its pinned frame count, size or rate.")
    if measured["native_audio_streams"] != 1 or measured.get("audio_sample_rate") != 48000 or measured.get("audio_channels") != 2:
        raise MediaError("EXPORT_AUDIO_PROFILE", "The export must contain one 48 kHz stereo AAC soundtrack.")
    base = ["-nostdin", "-v", "error", "-threads", str(limits.threads), "-filter_threads", "1", "-xerror",
            "-err_detect", "explode", "-protocol_whitelist", "file,pipe", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0", "-i", str(path)]
    runner.run("ffmpeg", [*base, "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"], cwd=path.parent, timeout=120)
    samples = runner.run("ffmpeg", [*base, "-map", "0:v:0", "-an", "-vf", "fps=5,scale=16:16,format=gray", "-pix_fmt", "gray", "-f", "rawvideo", "-"], cwd=path.parent, timeout=120)
    if len(samples) % 256 or not samples:
        raise MediaError("MOTION_EVIDENCE", "The sampled motion evidence is incomplete.")
    unique = len({samples[index:index + 256] for index in range(0, len(samples), 256)})
    if unique < 2:
        raise MediaError("FROZEN_EXPORT", "The full export has no observed frame variation; full-motion evidence is required.")
    visual = None if verify_decoded_video is None else verify_decoded_video(path)
    with tempfile.TemporaryDirectory(prefix="v3-verify-", dir=path.parent) as temporary:
        decoded = Path(temporary) / "decoded.wav"
        decode_bytes = (timeline["duration_frames"] * 1600 + 1024) * 4 + 16_384
        if decode_bytes > min(limits.max_output_bytes, limits.max_temporary_bytes):
            raise MediaError("TEMPORARY_LIMIT", "Export verification exceeds its configured PCM storage budget.")
        runner.run("ffmpeg", [*base, "-map", "0:a:0", "-vn", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", "-f", "wav", str(decoded)], cwd=path.parent, timeout=60,
                   file_limit=decode_bytes)
        audio = probe_audio(decoded, limits=limits, duration_tolerance_samples=1024)
        expected = timeline["duration_frames"] * 1600
        if not expected <= audio["sample_count"] <= expected + 1024:
            raise MediaError("EXPORT_AUDIO_DURATION", "Decoded AAC sample coverage disagrees with the compiled timeline.")
        if timeline["audio_policy"] == "fully_silent" and audio["peak_sample"] > 1:
            raise MediaError("UNEXPECTED_AUDIO", "A fully silent export contains unintended source sound.")
        if timeline["audio_policy"] == "external_narration" and not audio["nonzero_samples"]:
            raise MediaError("MISSING_NARRATION", "The export is silent despite planned narration.")
        if audio["clipped_samples"]:
            raise MediaError("EXPORT_CLIPPING", "Decoded export audio contains clipped samples.")
        timing = None if verify_decoded_audio is None else verify_decoded_audio(decoded, audio)
        mix_signal = None if verify_expected_mix is None else verify_expected_mix(decoded)
    report = {"schema_version": "cutline.media-verification.v1", "technical_status": "pass",
        "creative_status": "not_reviewed", "video": measured, "audio": audio,
        "timeline_digest": hashlib.sha256(canonical(timeline).encode()).hexdigest(),
        "artifact_sha256": sha256_file(path), "source_revisions": timeline["source_revisions"],
        "source_hashes": timeline["source_hashes"], "render_version": RENDER_VERSION,
        "motion_evidence": {"sample_rate": 5, "sample_count": len(samples) // 256, "unique_samples": unique,
                            "assessment": "sampled_variation_only; identity, full-clip freezes and creative quality require separate review"},
        "captions": {"status": timeline["caption_status"], "precision": "utterance_window", "word_alignment": False,
                     "cue_count": len(timeline["captions"]), "delivery": "sidecar_webvtt"},
        "tolerances": {"video_frames": 0, "aac_decode_tail_samples": 1024, "caption_rounding_ms": 1},
        "native_audio_policy": "mute_all"}
    if timing is not None:
        report["pinned_audio_timing"] = timing
    if visual is not None:
        report["source_relative_visual"] = visual
    if mix_signal is not None:
        report["ordinary_mix_signal"] = mix_signal
    return report


def render_timeline(compiled, *, assets, asset_store, destination, runner=None, limits=DEFAULT_LIMITS):
    timeline = compiled.to_dict() if isinstance(compiled, CompiledTimeline) else json.loads(canonical(compiled))
    validate_timeline(timeline)
    destination = Path(destination)
    runner = runner or ToolRunner(limits=limits)
    disk_preflight(destination.parent, required_bytes=timeline["duration_frames"] * 60_000, limits=limits)
    tool_version = preflight_tools(runner, destination.parent)
    paths = _sources(timeline, assets, asset_store, runner=runner, limits=limits)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="v3-render-", dir=destination.parent) as temporary:
        directory = Path(temporary)
        names, temporary_bytes = [], 0
        verification_reserve = (timeline["duration_frames"] * 1600 + 1024) * 4 + 16_384
        for index, entry in enumerate(timeline["video"]):
            normalized = directory / f"segment_{index:03}.mp4"
            start, end = entry["source_in_frame"], entry["source_in_frame"] + entry["duration_frames"]
            filters = f"setpts=PTS-STARTPTS,fps=30:start_time=0:round=near,trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS,scale=720:1280:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=720:1280:(ow-iw)/2:(oh-ih)/2:black,setsar=1,format=yuv420p"
            runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-threads", str(limits.threads), "-filter_threads", "1",
                "-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0", "-i", str(paths[entry["asset_id"]]),
                "-map", "0:v:0", "-an", "-vf", filters, "-frames:v", str(entry["duration_frames"]),
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-threads", str(limits.threads), "-r", "30", "-fps_mode", "cfr",
                "-video_track_timescale", "15360", "-movflags", "+faststart", "-f", "mp4", str(normalized)],
                cwd=directory, timeout=30 + entry["duration_frames"] / 15,
                file_limit=limits.max_temporary_bytes - temporary_bytes - verification_reserve)
            metadata = probe_video(normalized, runner=runner, limits=limits)
            if metadata["frame_count"] != entry["duration_frames"]:
                raise MediaError("NORMALIZED_SHORT", "Frame normalization could not supply the required coverage without padding.")
            temporary_bytes += normalized.stat().st_size
            if temporary_bytes > limits.max_temporary_bytes:
                raise MediaError("TEMPORARY_LIMIT", "Render intermediates exceed their storage envelope.")
            names.append(normalized.name)
        playlist = directory / "segments.txt"
        playlist.write_text("".join(f"file '{name}'\n" for name in names), encoding="ascii")
        mixed = directory / "mixed.wav"
        temporary_bytes += playlist.stat().st_size
        mix_limits = replace(limits, max_temporary_bytes=max(0, limits.max_temporary_bytes - temporary_bytes - verification_reserve))
        mix_metadata = mix_audio(timeline, assets, asset_store, mixed, runner=runner, limits=mix_limits)
        temporary_bytes += mixed.stat().st_size
        if temporary_bytes >= limits.max_temporary_bytes:
            raise MediaError("TEMPORARY_LIMIT", "Render intermediates exceed their storage envelope.")
        candidate = directory / "candidate.mp4"
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-threads", str(limits.threads),
            "-protocol_whitelist", "file", "-f", "concat", "-safe", "1", "-i", str(playlist),
            "-protocol_whitelist", "file", "-f", "wav", "-i", str(mixed), "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-t", f"{timeline['duration_frames'] / 30:.9f}", "-movflags", "+faststart", "-f", "mp4", str(candidate)],
            cwd=directory, timeout=60, file_limit=limits.max_temporary_bytes - temporary_bytes - verification_reserve)
        evidence = validate_export(candidate, timeline, runner=runner, limits=limits)
        evidence["mix"] = mix_metadata
        evidence["tool_version"] = tool_version
        evidence["resource_envelope"] = asdict(limits)
        evidence["elapsed_seconds"] = round(time.monotonic() - started, 3)
        metadata = dict(evidence["video"])
        metadata.update(render_version=RENDER_VERSION, timeline_digest=evidence["timeline_digest"], verification=evidence)
        for logical in timeline["source_revisions"]:
            asset_store.path(assets[logical], verify=True)
        if runner.cancelled():
            raise MediaError("MEDIA_CANCELLED", "The export was cancelled before completion.")
        publish_new(candidate, destination)
    return metadata


def _write(destination, content):
    with Path(destination).open("xb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def offline_handlers(*, limits=DEFAULT_LIMITS):
    """Handlers for the durable V3 worker; they never import a paid provider."""
    def runner(context):
        return ToolRunner(limits=limits, cancelled=lambda: context.store.get_run(context.run_id)["cancel_requested"])

    def video(context, destination):
        return generate_motion_fixture(context.node.request["shot"], destination, runner=runner(context), limits=limits)

    def audio(context, destination):
        request = context.node.request
        if request["audio"]["kind"] != "narration":
            raise MediaError("SILENCE_SYNTHESIS", "Explicit silence must not invoke speech synthesis.")
        if context.revision.compiler_version in SPEECH_COMPILERS:
            return synthesize_pinned_fixture(request["speech"], destination, audio_id=request["audio"]["id"],
                text=request["audio"]["text"], runner=runner(context), limits=limits)
        return synthesize_offline(request["audio"]["text"], destination, voice=request["voice"], runner=runner(context), limits=limits)

    def timeline(context, destination):
        media = {"assets": context.inputs, "asset_store": context.assets, "runner": runner(context), "limits": limits}
        evidence = None
        if context.revision.compiler_version == CAPTION_COMPILER_VERSION:
            compiled, evidence = compile_pinned_caption_timeline(context.revision, **media)
        else:
            compiled = compile_timeline(context.revision.manifest, **media)
        _write(destination, canonical(compiled.to_dict()).encode())
        metadata = {"schema_version": "cutline.timeline.v1", "timeline_digest": compiled.digest}
        if evidence is not None:
            metadata["pinned_caption_evidence"] = evidence
        return metadata

    def load(context):
        asset = context.inputs["_timeline"]
        data = read_timeline(context.assets.path(asset, verify=True))
        evidence = None
        if context.revision.compiler_version == CAPTION_COMPILER_VERSION:
            evidence = verify_pinned_caption_report(data, asset.metadata.get("pinned_caption_evidence"), context.revision)
        elif "pinned_caption_evidence" in asset.metadata:
            raise MediaError("CAPTION_EVIDENCE_CHANGED", "This execution did not authorize the saved caption method.")
        return data, evidence

    def render(context, destination):
        data, _ = load(context)
        return render_timeline(data, assets=context.inputs, asset_store=context.assets, destination=destination, runner=runner(context), limits=limits)

    def captions(context, destination):
        data, evidence = load(context)
        sidecar = (pinned_webvtt(data) if evidence is not None else webvtt(data)).encode("utf-8")
        _write(destination, sidecar)
        metadata = {"schema_version": "cutline.captions.v1", "format": "webvtt",
                    "status": data["caption_status"], "precision": "utterance_window"}
        if evidence is not None:
            metadata["caption_delivery"] = caption_delivery(data, evidence, sidecar)
        return metadata

    def verify(context, destination):
        data, evidence = load(context)
        tools = runner(context)
        paths = _sources(data, context.inputs, context.assets, runner=tools, limits=limits)
        caption_asset = context.inputs["_captions"]
        caption_path = context.assets.path(caption_asset, verify=True)
        sidecar = (pinned_webvtt(data) if evidence is not None else webvtt(data)).encode("utf-8")
        if caption_path.read_bytes() != sidecar:
            raise MediaError("CAPTION_REVISION", "The caption artifact does not match the pinned timeline.")
        def placed_visuals(path):
            result = verify_placed_visuals(path, data, paths, runner=tools)
            for logical in {entry["asset_id"] for entry in data["video"]}:
                context.assets.path(context.inputs[logical], verify=True)
            return result

        def expected_mix(decoded):
            # Produce reference PCM independently of the retained Render,
            # using the exact saved sources and timeline after accounting for
            # the already-open decoded export WAV in the shared budget.
            remaining = limits.max_temporary_bytes - decoded.stat().st_size
            scoped = replace(limits, max_temporary_bytes=max(0, remaining))
            expected = decoded.parent / "expected-mix.wav"
            mix_audio(data, context.inputs, context.assets, expected, runner=tools, limits=scoped)
            result = verify_mixed_signal(expected, decoded, data, cancelled=tools.cancelled)
            for entry in data["audio"]:
                if entry["kind"] == "narration":
                    context.assets.path(context.inputs[entry["asset_id"]], verify=True)
            return result

        options = {"runner": tools, "limits": limits, "verify_decoded_video": placed_visuals}
        if evidence is not None:
            options["verify_decoded_audio"] = lambda path, meta: verify_rendered_speech(
                path, meta, data, context.inputs, context.assets, limits=limits, cancelled=tools.cancelled)
        elif data["audio_policy"] == "external_narration":
            options["verify_expected_mix"] = expected_mix
        rendered = context.inputs["_render"]
        report = validate_export(context.assets.path(rendered, verify=True), data, **options)
        if report["artifact_sha256"] != rendered.sha256:
            raise MediaError("EXPORT_REVISION_CHANGED", "The saved video changed during verification.")
        if evidence is not None:
            delivery = caption_delivery(data, evidence, sidecar)
            if (caption_asset.sha256 != delivery["caption_sha256"]
                    or canonical(caption_asset.metadata.get("caption_delivery")) != canonical(delivery)):
                raise MediaError("CAPTION_REVISION", "Caption completeness does not match the pinned sidecar revision.")
            report["pinned_caption_evidence_sha256"] = evidence["report_sha256"]
            report["caption_delivery"] = {**delivery, "caption_revision_id": caption_asset.revision_id}
        _write(destination, canonical(report).encode())
        return {"schema_version": report["schema_version"], "technical_status": report["technical_status"], "creative_status": "not_reviewed"}

    return {"video": video, "audio": audio, "timeline": timeline, "render": render, "captions": captions, "verify": verify}
