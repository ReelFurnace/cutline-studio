"""Dedicated normal-worker Render recipe for versioned private quiet joins.

The predecessor renderer is used unchanged for every unpinned graph. This
additive recipe retains its bounded FFmpeg transport and source validation,
replacing only creation of the intermediate PCM. The earlier renderer's
exact bytes remain available to the rollback witness.
"""
from dataclasses import asdict, replace
import json
from pathlib import Path
import tempfile
import time

from .execution import canonical
from .media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, disk_preflight, preflight_tools, probe_video, publish_new
from .quiet_join_execution import quiet_join_mix_enabled
from .quiet_join_render_mix import mix_quiet_join_audio
from .render import RENDER_VERSION, _sources, validate_export
from .timeline import CompiledTimeline, read_timeline, validate_timeline


def _render_quiet_join_timeline(compiled, *, assets, asset_store, destination, runner=None, limits=DEFAULT_LIMITS):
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
        mix_metadata = mix_quiet_join_audio(timeline, assets, asset_store, mixed, runner=runner, limits=mix_limits)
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



def with_quiet_join_handlers(ordinary, *, limits=DEFAULT_LIMITS):
    """Select only from the saved graph, never a mutable startup flag."""
    def render(context, destination):
        if not quiet_join_mix_enabled(context.revision):
            return ordinary["render"](context, destination)
        assumed = context.inputs["_timeline"]
        data = read_timeline(context.assets.path(assumed, verify=True))
        runner = ToolRunner(limits=limits, cancelled=context.cancelled)
        return _render_quiet_join_timeline(data, assets=context.inputs, asset_store=context.assets,
                                           destination=destination, runner=runner, limits=limits)
    return {**ordinary, "render": render}
