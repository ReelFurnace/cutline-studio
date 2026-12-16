"""Offline visual-duration acceptance; fixtures are synthetic motion, not provider output."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from cutline.v3.media_probe import DEFAULT_LIMITS, MediaError
from tools.v3_export_floor import check, minimum_frames


ROOT = Path(__file__).resolve().parents[1]


class FloorIntent(unittest.TestCase):
    def test_quantization_is_conservative(self):
        for raw, expected in (("0.000000001", 1), ("60", 1800), ("61", 1830),
                              ("61.000000001", 1831), ("61.033333333", 1831), ("61.033333334", 1832)):
            with self.subTest(raw=raw):
                self.assertEqual(minimum_frames(raw), expected)

    def test_reject_non_positive_non_decimal_and_malformed_input(self):
        for raw in ("0", "0.000", "-1", " 1", "1e2", "NaN", ".2", "1/2", "9"*2000, True):
            with self.subTest(raw=str(raw)[:20]), self.assertRaises(MediaError) as err:
                minimum_frames(raw)
            self.assertEqual(err.exception.code, "MINIMUM_FORMAT")

    def test_resource_hold_before_opening_the_media(self):
        with self.assertRaises(MediaError) as err:
            check(Path("/no-file-required"), str(DEFAULT_LIMITS.max_frames // 30 + 1))
        self.assertEqual(err.exception.code, "FRAME_BUDGET")
        self.assertEqual(DEFAULT_LIMITS.max_duration_seconds, 60)


@unittest.skipUnless(all(shutil.which(x) for x in ("ffmpeg", "ffprobe", "prlimit")), "needs local media tools")
class ExportFloorCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        cls.visual = cls.folder / "tiny-motion.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=32x48:rate=30", "-frames:v", "1830", "-c:v", "libx264",
                        "-threads", "1", "-preset", "ultrafast", str(cls.visual)], check=True, timeout=30)
        cls.digest = hashlib.sha256(cls.visual.read_bytes()).digest()

    def run_check(self, path, floor):
        p = subprocess.run([sys.executable, str(ROOT/"tools"/"v3_export_floor.py"), str(path),
                            "--minimum-seconds", floor], capture_output=True, check=False, timeout=30)
        self.assertEqual(p.stderr, b"")
        return p.returncode, json.loads(p.stdout)

    def test_natural_overrun_and_exact_floor_and_one_frame_short(self):
        for floor, required, passed in (("45", 1350, True), ("61", 1830, True), ("61.000000001", 1831, False)):
            with self.subTest(floor=floor):
                status, report = self.run_check(self.visual, floor)
                self.assertEqual((status, report["result"]), (0, "floor_met") if passed else (2, "below_floor"))
                self.assertEqual((report["minimum_frames"], report["decoded_visual_frames"],
                                  report["shortfall_frames"]), (required, 1830, 0 if passed else 1))
        self.assertEqual(hashlib.sha256(self.visual.read_bytes()).digest(), self.digest)

    def test_audio_tail_cannot_satisfy_short_visual_floor(self):
        target = self.folder/"audio-tail.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-t", "1", "-i", str(self.visual),
                        "-f", "lavfi", "-i", "sine=duration=2", "-map", "0:v", "-map", "1:a",
                        "-c:v", "copy", "-c:a", "aac", str(target)], check=True, timeout=30)
        status, report = self.run_check(target, "2")
        self.assertEqual((status, report["result"], report["shortfall_frames"]), (2, "below_floor", 30))

    def test_displaced_visual_origin_is_not_continuous_coverage(self):
        target = self.folder/"delayed.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(self.visual), "-t", "1",
                        "-c:v", "copy", "-output_ts_offset", "1", str(target)], check=True, timeout=30)
        status, report = self.run_check(target, "1")
        self.assertEqual((status, report["result"], report["code"]), (2, "not_verified", "VISUAL_START"))
