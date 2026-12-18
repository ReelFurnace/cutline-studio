"""Hosted RGB proof for the fixed synthetic #91 prop-custody profile."""
from dataclasses import replace
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory, mkdtemp
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.continuity_prop_calibration import (
    FIXTURE_SCOPE, PropShot, assess_synthetic_prop, prop_binding_digest,
)
from cutline.v3.execution import TrustedScope
from cutline.v3.media_probe import ToolRunner
from cutline.v3.store import V3Store


# Authored witness frames, not metadata labels fed to the assessor. Every
# case moves visual detail even when the prop custody deliberately stays put.
_PALETTES = {
    "left": (bytes((224, 32, 52)), bytes((28, 66, 230))),
    "right": (bytes((30, 230, 65)), bytes((242, 206, 30))),
    "not_held": (bytes((30, 230, 65)), bytes((28, 66, 230))),
    "occluded_left": (bytes((61, 61, 61)), bytes((28, 66, 230))),
    "both": (bytes((224, 32, 52)), bytes((242, 206, 30))),
}


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native media tools")
class HostedSyntheticPropTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline fixture only")))
        workspace = Store(self.root / "workspace", allow_legacy_key=False)
        self.assets = AssetStore(V3Store(workspace, FIXTURE_SCOPE))
        self.addCleanup(self.network.assert_not_called)

    def _media(self, index, state, *, middle=None, count=24):
        shot_id = "shot_" + str(index)
        directory = Path(mkdtemp(prefix=shot_id + "-", dir=self.root))
        path = directory / "shot.mp4"
        with (directory / "prop.rgb").open("wb") as source:
            for frame in range(count):
                bg = 86 + (frame + index * 7) % 37
                data = bytearray(bytes((bg, bg, bg)) * 32 * 32)
                variant = middle[2] if middle is not None and middle[0] <= frame < middle[1] else state
                left, right = _PALETTES[variant]
                for x0, marker in ((5, left), (22, right)):
                    for y in range(12, 17):
                        for x in range(x0, x0 + 5):
                            pos = (y * 32 + x) * 3
                            data[pos:pos + 3] = marker
                moving = (23 * 32 + 3 + (frame + index * 7) % 25) * 3
                data[moving:moving + 3] = bytes((232, 200, 140))
                source.write(data)
        ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-xerror", "-n", "-protocol_whitelist", "file",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", "32x32", "-framerate", "30",
            "-i", "prop.rgb", "-map", "0:v:0", "-an", "-c:v", "libx264rgb", "-threads:v", "1",
            "-preset", "ultrafast", "-crf", "0", "-bf", "0", "-video_track_timescale", "15360",
            "-f", "mp4", path.name], cwd=directory, timeout=15, file_limit=256 * 1024)
        return self.assets.ingest(path, asset_id=shot_id, kind="video", provenance="synthetic_offline",
            metadata={"width": 32, "height": 32, "fps_num": 30, "fps_den": 1, "frame_count": 24,
                      "duration_num": 4, "duration_den": 5})

    @staticmethod
    def _shot(index, asset, *, custody="left", final=None, entry=None, transfer=None):
        return PropShot("shot_" + str(index), "custody_" + str(index), index * 24,
                        entry or ("establish" if index == 0 else "match_cut"),
                        custody, final or custody, transfer,
                        asset.revision_id if asset else None, asset.sha256 if asset else None)

    def _assess(self, shots, *, pin=None, assets=None):
        return assess_synthetic_prop("case", shots, assets=self.assets if assets is None else assets,
                                    expected_binding_sha256=prop_binding_digest("case", shots) if pin is None else pin)

    def test_continuity_visible_transfer_and_declared_offscreen_change(self):
        shots = (self._shot(0, self._media(0, "left")),
                 self._shot(1, self._media(1, "left", middle=(10, 24, "right")), final="right", transfer=10),
                 self._shot(2, self._media(2, "right"), custody="right"),
                 self._shot(3, self._media(3, "left"), entry="declared_offscreen"))
        passed = self._assess(shots)
        self.assertEqual((passed["status"], passed["creative_status"], passed["production_qualified"],
                          passed["repair_authorized"]), ("pass", "not_assessed", False, False))
        transfer = passed["findings"][1]
        self.assertEqual(transfer["evidence"], [{"custody": "left", "frames": [24, 34]},
                                                {"custody": "right", "frames": [34, 48]}])
        self.assertEqual(passed["findings"][2]["cut"],
                         {"from_shot_id": "shot_1", "to_shot_id": "shot_2", "frames": [47, 48],
                          "observed_custody": ["right", "right"]})
        self.assertIsNone(passed["findings"][3]["cut"])
        self.assertEqual(len({item["decoded_rgb_sha256"] for item in passed["findings"]}), 4)
        stale = self._assess((shots[0], replace(shots[1], transfer_frame=11), *shots[2:]),
                             pin=passed["binding_sha256"])
        self.assertEqual((stale["status"], stale["reason"], stale["findings"]),
                         ("inconclusive", "stale_fixture_binding", []))

    def test_impossible_handoff_and_visibly_missing_prop_are_different_failures(self):
        a = self._shot(0, self._media(0, "left"))
        wrong = self._shot(1, self._media(1, "right"))
        failed = self._assess((a, wrong))
        item = failed["findings"][1]
        self.assertEqual((failed["status"], item["reason"], item["prop_id"], item["requirement_id"]),
                         ("fail", "undeclared_cross_cut_handoff", "case", "custody_1"))
        self.assertEqual(item["cut"]["observed_custody"], ["left", "right"])
        self.assertEqual(item["conflicting_intervals"], [{"custody": "right", "frames": [24, 48]}])
        absent = self._shot(1, self._media(1, "left", middle=(8, 15, "not_held")))
        failed = self._assess((a, absent))
        self.assertEqual((failed["status"], failed["findings"][1]["reason"]), ("fail", "required_prop_not_held"))
        self.assertEqual(failed["findings"][1]["conflicting_intervals"],
                         [{"custody": "not_held", "frames": [32, 39]}])

    def test_occlusion_dual_custody_and_missing_anchor_remain_inconclusive(self):
        a = self._shot(0, self._media(0, "left"))
        for ambiguous in ("occluded_left", "both"):
            with self.subTest(ambiguous=ambiguous):
                b = self._shot(1, self._media(1, "left", middle=(5, 11, ambiguous)))
                result = self._assess((a, b))
                row = result["findings"][1]
                self.assertEqual((result["status"], row["reason"], row["conflicting_intervals"]),
                                 ("inconclusive", "complete_custody_view_unavailable", []))
                self.assertEqual(row["evidence"][1], {"custody": None, "frames": [29, 35]})
        result = self._assess((self._shot(0, None), self._shot(1, self._media(1, "left"))))
        self.assertEqual([row["reason"] for row in result["findings"]], ["footage_missing", "cut_anchor_unresolved"])
        self.assertEqual(result["findings"][1]["cut"]["observed_custody"], [None, "left"])

    def test_nonmatching_native_clock_wrong_scope_and_revision_tamper_hold(self):
        a = self._shot(0, self._media(0, "left"))
        extra = self._shot(1, self._media(1, "left", count=25))
        result = self._assess((a, extra))
        self.assertEqual((result["status"], result["findings"][1]["reason"]),
                         ("inconclusive", "complete_decode_unavailable"))
        original = self._media(1, "left")
        b = self._shot(1, original)
        foreign = AssetStore(V3Store(Store(self.root / "foreign", allow_legacy_key=False),
                                     TrustedScope("owner", "default")))
        unavailable = self._assess((a, b), assets=foreign)
        self.assertEqual((unavailable["status"], unavailable["reason"], unavailable["findings"]),
                         ("inconclusive", "fixture_scope_unavailable", []))
        invalid = replace(b, initial_custody="right", final_custody="right")
        with self.assertRaises(ValueError):
            prop_binding_digest("case", (a, invalid))
        path = self.assets.path(original, verify=True)
        data = path.read_bytes()
        path.chmod(0o600)
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        tampered = self._assess((a, b))
        row = tampered["findings"][1]
        self.assertEqual((tampered["status"], row["reason"], row["decoded_rgb_sha256"], row["evidence"]),
                         ("inconclusive", "fixture_custody_changed", None, []))

    def test_repair_advice_distinguishes_custody_conflict_from_occlusion(self):
        from cutline.v3.continuity_repair_advice import SyntheticContinuityRepairReview

        starts_left = self._shot(0, self._media(0, "left"))
        wrong_hand = self._shot(1, self._media(1, "right"))
        review = SyntheticContinuityRepairReview(self.assets)

        def select(shots):
            return review.select_prop("key", shots, expected_binding_sha256=prop_binding_digest("key", shots))

        conflict = review.read(select((starts_left, wrong_hand)))
        self.assertEqual(conflict["affected_shots"], ["shot_1"])
        self.assertEqual(conflict["unaffected_shots"], ["shot_0"])
        self.assertEqual(conflict["reasons"][0]["reason"], "undeclared_cross_cut_handoff")
        self.assertEqual(conflict["reasons"][0]["frames"], [[24, 48]])

        # Existing fixture contract treats a missing shot as unresolved, not
        # a custody violation. The unknown shot does not enter the repair set.
        hidden = review.read(select((starts_left, self._shot(1, None))))
        self.assertEqual(hidden["status"], "inconclusive")
        self.assertEqual(hidden["affected_shots"], [])
        self.assertEqual(hidden["review_shots"], ["shot_1"])
