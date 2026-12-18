"""Hosted actual RGB fixture footage for the #91 coded character controls."""
from dataclasses import replace
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory, mkdtemp
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.continuity_character_calibration import (
    FIXTURE_SCOPE, CharacterShot, assess_synthetic_character, character_binding_digest,
)
from cutline.v3.execution import TrustedScope
from cutline.v3.media_probe import ToolRunner
from cutline.v3.store import V3Store


# Authored fixture pixels, not verdict flags or labels given to the evaluator.
_FACES = {"amber": ((224, 73, 28), (30, 190, 219)), "violet": ((177, 54, 220), (76, 202, 30)),
          "partial": ((224, 73, 28), (31, 31, 31)), "covered": ((31, 31, 31), (31, 31, 31))}
_COATS = {"green": ((24, 208, 92), (238, 54, 165)), "blue": ((28, 72, 236), (231, 178, 35))}


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native media tools")
class HostedSyntheticCharacterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        socket = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline fixture only")))
        self.addCleanup(socket.assert_not_called)
        self.assets = self._workspace("fixtures", FIXTURE_SCOPE)

    def _workspace(self, name, scope):
        return AssetStore(V3Store(Store(self.root / name, allow_legacy_key=False), scope))

    def _media(self, index, face, coat, *, occlude=None, count=24):
        shot_id = "shot_" + str(index)
        directory = Path(mkdtemp(prefix=shot_id + "-", dir=self.root))
        path = directory / "shot.mp4"

        def rect(frame, x0, y0, x1, y1, color):
            for y in range(y0, y1):
                for x in range(x0, x1):
                    pos = (32 * y + x) * 3
                    frame[pos:pos + 3] = bytes(color)

        with (directory / "character.rgb").open("wb") as source:
            for i in range(count):
                bg = 81 + (i + index * 9) % 43
                data = bytearray(bytes((bg, bg, bg)) * 32 * 32)
                rect(data, 8, 3, 24, 14, (211, 184, 151))
                rect(data, 6, 16, 26, 26, (56, 56, 68))
                code = occlude[2] if occlude is not None and occlude[0] <= i < occlude[1] else face
                for x, marker in zip((10, 17), _FACES[code], strict=True):
                    rect(data, x, 6, x + 5, 11, marker)
                for x, marker in zip((10, 17), _COATS[coat], strict=True):
                    rect(data, x, 18, x + 5, 23, marker)
                x = (i + index * 3) % 27
                rect(data, x, 28, x + 2, 30, (240, 210, 173))
                source.write(data)
        ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-xerror", "-n", "-protocol_whitelist", "file",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", "32x32", "-framerate", "30",
            "-i", "character.rgb", "-map", "0:v:0", "-an", "-c:v", "libx264rgb", "-threads:v", "1",
            "-preset", "ultrafast", "-crf", "0", "-bf", "0", "-video_track_timescale", "15360",
            "-f", "mp4", path.name], cwd=directory, timeout=15, file_limit=256 * 1024)
        return self.assets.ingest(path, asset_id=shot_id, kind="video", provenance="synthetic_offline",
            metadata={"width": 32, "height": 32, "fps_num": 30, "fps_den": 1, "frame_count": 24,
                      "duration_num": 4, "duration_den": 5})

    @staticmethod
    def _shot(index, asset, *, coat="green", entry=None):
        return CharacterShot("shot_" + str(index), "character_" + str(index), index * 24, coat,
                             entry or ("establish" if index == 0 else "match_cut"),
                             asset.revision_id if asset else None, asset.sha256 if asset else None)

    def _assess(self, shots, *, pin=None, assets=None, face="amber"):
        return assess_synthetic_character("lead", face, shots, assets=self.assets if assets is None else assets,
            expected_binding_sha256=character_binding_digest("lead", face, shots) if pin is None else pin)

    def test_constant_identity_and_declared_wardrobe_changes_against_matched_control(self):
        a = self._shot(0, self._media(0, "amber", "green"))
        b = self._shot(1, self._media(1, "amber", "blue"), coat="blue", entry="declared_wardrobe_change")
        c = self._shot(2, self._media(2, "amber", "green"), entry="declared_wardrobe_change")
        approved = self._assess((a, b, c))
        self.assertEqual((approved["status"], approved["creative_status"], approved["production_qualified"],
                          approved["repair_authorized"]), ("pass", "not_assessed", False, False))
        self.assertEqual(len({i["decoded_rgb_sha256"] for i in approved["findings"]}), 3)
        self.assertEqual(approved["findings"][1]["cut"], {"frames": [23, 24], "from_shot_id": "shot_0",
            "to_shot_id": "shot_1", "entry": "declared_wardrobe_change", "observed_identity": ["amber", "amber"],
            "observed_wardrobe": ["green", "blue"]})
        self.assertEqual(approved["findings"][2]["cut"]["frames"], [47, 48])

        # Same exact footage, one independently authored alternative intent.
        ordinary = (a, replace(b, coat="green", entry="match_cut"), replace(c, entry="match_cut"))
        control = self._assess(ordinary)
        held = control["findings"][1]["dimensions"]
        self.assertEqual((control["status"], held["coded_identity"]["status"], held["coded_wardrobe"]["status"]),
                         ("fail", "pass", "fail"))
        self.assertEqual(held["coded_wardrobe"]["evidence"], [{"observed": "blue", "frames": [24, 48]}])
        self.assertEqual(control["findings"][1]["decoded_rgb_sha256"], approved["findings"][1]["decoded_rgb_sha256"])
        stale = self._assess(ordinary, pin=approved["binding_sha256"])
        self.assertEqual((stale["status"], stale["reason"], stale["findings"]),
                         ("inconclusive", "stale_fixture_binding", []))

    def test_visible_identity_drift_does_not_misattribute_the_other_coat(self):
        a = self._shot(0, self._media(0, "amber", "green"))
        other = self._shot(1, self._media(1, "violet", "blue"))
        result = self._assess((a, other))
        item = result["findings"][1]
        self.assertEqual((result["status"], item["entity_id"], item["requirement_id"]),
                         ("fail", "lead", "character_1"))
        self.assertEqual(item["dimensions"]["coded_identity"]["evidence"], [{"observed": "violet", "frames": [24, 48]}])
        self.assertEqual(item["dimensions"]["coded_wardrobe"]["status"], "inconclusive")
        self.assertEqual(item["cut"]["observed_wardrobe"], ["green", None])

    def test_covered_face_and_bad_or_absent_anchor_do_not_pass(self):
        a = self._shot(0, self._media(0, "amber", "green"))
        b = self._shot(1, self._media(1, "amber", "green", occlude=(9, 18, "partial")))
        hidden = self._assess((a, b))
        self.assertEqual(hidden["status"], "inconclusive")
        for dimension in hidden["findings"][1]["dimensions"].values():
            self.assertEqual(dimension["status"], "inconclusive")
            self.assertEqual(dimension["evidence"][1], {"observed": None, "frames": [33, 42]})
        c = self._shot(1, self._media(1, "amber", "green"))
        absent = self._assess((self._shot(0, None), c))
        self.assertEqual(absent["status"], "inconclusive")
        self.assertEqual(absent["findings"][1]["dimensions"]["coded_identity"]["reason"], "cut_anchor_unresolved")
        wrong_clock = self._assess((a, self._shot(1, self._media(1, "amber", "green", count=23))))
        self.assertEqual(wrong_clock["findings"][1]["dimensions"]["coded_identity"]["reason"],
                         "complete_decode_unavailable")
        self.assertIsNone(wrong_clock["findings"][1]["decoded_rgb_sha256"])
        other_scope = self._workspace("not_fixture", TrustedScope("not_character_fixture", "default"))
        unavailable = self._assess((a, c), assets=other_scope)
        self.assertEqual((unavailable["status"], unavailable["reason"], unavailable["findings"]),
                         ("inconclusive", "fixture_scope_unavailable", []))

    def test_changed_revision_or_source_bytes_never_get_prior_pass(self):
        a = self._shot(0, self._media(0, "amber", "green"))
        initial = self._media(1, "amber", "green")
        b = self._shot(1, initial)
        clean = self._assess((a, b))
        self.assertEqual(clean["status"], "pass")
        changed = self._shot(1, self._media(1, "violet", "green"))
        stale = self._assess((a, changed), pin=clean["binding_sha256"])
        self.assertEqual(stale["reason"], "stale_fixture_binding")
        path = self.assets.path(initial, verify=True)
        with path.open("r+b") as data:
            byte = data.read(1)
            self.assertTrue(byte)
            data.seek(0)
            data.write(bytes((byte[0] ^ 0xff,)))
        damaged = self._assess((a, b), pin=clean["binding_sha256"])
        self.assertEqual(damaged["status"], "inconclusive")
        self.assertEqual(damaged["findings"][1]["dimensions"]["coded_identity"]["reason"], "fixture_custody_changed")
        self.assertEqual(damaged["findings"][1]["dimensions"]["coded_identity"]["evidence"], [])

    def test_repair_advice_expires_on_edit_reselection_and_changed_bytes(self):
        from cutline.v3.continuity_repair_advice import SyntheticContinuityRepairReview

        first = self._shot(0, self._media(0, "amber", "green"))
        alternate = self._media(1, "violet", "blue")
        bad = self._shot(1, alternate)
        historical = (first, bad)
        review = SyntheticContinuityRepairReview(self.assets)

        def select(shots):
            return review.select_character("lead", "amber", shots,
                expected_binding_sha256=character_binding_digest("lead", "amber", shots))

        old = select(historical)
        advice = review.read(old)
        self.assertEqual((advice["status"], advice["affected_shots"], advice["review_shots"],
                          advice["unaffected_shots"]), ("fail", ["shot_1"], ["shot_1"], ["shot_0"]))
        self.assertEqual(advice["reasons"][0]["frames"], [[24, 48]])
        self.assertEqual(advice["reasons"][0]["footage_sha256"], alternate.sha256)
        self.assertEqual(advice["reasons"][0]["requirement_id"], "character_1")
        self.assertFalse(advice["repair_authorized"])
        self.assertFalse(advice["provider_dispatch_authorized"])
        advice["affected_shots"].append("unrelated")
        self.assertEqual(review.read(old)["affected_shots"], ["shot_1"])

        # New footage selects a new binding; re-opening the original is an
        # ABA selection, even though the binding and assessor hashes match.
        fixed = (first, self._shot(1, self._media(1, "amber", "green")))
        fresh = select(fixed)
        self.assertEqual(review.read(old)["status"], "stale")
        self.assertEqual(review.read(fresh)["status"], "pass")
        aba = select(historical)
        self.assertEqual((aba.binding_sha256, aba.report_sha256), (old.binding_sha256, old.report_sha256))
        self.assertNotEqual(aba.selection_id, old.selection_id)
        self.assertEqual(review.read(old)["affected_shots"], [])
        self.assertEqual(review.read(aba)["affected_shots"], ["shot_1"])
        self.assertEqual(SyntheticContinuityRepairReview(self.assets).read(aba)["status"], "stale")

        path = self.assets.path(alternate, verify=True)
        with path.open("r+b") as target:
            byte = target.read(1)
            target.seek(0)
            target.write(bytes((byte[0] ^ 0xff,)))
        damaged = review.read(aba)
        self.assertEqual((damaged["status"], damaged["reason"], damaged["affected_shots"]),
                         ("stale", "fixture_custody_changed", []))
        review.clear()
        self.assertEqual(review.read(aba)["reason"], "selection_changed")

    def test_undecodable_selected_footage_is_still_bound_to_advice(self):
        from cutline.v3.continuity_repair_advice import SyntheticContinuityRepairReview

        a = self._shot(0, self._media(0, "amber", "green"))
        wrong_clock = self._media(1, "amber", "green", count=23)
        shots = (a, self._shot(1, wrong_clock))
        expected = character_binding_digest("lead", "amber", shots)
        review = SyntheticContinuityRepairReview(self.assets)
        self.assertIsNone(review.select_character("lead", "amber", shots, expected_binding_sha256="0" * 64))
        other = SyntheticContinuityRepairReview(self._workspace("ordinary", TrustedScope("owner", "default")))
        self.assertIsNone(other.select_character("lead", "amber", shots, expected_binding_sha256=expected))

        pin = review.select_character("lead", "amber", shots, expected_binding_sha256=expected)
        advice = review.read(pin)
        self.assertEqual((advice["status"], advice["affected_shots"], advice["review_shots"]),
                         ("inconclusive", [], ["shot_1"]))
        self.assertTrue(any(x["reason"] == "complete_decode_unavailable" for x in advice["manual_review"]))

        path = self.assets.path(wrong_clock, verify=True)
        with path.open("r+b") as target:
            byte = target.read(1)
            target.seek(0)
            target.write(bytes((byte[0] ^ 0xff,)))
        self.assertEqual(review.read(pin)["reason"], "fixture_custody_changed")
        with path.open("r+b") as target:
            target.write(byte)
        self.assertEqual(review.read(pin)["reason"], "selection_changed")
        fresh = review.select_character("lead", "amber", shots, expected_binding_sha256=expected)
        self.assertNotEqual(fresh.selection_id, pin.selection_id)
        self.assertEqual(review.read(fresh)["status"], "inconclusive")
