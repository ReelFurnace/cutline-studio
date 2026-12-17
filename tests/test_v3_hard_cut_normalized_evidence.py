"""Pure malformed/forged observation controls, not native decode results."""
from dataclasses import replace
import unittest

from cutline.v3.hard_cut_commands import plan_hard_cuts
from cutline.v3.hard_cut_normalized_evidence import (NormalizedVideoObservation, SealedIntermediate,
                                                    _verify_private_long_silent_slot, verify_normalized_slot)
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

    def test_private_slot_requires_the_exact_total_frame_clock_profile(self):
        archival = "offline-vertical-private-silent-61s-hard-cut-argv-v2"
        fractional = "offline-vertical-private-silent-61s-exact-movie-argv-v3"

        def planned(total, slots, profile):
            other = self.plan.normalize[1]
            return replace(self.plan, profile=profile, mux=replace(self.plan.mux, expected_video_frames=total),
                           normalize=(self.plan.normalize[0],) + tuple(
                               replace(other, expected_video_frames=frames, output_name=f"normalized_{i:03d}.mp4")
                               for i, frames in enumerate(slots, 1)))

        def check(recipe):
            return _verify_private_long_silent_slot(recipe, 0, sealed=self.sealed, observation=self.observed)

        for recipe, stale in ((planned(1801, (419, 419, 419, 419), fractional), archival),
                              (planned(1830, (426, 426, 426, 427), archival), fractional)):
            with self.subTest(frames=recipe.mux.expected_video_frames):
                proof = check(recipe)
                self.assertEqual((proof.recipe_sha256, proof.frames), (recipe.sha256, 125))
                # An identical tool observation cannot excuse the wrong recipe,
                # wrong total or widened historical short-profile admission.
                for rejected in (replace(recipe, profile=stale),
                                 replace(recipe, mux=replace(recipe.mux,
                                     expected_video_frames=recipe.mux.expected_video_frames - 1))):
                    with self.assertRaises(MediaError) as issue:
                        check(rejected)
                    self.assertEqual(issue.exception.code, "NORMALIZED_SLOT_SCOPE")
                with self.assertRaises(MediaError) as short:
                    verify_normalized_slot(recipe, 0, sealed=self.sealed, observation=self.observed)
                self.assertEqual(short.exception.code, "NORMALIZED_SLOT_SCOPE")

        with self.assertRaises(MediaError) as unsupported:
            check(planned(1831, (426, 426, 427, 427), fractional))
        self.assertEqual(unsupported.exception.code, "NORMALIZED_SLOT_SCOPE")
