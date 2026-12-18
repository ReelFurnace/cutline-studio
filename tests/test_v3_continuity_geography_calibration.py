"""Hosted real RGB decode for the synthetic-only #91 geography calibration."""
from dataclasses import replace
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory, mkdtemp
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.continuity_geography_calibration import (
    FIXTURE_SCOPE, GeographyShot, assess_synthetic_geography, geography_binding_digest,
)
from cutline.v3.execution import TrustedScope
from cutline.v3.media_probe import ToolRunner
from cutline.v3.store import V3Store


# Authored independently of the classifier, including a changing background
# and moving visual detail. A cue is a synthetic code, not a real location.
_MARKERS = {"workshop": bytes((225, 35, 45)), "station": bytes((35, 70, 225)),
            "hidden": bytes((72, 72, 72))}


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native media tools")
class HostedSyntheticGeographyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline fixture only")))
        store = V3Store(Store(self.root / "workspace", allow_legacy_key=False), FIXTURE_SCOPE)
        self.assets = AssetStore(store)
        self.addCleanup(self.network.assert_not_called)

    def _media(self, shot_id, marker, *, angle=0, alternate=None, count=24, broken=False):
        directory = Path(mkdtemp(prefix=shot_id + "-", dir=self.root))
        path = directory / "shot.mp4"
        if broken:
            path.write_bytes(b"Not an MP4 even though retained as a negative calibration input.")
        else:
            with (directory / "authored.rgb").open("wb") as source:
                for frame in range(count):
                    bg = 90 + (frame + angle) % 37
                    raw = bytearray(bytes((bg, bg, bg)) * 32 * 32)
                    patch_color = _MARKERS[alternate if alternate is not None and 9 <= frame < 15 else marker]
                    for y in range(2, 7):
                        for x in range(2, 7):
                            at = (y * 32 + x) * 3
                            raw[at:at + 3] = patch_color
                    complement = bytes(255 - c for c in patch_color)
                    for y in range(17, 22):
                        for x in range(24, 29):
                            at = (y * 32 + x) * 3
                            raw[at:at + 3] = complement
                    anchor = (25 * 32 + 8 + (frame + angle) % 18) * 3
                    raw[anchor:anchor + 3] = bytes((250, 240, 120))
                    source.write(raw)
            ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-xerror", "-n", "-protocol_whitelist", "file",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", "32x32", "-framerate", "30",
                "-i", "authored.rgb", "-map", "0:v:0", "-an", "-c:v", "libx264rgb", "-threads:v", "1",
                "-preset", "ultrafast", "-crf", "0", "-bf", "0", "-video_track_timescale", "15360",
                "-f", "mp4", path.name], cwd=directory, timeout=15, file_limit=256 * 1024)
        # This standard asset-row shape is never accepted as proof. The
        # evaluator re-probes the exact bytes, including the broken case.
        return self.assets.ingest(path, asset_id=shot_id, kind="video", provenance="synthetic_offline",
            metadata={"width": 32, "height": 32, "fps_num": 30, "fps_den": 1, "frame_count": 24,
                      "duration_num": 4, "duration_den": 5})

    @staticmethod
    def _shot(index, location, transition, asset=None, returns_to=None):
        return GeographyShot("shot_" + str(index), "location_" + str(index), index * 24, location, transition,
            returns_to, None if asset is None else asset.revision_id, None if asset is None else asset.sha256)

    def _assess(self, shots, pin=None):
        return assess_synthetic_geography(shots, assets=self.assets, expected_binding_sha256=(
            geography_binding_digest(shots) if pin is None else pin))

    def test_same_place_declared_move_and_nonadjacent_return_in_actual_rgb(self):
        a = self._media("shot_0", "workshop")
        still_a = self._media("shot_1", "workshop", angle=6)
        b = self._media("shot_2", "station", angle=9)
        back_a = self._media("shot_3", "workshop", angle=18)
        shots = (self._shot(0, "workshop", "establish", a), self._shot(1, "workshop", "stay", still_a),
                 self._shot(2, "station", "move", b), self._shot(3, "workshop", "return", back_a, "shot_0"))
        result = self._assess(shots)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["binding_sha256"], geography_binding_digest(shots))
        self.assertEqual((result["creative_status"], result["production_qualified"], result["repair_authorized"]),
                         ("not_assessed", False, False))
        self.assertEqual([r["evidence"] for r in result["findings"]],
                         [[{"frames": [24 * i, 24 * (i + 1)], "location": shot.location}]
                          for i, shot in enumerate(shots)])
        self.assertEqual([r["footage_revision_id"] for r in result["findings"]],
                         [a.revision_id, still_a.revision_id, b.revision_id, back_a.revision_id])
        self.assertEqual(len({r["decoded_rgb_sha256"] for r in result["findings"]}), 4)
        self.assertEqual(result["findings"][-1]["returns_to"], "shot_0")

        # Exact same visible station footage is a defect only where the
        # independently pinned requirement says it should stay in the workshop.
        jump = (*shots[:2], replace(shots[2], transition="stay", location="workshop"),
                replace(shots[3], transition="stay", returns_to=None))
        failed = self._assess(jump)
        self.assertEqual(failed["status"], "fail")
        self.assertEqual((failed["findings"][2]["shot_id"], failed["findings"][2]["requirement_id"],
                          failed["findings"][2]["reason"], failed["findings"][2]["requested_interval"]),
                         ("shot_2", "location_2", "observed_location_conflicts", [48, 72]))
        self.assertEqual(failed["findings"][2]["evidence"], result["findings"][2]["evidence"])
        stale = self._assess(jump, result["binding_sha256"])
        self.assertEqual((stale["status"], stale["reason"], stale["findings"]),
                         ("inconclusive", "stale_fixture_binding", []))

    def test_missing_interior_occlusion_and_complete_unmarked_are_not_success(self):
        hidden = self._media("shot_0", "hidden")
        b = self._media("shot_1", "station")
        interrupted = self._media("shot_2", "workshop", alternate="hidden")
        visible_a = self._media("shot_2", "workshop")
        shots = (self._shot(0, "workshop", "establish", hidden), self._shot(1, "station", "move", b),
                 self._shot(2, "workshop", "return", interrupted, "shot_0"))
        observed = self._assess(shots)
        original, _, returned = observed["findings"]
        self.assertEqual(observed["status"], "inconclusive")
        self.assertEqual(original["reason"], "establishing_view_unavailable")
        self.assertRegex(original["decoded_rgb_sha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(original["evidence"], [{"frames": [0, 24], "location": None}])
        self.assertEqual(returned["reason"], "establishing_view_unavailable")
        self.assertEqual(returned["evidence"],
                         [{"frames": [48, 57], "location": "workshop"}, {"frames": [57, 63], "location": None},
                          {"frames": [63, 72], "location": "workshop"}])
        unresolved = self._assess((self._shot(0, "workshop", "establish"), shots[1],
                                   self._shot(2, "workshop", "return", visible_a, "shot_0")))
        self.assertEqual(unresolved["status"], "inconclusive")
        self.assertEqual(unresolved["findings"][0]["reason"], "footage_missing")
        self.assertIsNone(unresolved["findings"][0]["decoded_rgb_sha256"])
        self.assertEqual(unresolved["findings"][2]["reason"], "return_anchor_unresolved")

    def test_bad_clock_media_scope_and_stale_bytes_hold(self):
        a = self._media("shot_0", "workshop")
        b = self._media("shot_1", "station")
        extra = self._media("shot_1", "station", count=25)
        broken = self._media("shot_1", "station", broken=True)
        first = self._shot(0, "workshop", "establish", a)
        for unavailable in (broken, extra):
            with self.subTest(unavailable=unavailable.revision_id):
                result = self._assess((first, self._shot(1, "station", "move", unavailable)))
                self.assertEqual(result["status"], "inconclusive")
                self.assertEqual(result["findings"][1]["reason"], "complete_decode_unavailable")
                self.assertEqual(result["findings"][1]["evidence"], [])
        shots = (first, self._shot(1, "station", "move", b))
        self.assertEqual(self._assess(shots)["status"], "pass")
        foreign = AssetStore(V3Store(Store(self.root / "foreign", allow_legacy_key=False), TrustedScope("owner", "default")))
        result = assess_synthetic_geography(shots, assets=foreign, expected_binding_sha256=geography_binding_digest(shots))
        self.assertEqual((result["status"], result["reason"], result["findings"]),
                         ("inconclusive", "fixture_scope_unavailable", []))
        path = self.assets.path(b, verify=True)
        data = path.read_bytes()
        path.chmod(0o600)
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        changed = self._assess(shots)
        self.assertEqual((changed["status"], changed["findings"][1]["reason"]), ("inconclusive", "fixture_custody_changed"))
        self.assertIsNone(changed["findings"][1]["decoded_rgb_sha256"])

    def test_repair_advice_only_suggests_the_unplanned_location_change(self):
        from cutline.v3.continuity_repair_advice import SyntheticContinuityRepairReview

        a = self._shot(0, "workshop", "establish", self._media("shot_0", "workshop"))
        wrong = self._shot(1, "workshop", "stay", self._media("shot_1", "station"))
        c = self._shot(2, "workshop", "stay", self._media("shot_2", "workshop"))
        review = SyntheticContinuityRepairReview(self.assets)
        shots = (a, wrong, c)
        selected = review.select_geography(shots, expected_binding_sha256=geography_binding_digest(shots))
        advice = review.read(selected)
        self.assertEqual(advice["affected_shots"], [wrong.shot_id])
        self.assertEqual(advice["unaffected_shots"], [a.shot_id, c.shot_id])
        self.assertEqual(advice["reasons"][0]["dimension"], "location")
        self.assertEqual(advice["reasons"][0]["frames"], [[24, 48]])
