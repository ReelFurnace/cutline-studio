"""Fail-closed, zero-network media qualification for the actual runtime image.

This CLI uses no credentials, database or external provider. A missing tool is
an error, not a skipped media test. It exercises the installed binaries and
retains only a redacted JSON result on stdout.
"""
import json
from pathlib import Path
import platform
import tempfile

from .audio import synthesize_offline
from .media_probe import MediaError, ToolRunner, preflight_tools
from .render import generate_motion_fixture


def verify():
    with tempfile.TemporaryDirectory(prefix="cutline-v3-preflight-") as temporary:
        directory = Path(temporary)
        runner = ToolRunner()
        version = preflight_tools(runner, directory, synthesis=True, generator=True)
        speech = synthesize_offline("This is a local media capability check.", directory / "speech.wav", runner=runner)
        shot = {"id": "preflight", "generation": {"mode": "text_to_video", "duration_frames": 90,
            "width": 720, "height": 1280, "reference_asset_ids": []}}
        video = generate_motion_fixture(shot, directory / "motion.mp4", runner=runner)
        return {"schema_version": "cutline.media-preflight.v1", "status": "pass",
                "architecture": platform.machine(), "ffmpeg": version,
                "source_video": {key: video[key] for key in ("width", "height", "fps_num", "fps_den", "frame_count")},
                "speech": {key: speech[key] for key in ("sample_rate", "sample_count", "channels", "nonzero_samples")},
                "provider_calls": 0, "production_qualified": False}


def main():
    try:
        result = verify()
    except (MediaError, OSError, ValueError) as error:
        print(json.dumps({"schema_version": "cutline.media-preflight.v1", "status": "fail",
                          "code": getattr(error, "code", "PREFLIGHT_FAILED"), "provider_calls": 0}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
