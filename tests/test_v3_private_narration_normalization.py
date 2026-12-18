"""Normalization policy tests: no runtime, media tools or provider requests."""
from dataclasses import replace
import unittest

from cutline.v3.media_probe import MediaError
from cutline.v3.private_narration_normalization import (
    PROFILE, Q15_UNITY, ProgrammeLevels, prepare_normalization, require_trial_levels,
)


_SOURCE = "a" * 64
_DERIVED = "b" * 64
_DECODED = "c" * 64
_SAMPLES = 48000


def level(loudness=-18_000, peak=(750, 700), *, digest=_SOURCE):
    return ProgrammeLevels(digest, _SAMPLES, loudness, peak)


def prepare(source):
    return prepare_normalization(source, pcm_sha256=_SOURCE, samples=_SAMPLES)


class PrivateNarrationNormalizationTests(unittest.TestCase):
    def assert_media_code(self, expected, action, *args, **kwargs):
        with self.assertRaises(MediaError) as context:
            action(*args, **kwargs)
        self.assertEqual(context.exception.code, expected)

    def test_unity_when_source_already_targeted_even_at_conservative_peak_limit(self):
        source = level(peak=(793, 700))
        result = prepare(source)
        self.assertEqual((result.profile, result.gain_q15, result.source), (PROFILE, Q15_UNITY, source))

    def test_attenuation_uses_loudness_and_peak_not_only_one_channel(self):
        self.assertEqual(prepare(level(-16_000)).gain_q15, 26028)
        self.assertEqual(prepare(level(peak=(800, 950))).gain_q15, 793 * Q15_UNITY // 951)
        self.assertEqual(prepare(level(peak=(950, 800))).gain_q15, 793 * Q15_UNITY // 951)

    def test_too_quiet_and_overlimit_fail_without_boost_or_clamp(self):
        self.assert_media_code("MIX_NORMALIZATION_TOO_QUIET", prepare, level(-20_000))
        self.assert_media_code("MIX_NORMALIZATION_RANGE", prepare, level(-11_000))
        self.assert_media_code("MIX_NORMALIZATION_RANGE", prepare, level(peak=(800, 1600)))

    def test_unmeasured_or_wrong_source_clock_is_not_a_candidate(self):
        self.assert_media_code("MIX_NORMALIZATION_NO_SIGNAL", prepare, level(None))
        self.assert_media_code("MIX_NORMALIZATION_NO_SIGNAL", prepare, level(peak=(0, 0)))
        self.assert_media_code("MIX_NORMALIZATION_EVIDENCE", prepare, level(digest=_DERIVED))
        self.assert_media_code("MIX_NORMALIZATION_EVIDENCE", prepare, replace(level(), samples_per_channel=_SAMPLES + 1))
        self.assert_media_code("MIX_NORMALIZATION_EVIDENCE", prepare, level(peak=(True, 600)))
        self.assert_media_code("MIX_NORMALIZATION_EVIDENCE", prepare, level(True))

    def test_each_actual_candidate_requires_fresh_measured_loudness_and_headroom(self):
        for is_aac, digest, boundary in ((False, _DERIVED, 793), (True, _DECODED, 890)):
            kw = dict(pcm_sha256=digest, samples=_SAMPLES, decoded_aac=is_aac)
            with self.subTest(aac=is_aac):
                require_trial_levels(level(-18_000, (boundary, 760), digest=digest), **kw)
                self.assert_media_code("MIX_NORMALIZATION_LEVELS", require_trial_levels,
                                       level(-18_000, (boundary, boundary + 1), digest=digest), **kw)
                self.assert_media_code("MIX_NORMALIZATION_LEVELS", require_trial_levels,
                                       level(-15_500, (760, 760), digest=digest), **kw)
                self.assert_media_code("MIX_NORMALIZATION_NO_SIGNAL", require_trial_levels,
                                       level(None, (760, 760), digest=digest), **kw)
                self.assert_media_code("MIX_NORMALIZATION_EVIDENCE", require_trial_levels,
                                       level(-18_000, (760, 760), digest=_SOURCE), **kw)
