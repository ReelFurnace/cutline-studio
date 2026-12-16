"""Check a trusted local Cutline candidate's visual duration; never authorizes dispatch.

Usage: python tools/v3_export_floor.py export.mp4 --minimum-seconds 61
"""
from __future__ import annotations

import argparse
from dataclasses import replace
from fractions import Fraction
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cutline.v3.media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, local_file, probe_video


def minimum_frames(seconds: str) -> int:
    # Decimal text only; round up, never down through binary floating point.
    if not isinstance(seconds, str) or not re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,9})?", seconds):
        raise MediaError("MINIMUM_FORMAT", "Use positive decimal seconds with up to nine fractional places.")
    frames = Fraction(seconds) * 30
    if frames <= 0:
        raise MediaError("MINIMUM_FORMAT", "The requested minimum must be greater than zero.")
    return -(-frames.numerator // frames.denominator)


def check(path: Path, seconds: str) -> dict:
    floor = minimum_frames(seconds)
    # This offline tool does not change legacy default media, timeline or worker limits.
    # For its single supported rate, frame budget also bounds decoder wall duration.
    limits = replace(DEFAULT_LIMITS, max_duration_seconds=(DEFAULT_LIMITS.max_frames + 29) // 30)
    if floor > limits.max_frames:
        raise MediaError("FRAME_BUDGET", "This verification profile cannot decode enough frames to test that minimum.")
    path = local_file(path, limits=limits)
    runner = ToolRunner(limits=limits)
    meta = probe_video(path, limits=limits, runner=runner)
    if (meta["fps_num"], meta["fps_den"]) != (30, 1):
        raise MediaError("EXPORT_RATE", "The floor contract requires a constant 30 fps export.")
    # The shared probe checks spacing and stream duration but not the first PTS.
    # Limit this second decode to the startup packets; lack of evidence fails closed.
    raw = runner.run("ffprobe", ["-v", "error", "-threads", str(limits.threads),
        "-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0",
        "-read_intervals", "%+#64", "-select_streams", "v:0", "-show_frames",
        "-show_entries", "frame=best_effort_timestamp", "-of", "json", str(path)],
        cwd=path.parent, timeout=20)
    try:
        origin = json.loads(raw)["frames"][0]["best_effort_timestamp"]
    except (ValueError, TypeError, KeyError, IndexError):
        raise MediaError("VISUAL_START_UNKNOWN", "Could not verify where visual coverage begins.") from None
    if type(origin) is not int or origin != 0:
        raise MediaError("VISUAL_START", "The first decoded visual frame must start at time zero.")
    count = meta["frame_count"]
    return {"schema": "cutline.offline.visual-floor.v1", "result": "floor_met" if count >= floor else "below_floor",
            "minimum_frames": floor, "decoded_visual_frames": count, "fps": 30,
            "shortfall_frames": max(0, floor - count), "offline_only": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("--minimum-seconds", required=True)
    args = parser.parse_args(argv)
    try:
        report = check(args.export, args.minimum_seconds)
    except (MediaError, OSError) as exc:
        report = {"result": "not_verified", "code": exc.code if isinstance(exc, MediaError) else "LOCAL_IO",
                  "offline_only": True}
    print(json.dumps(report, sort_keys=True))
    return 0 if report["result"] == "floor_met" else 2


if __name__ == "__main__":
    raise SystemExit(main())
