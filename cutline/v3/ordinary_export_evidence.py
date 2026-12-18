"""Bounded source-relative evidence for the ordinary local export verifier.

These checks witness obvious contradictions, not general visual or speech quality.
"""
from array import array
import sys
import time
import wave

from .media_probe import MediaError

_GRID = 16
_PIXELS = _GRID * _GRID
_MIN_FRAMES = 3
_BRACKET = 2
_BLOCK = 2400  # 50 ms at 48 kHz.
_GUARD = 1440  # Ignore AAC transitions within 30 ms of a placement boundary.
_STEREO_AT_48K = (2, 2, 48000)


_CANCEL_PERIOD = 0.125


def _scan_fence(runner):
    """Poll the durable run state by wall time, not once per frame/sample."""
    checked = float("-inf")

    def check(*, force=False):
        nonlocal checked
        now = time.monotonic()
        if now >= runner.deadline:
            raise MediaError("MEDIA_TIMEOUT", "The source-relative export check exceeded its runtime budget.")
        if force or now - checked >= _CANCEL_PERIOD:
            if runner.cancelled():
                raise MediaError("MEDIA_CANCELLED", "The source-relative export check was cancelled.")
            checked = time.monotonic()
            if checked >= runner.deadline:
                raise MediaError("MEDIA_TIMEOUT", "The source-relative export check exceeded its runtime budget.")

    return check


def video_placement_filters(start, frames):
    """The ordinary renderer's timing and portrait placement, before encoding."""
    return (f"setpts=PTS-STARTPTS,fps=30:start_time=0:round=near,"
            f"trim=start_frame={start}:end_frame={start + frames},setpts=PTS-STARTPTS,"
            "scale=720:1280:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            "pad=720:1280:(ow-iw)/2:(oh-ih)/2:black,setsar=1,format=yuv420p")


def _decode_grid(path, frames, *, runner, placement=None):
    count = frames * _PIXELS
    grid = f"scale={_GRID}:{_GRID}:flags=area,format=gray"
    filters = grid if placement is None else video_placement_filters(placement, frames) + "," + grid
    raw = runner.run("ffmpeg", ["-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
        "-threads", str(runner.limits.threads), "-filter_threads", "1", "-protocol_whitelist", "file,pipe",
        "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0", "-i", str(path),
        "-map", "0:v:0", "-an", "-vf", filters, "-fps_mode", "passthrough",
        "-c:v", "rawvideo", "-threads:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        cwd=path.parent, output_limit=count, timeout=120)
    if len(raw) != count:
        raise MediaError("EXPORT_VISUAL_COVERAGE", "The visual trace does not cover the exact placed frames.")
    view = memoryview(raw)
    return [view[i:i + _PIXELS] for i in range(0, count, _PIXELS)]


def _delta(a, b):
    return sum(abs(x - y) for x, y in zip(a, b, strict=True))


def _contradiction(expected, actual, check):
    distances = []
    for a, b in zip(expected, actual, strict=True):
        check()
        distances.append(_delta(a, b))
    for black in (True, False):
        cursor = 0
        while cursor < len(actual):
            check()
            start, anchor = cursor, actual[cursor]
            cursor += 1
            if black and max(anchor) > 12:
                continue
            while cursor < len(actual) and (max(actual[cursor]) <= 12 if black
                                           else _delta(actual[cursor], anchor) <= _PIXELS):
                check()
                cursor += 1
            if cursor - start < _MIN_FRAMES or start < _BRACKET or cursor + _BRACKET > len(actual):
                continue
            # Bracket within the same intended source, rather than comparing
            # across cuts or labelling intentionally dark/still source material.
            if any(d > 5 * _PIXELS for d in (*distances[start - _BRACKET:start],
                                            *distances[cursor:cursor + _BRACKET])):
                continue
            if black:
                if all(d >= 14 * _PIXELS for d in distances[start:cursor]):
                    return "black", start, cursor
            elif (sum(d >= 6 * _PIXELS for d in distances[start:cursor]) >= 2
                  and any(_delta(expected[start], f) >= 9 * _PIXELS for f in expected[start + 1:cursor])):
                return "held", start, cursor
    return None


def verify_placed_visuals(path, timeline, paths, *, runner):
    """Compare all low-resolution decoded frames only inside measured placements."""
    count = timeline["duration_frames"]
    if count * _PIXELS > runner.limits.max_tool_output_bytes:
        raise MediaError("EXPORT_VISUAL_COVERAGE", "The visual trace exceeds the verification byte budget.")
    check = _scan_fence(runner)
    check(force=True)
    exported = _decode_grid(path, count, runner=runner)
    for entry in timeline["video"]:
        start = entry["start_frame"]
        frames = entry["duration_frames"]
        source = _decode_grid(paths[entry["asset_id"]], frames, runner=runner, placement=entry["source_in_frame"])
        problem = _contradiction(source, exported[start:start + frames], check)
        if problem is not None:
            kind, first, end = problem
            description = "black" if kind == "black" else "frozen"
            raise MediaError("EXPORT_VISUAL_CONTRADICTION",
                             f"An unexpected {description} interval spans frames {start + first}–{start + end - 1}.",
                             "Compare the retained export with the saved original shot before resuming.")
    check(force=True)
    return {"method": "ordinary-source-relative-grid-v1",
            "status": "no_clear_interior_contradiction", "frame_count": count,
            "minimum_interval_frames": _MIN_FRAMES, "grid_side": _GRID,
            "assessment": "same_placement_interior_black_or_held_thumbnail_only"}


def _block_energy(stream, first, count):
    stream.setpos(first)
    raw = stream.readframes(count)
    if len(raw) != count * 4:
        raise ValueError()
    values = array("h", raw)
    if sys.byteorder != "little":
        values.byteswap()
    return sum(value * value for value in values)


def verify_mixed_signal(expected, decoded, timeline, *, runner):
    """Find sustained loss in strong expected mixed PCM windows; not word-level."""
    total = timeline["duration_frames"] * 1600
    active, assessed, placements = 0, 0, []
    check = _scan_fence(runner)
    check(force=True)
    try:
        with wave.open(str(expected), "rb") as reference, wave.open(str(decoded), "rb") as actual:
            for stream in (reference, actual):
                if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) != _STEREO_AT_48K:
                    raise ValueError()
            if reference.getnframes() != total or not total <= actual.getnframes() <= total + 1024:
                raise ValueError()
            for entry in timeline["audio"]:
                if entry["kind"] != "narration":
                    continue
                start = entry["start_frame"] * 1600 + _GUARD
                end = (entry["start_frame"] + entry["duration_frames"]) * 1600 - _GUARD
                consecutive = 0
                before = active
                for first in range(start, end - _BLOCK + 1, _BLOCK):
                    check()
                    wanted = _block_energy(reference, first, _BLOCK)
                    if wanted < 2 * _BLOCK * 192 ** 2:
                        consecutive = 0  # Source breath/pause or genuinely weak signal.
                        continue
                    active += 1
                    observed = _block_energy(actual, first, _BLOCK)
                    low = observed * 64 < wanted and observed < 2 * _BLOCK * 128 ** 2
                    consecutive = consecutive + 1 if low else 0
                    if consecutive == 2:
                        raise MediaError("EXPORT_NARRATION_LOSS",
                                         "An expected active narration interval is missing from the decoded export.",
                                         "Compare the local export and saved narration before resuming; do not buy a new take.")
                windows = active - before
                assessed += windows > 0
                placements.append({"placement_id": entry["id"], "asset_revision_id": entry["asset_revision_id"],
                                   "status": "active_windows_checked" if windows else "unassessed_no_measurable_window",
                                   "compared_active_windows": windows})
    except MediaError:
        raise
    except (OSError, EOFError, ValueError, wave.Error):
        raise MediaError("EXPORT_MIX_COVERAGE", "The retained mix comparison did not cover the exact PCM layout.") from None
    check(force=True)
    if not assessed:
        status = "insufficient_reference_activity"
    elif assessed < len(placements):
        status = "partially_checked_expected_active_windows"
    else:
        status = "checked_expected_active_windows"
    return {"method": "ordinary-mix-active-window-v1", "status": status,
            "compared_active_windows": active, "planned_narration_placements": len(placements),
            "narration_placements_with_active_windows": assessed, "placements": placements,
            "minimum_consecutive_missing_windows": 2, "window_samples": _BLOCK, "word_alignment": False}
