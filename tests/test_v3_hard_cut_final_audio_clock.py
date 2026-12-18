"""Numeric #87 ffprobe/PCM examples; no native media is invoked by these tests."""
from dataclasses import replace
import hashlib
import json
import struct
import unittest

from cutline.v3.hard_cut_final_audio_clock import observe_private_decoded_audio_clock
from cutline.v3.hard_cut_normalized_evidence import SealedIntermediate
from cutline.v3.media_probe import MediaError


def _frame(pts, samples):
    return {"media_type": "audio", "stream_index": 1, "pts": pts, "nb_samples": samples}


def _document(*frames):
    return {"streams": [{"index": 1, "codec_type": "audio", "codec_name": "aac",
                         "time_base": "1/48000", "sample_rate": "48000", "channels": 2}],
            "frames": list(frames)}


def _encode(value):
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


class PrivateDecodedAudioClockTests(unittest.TestCase):
    def setUp(self):
        self.document = _document(_frame(0, 1024), _frame("1024", 328))
        self.raw = struct.pack("<hh", 31, -32_768) * 1352
        self.seal = SealedIntermediate("verified.pcm", hashlib.sha256(self.raw).hexdigest(), len(self.raw))

    def observe(self, document=None, *, probe=None, raw=None, seal=None, probe_limit=4096, pcm_limit=8192):
        exact = _encode(self.document if document is None else document) if probe is None else probe
        return observe_private_decoded_audio_clock(exact, self.raw if raw is None else raw,
                   sealed_pcm=self.seal if seal is None else seal, probe_limit_bytes=probe_limit,
                   pcm_limit_bytes=pcm_limit)

    def assert_code(self, code, *args, **kwargs):
        with self.assertRaises(MediaError) as rejected:
            self.observe(*args, **kwargs)
        self.assertEqual(rejected.exception.code, code)

    def test_post_edit_list_integer_pts_cover_exact_raw_extent_and_decode_peak(self):
        actual = self.observe()
        self.assertEqual((actual.audio_codec, actual.audio_rate, actual.audio_channels), ("aac", 48_000, 2))
        self.assertEqual((actual.audio_first_sample, actual.audio_clock, actual.audio_samples), (0, "continuous", 1352))
        self.assertEqual(actual.decoded_pcm_sha256, self.seal.sha256)
        self.assertEqual(actual.decoded_peak, 32_768)  # Measure clipping; don't decide its policy here.

    def test_priming_offset_gap_and_overlap_are_not_rewritten_as_zero_origin(self):
        for first, second in ((-1024, 0), (32, 1056), (0, 1025), (0, 1023), (0, 0)):
            with self.subTest(first=first, second=second):
                actual = self.observe(_document(_frame(first, 1024), _frame(second, 328)))
                self.assertEqual((actual.audio_first_sample, actual.audio_clock), (first, "discontinuous"))
                self.assertEqual(actual.audio_samples, 1352)

    def test_absent_or_contradictory_real_pts_never_fall_back_to_best_effort(self):
        for first in ({"media_type": "audio", "stream_index": 1, "best_effort_timestamp": 0, "nb_samples": 1024},
                      {**_frame(0, 1024), "best_effort_timestamp": 1},
                      _frame(" 0", 1024), _frame("N/A", 1024), _frame(True, 1024),
                      _frame(0.0, 1024), _frame(0, 0), _frame(0, 1025),
                      {**_frame(0, 1024), "stream_index": 0}):
            with self.subTest(first=first):
                self.assert_code("FINAL_AUDIO_CLOCK_UNAVAILABLE", _document(first, _frame(1024, 328)))
        actual = self.observe(_document({**_frame(0, 1024), "best_effort_timestamp": "0"}, _frame(1024, 328)))
        self.assertEqual(actual.audio_clock, "continuous")

    def test_probe_requires_one_selected_reliable_bounded_audio_stream(self):
        self.assert_code("FINAL_AUDIO_CLOCK_UNAVAILABLE", _document())
        wrappers = dict(self.document, programs=[], stream_groups=[])
        self.assertEqual(self.observe(wrappers).audio_clock, "continuous")
        self.assert_code("FINAL_AUDIO_CLOCK_UNAVAILABLE", dict(wrappers, programs=[{}]))
        two = _document(_frame(0, 1024))
        two["streams"].append(dict(two["streams"][0], index=2))
        self.assert_code("FINAL_AUDIO_CLOCK_UNAVAILABLE", two)
        wrong_clock = _document(_frame(0, 1024))
        wrong_clock["streams"][0]["time_base"] = "1/1000"
        self.assert_code("FINAL_AUDIO_CLOCK_PROFILE", wrong_clock)
        dup = _encode(self.document).replace(b'"pts":0', b'"pts":1,"pts":0')
        self.assert_code("FINAL_AUDIO_CLOCK_UNAVAILABLE", probe=dup)
        self.assert_code("FINAL_AUDIO_CLOCK_UNAVAILABLE", probe=b"\xff")
        self.assert_code("FINAL_AUDIO_CLOCK_SIZE", probe_limit=len(_encode(self.document)) - 1)
        self.assert_code("FINAL_AUDIO_CLOCK_SIZE", probe_limit=1_048_577)
        self.assert_code("FINAL_AUDIO_CLOCK_UNAVAILABLE", _document(*([_frame(0, 1)] * 4097)),
                         probe_limit=1_048_576)

    def test_even_same_size_substitution_and_count_disagreement_are_held(self):
        changed = self.raw[:-1] + bytes([self.raw[-1] ^ 1])
        self.assert_code("FINAL_AUDIO_PCM_BINDING", raw=changed)
        self.assert_code("FINAL_AUDIO_PCM_BINDING", seal=replace(self.seal, alias="different.pcm"))
        self.assert_code("FINAL_AUDIO_PCM_BINDING", seal=replace(self.seal, size_bytes=len(self.raw) + 4))
        missing = self.raw[:-4]
        self.assert_code("FINAL_AUDIO_PCM_COUNT", raw=missing,
                         seal=SealedIntermediate("verified.pcm", hashlib.sha256(missing).hexdigest(), len(missing)))
        self.assert_code("FINAL_AUDIO_PCM_UNAVAILABLE", raw=self.raw[:-1])
        self.assert_code("FINAL_AUDIO_PCM_UNAVAILABLE", pcm_limit=len(self.raw) - 1)

    def test_malformed_alias_cannot_trigger_caller_equality(self):
        class AliasTrap(str):
            def __eq__(self, other):
                raise AssertionError("an untyped alias cannot participate in equality")

            def __ne__(self, other):
                raise AssertionError("an untyped alias cannot participate in inequality")

        self.assert_code("FINAL_AUDIO_PCM_BINDING",
                         seal=replace(self.seal, alias=AliasTrap("verified.pcm")))

    def test_exact_zero_pcm_peak_is_observation_not_a_waveform_verdict(self):
        zero = bytes(len(self.raw))
        actual = self.observe(raw=zero,
                              seal=SealedIntermediate("verified.pcm", hashlib.sha256(zero).hexdigest(), len(zero)))
        self.assertEqual((actual.audio_clock, actual.decoded_peak), ("continuous", 0))
        self.assertFalse(hasattr(actual, "waveform_proof"))
