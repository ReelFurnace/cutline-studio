"""Bounded PCM windows and optional loudness contract. Hosted tests only."""
from dataclasses import fields, replace
import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from cutline.v3.mix_evidence import (
    _bounded_limits, _measure_loudness, _measure_native_true_peak, _measure_windows,
    _parse_true_peak, inspect_scoped_offline_mix,
)
from cutline.v3.media_probe import DEFAULT_LIMITS, MediaError, MediaLimits, ToolRunner


class MixEvidenceLimitTests(unittest.TestCase):
    def test_only_tighter_envelopes_are_accepted(self):
        self.assertIs(_bounded_limits(DEFAULT_LIMITS), DEFAULT_LIMITS)
        tighter = replace(DEFAULT_LIMITS, max_input_bytes=32_000_000, max_temporary_bytes=70_000_000,
                          max_memory_bytes=1_000_000_000, max_process_seconds=12, max_operation_seconds=20,
                          min_free_bytes=80_000_000, threads=1)
        self.assertIs(_bounded_limits(tighter), tighter)

    def test_each_resource_cannot_widen_and_fails_before_scope_or_tools(self):
        for field in fields(MediaLimits):
            name = field.name
            default = getattr(DEFAULT_LIMITS, name)
            widened = default - 1 if name == "min_free_bytes" else default + 1
            with self.subTest(name=name), self.assertRaises(MediaError) as caught:
                inspect_scoped_offline_mix("not-a-run", asset_store=None,
                                           limits=replace(DEFAULT_LIMITS, **{name: widened}))
            self.assertEqual(caught.exception.code, "MIX_EVIDENCE_LIMITS")

    def test_malformed_limits_do_not_start_measurement(self):
        for invalid in (None, {}, replace(DEFAULT_LIMITS, max_process_seconds=0),
                        replace(DEFAULT_LIMITS, threads=True), replace(DEFAULT_LIMITS, max_input_bytes=1.25)):
            with self.subTest(invalid=invalid), self.assertRaises(MediaError) as caught:
                inspect_scoped_offline_mix("not-a-run", asset_store=None, limits=invalid)
            self.assertEqual(caught.exception.code, "MIX_EVIDENCE_LIMITS")


class MixEvidenceWindowTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.wav = Path(directory.name) / "decoded.wav"

    def _pcm(self, samples, left_right):
        with wave.open(str(self.wav), "wb") as raw:
            raw.setparams((2, 2, 48_000, 0, "NONE", "not compressed"))
            raw.writeframes(b"".join(struct.pack("<hh", *left_right(i)) for i in range(samples)))

    def test_channel_peaks_ignore_aac_tail_and_allow_declared_short_guard(self):
        timeline = {"duration_frames": 5, "audio_policy": "external_narration", "audio": [
            {"id": "short", "kind": "silence", "start_frame": 0, "duration_frames": 1, "asset_revision_id": None},
            {"id": "speak", "kind": "narration", "start_frame": 1, "duration_frames": 3, "asset_revision_id": "native"},
            {"id": "close", "kind": "silence", "start_frame": 4, "duration_frames": 1, "asset_revision_id": None},
        ]}
        self._pcm(8010, lambda i: (32_767, -32_767) if i >= 8000 else ((-5300, 1800) if 1600 <= i < 6400 else (0, 0)))
        evidence = _measure_windows(self.wav, {"sample_count": 8010}, timeline, lambda: False)
        self.assertEqual(evidence["sample_peaks_s16"], [5300, 1800])
        self.assertEqual(evidence["aac_tail_samples_per_channel"], 10)
        self.assertEqual([r["status"] for r in evidence["placements"]],
                         ["not_assessed_short_interior", "signal_present_not_transcribed", "not_assessed_short_interior"])
        self.assertFalse(evidence["true_peak_measured"])

    def test_held_middle_take_is_not_relabelled_as_silence(self):
        timeline = {"duration_frames": 6, "audio_policy": "external_narration", "audio": [
            {"id": "first", "kind": "narration", "start_frame": 0, "duration_frames": 2, "asset_revision_id": "one"},
            {"id": "middle", "kind": "narration", "start_frame": 2, "duration_frames": 2, "asset_revision_id": "two"},
            {"id": "last", "kind": "narration", "start_frame": 4, "duration_frames": 2, "asset_revision_id": "three"},
        ]}
        self._pcm(9600, lambda i: (0, 0) if 3200 <= i < 6400 else (900, 400))
        with self.assertRaises(MediaError) as caught:
            _measure_windows(self.wav, {"sample_count": 9600}, timeline, lambda: False)
        self.assertEqual(caught.exception.code, "MIX_NARRATION_WINDOW_EMPTY")

    def test_one_channel_leak_in_declared_interior_is_held(self):
        timeline = {"duration_frames": 6, "audio_policy": "external_narration", "audio": [
            {"id": "spoken", "kind": "narration", "start_frame": 0, "duration_frames": 3, "asset_revision_id": "one"},
            {"id": "quiet", "kind": "silence", "start_frame": 3, "duration_frames": 3, "asset_revision_id": None},
        ]}
        self._pcm(9600, lambda i: (500, 500) if i < 4800 else ((0, 300) if i == 6700 else (0, 0)))
        with self.assertRaises(MediaError) as caught:
            _measure_windows(self.wav, {"sample_count": 9600}, timeline, lambda: False)
        self.assertEqual(caught.exception.code, "MIX_UNEXPECTED_SOUND")

    def test_silent_and_short_programs_do_not_fabricate_loudness_values(self):
        class NoMeter:
            def run(self, *args, **kwargs):
                raise AssertionError("Unassessable programs must not invoke a meter")

        for peaks, frames, status in (([0, 0], 48000, "not_assessed_digital_silence"),
                                     ([0, 42], 19000, "not_assessed_short_program")):
            with self.subTest(status=status):
                evidence = _measure_loudness(self.wav, {"program_samples_per_channel": frames, "sample_peaks_s16": peaks},
                                             NoMeter(), DEFAULT_LIMITS)
                self.assertEqual(evidence, {"status": status, "integrated_milli_lufs": None})

    def test_meter_reads_a_real_local_stereo_waveform(self):
        n = 48123  # Independent bound also exercises a partial final meter block.
        self._pcm(n, lambda i: (int(7000 * math.sin(2 * math.pi * i / 48)), 0))
        evidence = _measure_loudness(self.wav, {"program_samples_per_channel": n, "sample_peaks_s16": [7000, 0]},
                                      ToolRunner(), DEFAULT_LIMITS)
        self.assertEqual(evidence["status"], "measured")
        self.assertGreater(evidence["integrated_milli_lufs"], -25_000)
        self.assertLess(evidence["integrated_milli_lufs"], -10_000)

class NativeTruePeakEvidenceTests(unittest.TestCase):
    def test_trace_requires_every_bounded_ordered_stereo_block(self):
        first = (b"frame:0 pts:0 pts_time:0\n"
                 b"lavfi.r128.true_peaks_ch0=0.900\nlavfi.r128.true_peaks_ch1=0.200\n")
        second = (b"frame:1 pts:4800 pts_time:0.1\n"
                  b"lavfi.r128.true_peaks_ch0=1.250\nlavfi.r128.true_peaks_ch1=0.300\n")
        good = _parse_true_peak(first + second, 2, 2500)
        self.assertEqual(good["per_channel_linear_milli_full_scale"], [1250, 300])
        self.assertEqual(good["per_channel_milli_dbtp"], [1938, -10458])
        self.assertEqual(good["full_scale_status"], "above_full_scale")
        for raw in (first, second, first + first, first + second.replace(b"4800", b"4700"),
                    first + second.replace(b"1.250", b"nan"), first + second.replace(b"1.250", b"0.801"),
                    first + second + b"lavfi.r128.true_peaks_ch0=1.250\n",
                    first + second + b"\n" * 393_216):
            with self.subTest(size=len(raw)), self.assertRaises(MediaError) as caught:
                _parse_true_peak(raw, 2, 2500)
            self.assertEqual(caught.exception.code, "MIX_TRUE_PEAK_METADATA")

    def test_measurement_excludes_louder_tail_and_flushes_last_partial_block(self):
        program = 5201
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            float_samples = root / "source.f32"
            # Left goes above full scale only near the end of the program.
            # Right enters only after the exact trim and must not affect true peak.
            float_samples.write_bytes(b"".join(
                struct.pack("<ff", 1.25 if 5050 <= i < program else 0.0,
                            4.0 if i >= program else 0.0)
                for i in range(6000)))
            runner = ToolRunner()
            media = root / "source.mov"
            runner.run("ffmpeg", ["-nostdin", "-v", "error", "-xerror", "-f", "f32le",
                       "-ar", "48000", "-ac", "2", "-i", str(float_samples), "-map", "0:a:0",
                       "-c:a", "pcm_f32le", "-f", "mov", str(media)], cwd=root, timeout=15)
            evidence = _measure_native_true_peak(media, program, runner)
        self.assertEqual(evidence["program_samples_per_channel"], program)
        self.assertEqual(evidence["meter_flush_samples_per_channel"], 3 * 4800 - program)
        self.assertGreater(evidence["per_channel_linear_milli_full_scale"][0], 1200)
        self.assertEqual(evidence["per_channel_linear_milli_full_scale"][1], 0)
        self.assertGreater(evidence["per_channel_milli_dbtp"][0], 1500)
        self.assertIsNone(evidence["per_channel_milli_dbtp"][1])
        self.assertEqual(evidence["full_scale_status"], "above_full_scale")

    def test_flag_is_strict_and_does_not_take_truthy_values(self):
        for invalid in (None, 1, "false"):
            with self.assertRaises(MediaError) as caught:
                inspect_scoped_offline_mix("no-run", asset_store=None, include_true_peak=invalid)
            self.assertEqual(caught.exception.code, "MIX_EVIDENCE_OPTION")
