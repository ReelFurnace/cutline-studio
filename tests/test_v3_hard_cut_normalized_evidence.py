"""Pure malformed/forged observation controls, not native decode results."""
from dataclasses import replace
import unittest

from cutline.v3.hard_cut_commands import plan_hard_cuts
from cutline.v3.hard_cut_normalized_evidence import NormalizedVideoObservation, SealedIntermediate, verify_normalized_slot
from cutline.v3.media_probe import MediaError
from test_v3_measured_render_plan import _fixture


class HardCutNormalizedEvidenceTests(unittest.TestCase):
    def setUp(self):
        edit, sizes = _fixture([(0, 125, 0), (125, 450, 0)])
        self.plan = plan_hard_cuts(edit, revision_sizes=sizes)
        self.sealed = SealedIntermediate("normalized_000.mp4", "a" * 64, 4096)
        self.observed = NormalizedVideoObservation(
            self.sealed, True, "h264", "yuv420p", (720, 1280), (1, 0, 0), (1, 1), (1, 15360),
            tuple(i * 512 for i in range(125)), 512)

    def verify(self, *, observation=None, sealed=None, ordinal=0):
        return verify_normalized_slot(self.plan, ordinal, sealed=self.sealed if sealed is None else sealed,
                                      observation=self.observed if observation is None else observation)

    def test_evidence_binds_exact_slot_bytes_and_half_open_interval(self):
        proof = self.verify()
        self.assertEqual((proof.recipe_sha256, proof.ordinal, proof.sealed), (self.plan.sha256, 0, self.sealed))
        self.assertEqual((proof.frames, proof.first_pts, proof.final_pts, proof.exclusive_end, proof.time_base),
                         (125, 0, 63488, 64000, (1, 15360)))

    def test_piecewise_timestamp_error_cannot_hide_behind_correct_count_and_endpoints(self):
        pts = self.observed.presentation_ticks
        for obs in (replace(self.observed, presentation_ticks=tuple(x + 512 for x in pts)),
                    replace(self.observed, presentation_ticks=pts[:4] + (pts[3],) + pts[5:]),
                    replace(self.observed, presentation_ticks=pts[:4] + (pts[4] + 1,) + pts[5:]),
                    replace(self.observed, last_frame_duration_ticks=1024),
                    replace(self.observed, time_base=(1, 30))):
            with self.subTest(change=obs), self.assertRaises(MediaError) as e:
                self.verify(observation=obs)
            self.assertEqual(e.exception.code, "NORMALIZED_SLOT_CLOCK")

    def test_missing_evidence_or_full_short_decode_have_distinct_hold_codes(self):
        for change, code in (
            ({"decode_complete": False}, "NORMALIZED_SLOT_UNVERIFIED"),
            ({"last_frame_duration_ticks": None}, "NORMALIZED_SLOT_UNVERIFIED"),
            ({"presentation_ticks": self.observed.presentation_ticks[:-1]}, "NORMALIZED_SLOT_COUNT"),
            ({"video_audio_other_streams": (1, 1, 0)}, "NORMALIZED_SLOT_PROFILE"),
            ({"pixel_format": "yuv444p"}, "NORMALIZED_SLOT_PROFILE"),
            ({"sample_aspect_ratio": (4, 3)}, "NORMALIZED_SLOT_PROFILE"),
        ):
            with self.subTest(change=change), self.assertRaises(MediaError) as e:
                self.verify(observation=replace(self.observed, **change))
            self.assertEqual(e.exception.code, code)

    def test_proof_cannot_cross_same_size_bytes_or_different_slots(self):
        changed = replace(self.sealed, sha256="b" * 64)
        with self.assertRaises(MediaError) as e:
            self.verify(sealed=changed)
        self.assertEqual(e.exception.code, "NORMALIZED_SLOT_BYTES")
        for kwargs in ({"ordinal": 1}, {"sealed": replace(self.sealed, size_bytes=10**12)}):
            with self.subTest(kwargs=kwargs), self.assertRaises(MediaError) as e:
                self.verify(**kwargs)
            self.assertEqual(e.exception.code, "NORMALIZED_SLOT_SCOPE")
