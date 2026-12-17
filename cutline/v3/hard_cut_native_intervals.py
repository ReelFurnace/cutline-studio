"""Explicit private source-relative scan for obvious in-slot black/hold contradictions."""
from dataclasses import dataclass
import time

from .hard_cut_native_normalize import _check, _live
from .media_probe import MediaError


SCHEMA = "cutline.private-visual-intervals.v1"
_SIDE = 24
_PIXELS = _SIDE * _SIDE
_MAX_FRAMES = 720
_MIN_INTERVAL = 30
_BRACKET = 4
_DECODE_SECONDS = 15
_MAX_SCAN_SECONDS = 3 * _DECODE_SECONDS + 3


@dataclass(frozen=True)
class PrivateVisualIntervals:
    status: str
    reason: str
    frames: int

    def to_dict(self):
        return {"schema_version": SCHEMA, "status": self.status, "reason": self.reason,
                "frames": self.frames}


def valid_private_visual_interval_record(value, frames):
    if (type(value) is not dict or set(value) != {"schema_version", "status", "reason", "frames"}
            or value["schema_version"] != SCHEMA or type(value["frames"]) is not int):
        return False
    status, reason, measured = value["status"], value["reason"], value["frames"]
    if status == "inconclusive" and reason in ("unsupported_profile", "shared_limits"):
        return measured == 0
    return (type(frames) is int and 0 < measured == frames <= _MAX_FRAMES
            and ((status, reason) in (("inconclusive", "ambiguous_motion_or_agreement"),
                                      ("no_clear_contradiction", "bounded_source_comparison"))))


def _delta(first, second):
    # Exact discrete L1 on a gray thumbnail. Thresholds below use sums
    # rather than floating approximations or an FPS-dependent sample stride.
    return sum(abs(a - b) for a, b in zip(first, second, strict=True))


def _runs(frames, *, black):
    """Yield half-open, contiguous dark or near-identical runs in one slot."""
    first = 0
    while first < len(frames):
        anchor = frames[first]
        end = first + 1
        if black:
            if max(anchor) > 10:
                first = end
                continue
            while end < len(frames) and max(frames[end]) <= 10:
                end += 1
        else:
            # An anchor for the entire run prevents a gradual drift from
            # appearing stationary as it would with adjacent-only differences.
            while end < len(frames) and _delta(anchor, frames[end]) <= 2 * _PIXELS:
                end += 1
        if end - first >= _MIN_INTERVAL:
            yield first, end
        first = end


def _slot(reference, output):
    at = [_delta(a, b) for a, b in zip(reference, output, strict=True)]
    motion = [0, *(_delta(a, b) for a, b in zip(reference[:-1], reference[1:], strict=True))]
    for black in (True, False):
        for start, end in _runs(output, black=black):
            if start < _BRACKET or end + _BRACKET > len(at):
                continue
            # This checks *interior* runs with the same moving source in
            # agreement on both sides. Exclude cut boundaries, fades with
            # unclear alignment and camera-light changes without strong proof.
            if any(n > 6 * _PIXELS for n in (*at[start - _BRACKET:start], *at[end:end + _BRACKET])):
                continue
            size = end - start
            differences = sum(n >= 14 * _PIXELS for n in at[start:end])
            changes = sum(n >= 12 * _PIXELS for n in motion[start + 1:end])
            if (differences >= max(10, size // 3) and changes >= 3
                    and (not black or sum(max(frame) >= 128 for frame in reference[start:end]) >= size // 2)):
                return "black" if black else "held", False
    # Compare only the fixed high-contrast local profile. Low motion or
    # unexplained disagreement outside the strict holds is inconclusive.
    enough_motion = sum(n >= 12 * _PIXELS for n in motion) >= 3
    nearly_all_agree = sum(n <= 6 * _PIXELS for n in at) * 100 >= len(at) * 95
    return None, enough_motion and nearly_all_agree


def _decode(attempt, name, frames):
    runner = attempt.runner
    count = frames * _PIXELS
    output = runner.run("ffmpeg", ["-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
        "-threads", "1", "-filter_threads", "1", "-protocol_whitelist", "file", "-f", "mov",
        "-enable_drefs", "0", "-use_absolute_path", "0", "-i", name, "-map", "0:v:0", "-an",
        "-vf", f"scale={_SIDE}:{_SIDE}:flags=area,format=gray", "-fps_mode", "passthrough",
        "-c:v", "rawvideo", "-threads:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        cwd=attempt.cwd, output_limit=count, timeout=_DECODE_SECONDS)
    _check(len(output) == count, "FINAL_VISUAL_INTERVAL_CLOCK",
           "The private visual trace does not cover the exact retained frame count.")
    return tuple(memoryview(output)[i:i + _PIXELS] for i in range(0, count, _PIXELS))


def observe_private_visual_intervals(attempt, report, recheck):
    """Use decoded ordinals inside a checked exact clock, never requested FPS."""
    recipe = attempt.recipe
    frames = report.video_frames
    _live(attempt.runner)
    if len(recipe.normalize) != 2 or not 0 < frames <= _MAX_FRAMES:
        return PrivateVisualIntervals("inconclusive", "unsupported_profile", 0)
    slots = attempt.slots
    _check(tuple(slot.ordinal for slot in slots) == (0, 1)
           and tuple(slot.frames for slot in slots) == tuple(stage.expected_video_frames for stage in recipe.normalize)
           and frames == recipe.mux.expected_video_frames == sum(slot.frames for slot in slots)
           and all(slot.recipe_sha256 == recipe.sha256 and slot.first_pts == 0 and slot.time_base == (1, 15360)
                   and slot.exclusive_end == slot.frames * 512 for slot in slots)
           and report.exclusive_video_end_ticks == frames * 512,
           "FINAL_VISUAL_INTERVAL_CLOCK", "The exact normalized and final placements disagree.")
    limits = attempt.runner.limits
    if (frames * _PIXELS > limits.max_tool_output_bytes
            or 4 * 1024 * 1024 > limits.max_memory_bytes
            or limits.max_process_seconds < _DECODE_SECONDS
            or attempt.runner.deadline - time.monotonic() < _MAX_SCAN_SECONDS):
        return PrivateVisualIntervals("inconclusive", "shared_limits", 0)

    recheck()
    final = _decode(attempt, recipe.mux.output_name, frames)
    recheck()
    cursor, reliable = 0, True
    for slot, stage in zip(slots, recipe.normalize, strict=True):
        reference = _decode(attempt, stage.output_name, slot.frames)
        recheck()
        defect, comparable = _slot(reference, final[cursor:cursor + slot.frames])
        cursor += slot.frames
        reliable = reliable and comparable
        recheck()
        if defect is not None:
            detail = "black" if defect == "black" else "frozen"
            raise MediaError("FINAL_VISUAL_INTERVAL_HELD",
                f"The retained video has an unexplained {detail} interval inside a measured moving source.",
                "Review the same local render and pinned source. No replacement media was requested.")
    return (PrivateVisualIntervals("no_clear_contradiction", "bounded_source_comparison", frames)
            if reliable else PrivateVisualIntervals("inconclusive", "ambiguous_motion_or_agreement", frames))
