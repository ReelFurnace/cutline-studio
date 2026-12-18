"""Private synthetic waveform checks; native transcodes run only in hosted CI."""
from dataclasses import replace
from hashlib import sha256
import math
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cutline.v3.audio import synthesize_offline
from cutline.v3.hard_cut_final_audio_clock import (
    PrivateDecodedAudioClock, observe_private_decoded_audio_clock,
)
from cutline.v3.hard_cut_final_waveform import observe_private_waveform
from cutline.v3.hard_cut_native_audio_observer import _PCM_NAME, _audio_probe_args
from cutline.v3.hard_cut_native_waveform import _collect_retained_waveform
from cutline.v3.hard_cut_normalized_evidence import SealedIntermediate
from cutline.v3.media_probe import DEFAULT_LIMITS, MediaError, ToolRunner
from cutline.v3.offline_pcm_assembly import AssembledFixturePCM


def _clock(raw):
    # Narrow arithmetic fixture; the hosted fixtures below obtain the
    # independent clock from actual decoded FFprobe frame rows.
    peak = max(abs(v) for (v,) in struct.iter_unpack("<h", raw))
    return PrivateDecodedAudioClock("aac", 48_000, 2, 0, "continuous", len(raw) // 4,
                                    sha256(raw).hexdigest(), peak)


def _observe(reference, heard, *, policy="external_narration", clock=None, live=lambda: None, pin=None):
    return observe_private_waveform(reference, heard, reference_pcm_sha256=pin or sha256(reference).hexdigest(),
        audio_clock=clock or _clock(heard), planned_samples=len(reference) // 4, policy=policy, live=live)


def _tone(samples, *, frequency=440, volume=4500, silent_right=False):
    pairs = ((round(volume * math.sin(2 * math.pi * frequency * i / 48_000)),
              0 if silent_right else round(volume * math.sin(2 * math.pi * frequency * i / 48_000)))
             for i in range(samples))
    return b"".join(struct.pack("<hh", left, right) for left, right in pairs)


class PrivateWaveformWindowTests(unittest.TestCase):
    def test_same_energy_does_not_hide_wrong_timing_or_channel(self):
        planned = _tone(9600) + bytes(960 * 4)
        matched = _observe(planned, planned + bytes(4 * 47))
        self.assertEqual(matched.outcome, "pinned_waveform_verified")
        self.assertEqual((matched.checked_windows, matched.active_windows), (11, 10))
        delayed = bytes(4 * 132) + planned[:-4 * 132]
        wrong_right = _tone(9600, silent_right=True) + bytes(960 * 4)
        wrong_frequency = _tone(9600, frequency=640) + bytes(960 * 4)
        for changed in (delayed, wrong_right, wrong_frequency):
            with self.subTest(digest=sha256(changed).hexdigest()):
                self.assertEqual(len(changed), len(planned))
                self.assertEqual(_observe(planned, changed).outcome, "mismatch")

    def test_declared_silence_and_uninformative_speech_are_distinct(self):
        quiet = bytes(960 * 4 * 10)
        self.assertEqual(_observe(quiet, quiet, policy="fully_silent").outcome, "declared_silence_verified")
        self.assertEqual(_observe(quiet, quiet).outcome, "inconclusive")
        contaminated_tail = quiet + struct.pack("<hh", 0, 1)
        self.assertEqual(_observe(quiet, contaminated_tail, policy="fully_silent").reason, "unexpected_audio")
        with self.assertRaises(MediaError) as error:
            _observe(contaminated_tail, contaminated_tail, policy="fully_silent")
        self.assertEqual(error.exception.code, "FINAL_WAVEFORM_INPUT")

    def test_strict_clock_hash_peak_and_cancellation_fail_closed(self):
        planned = _tone(9600)
        fixed = _clock(planned)
        for clock, pin in ((replace(fixed, audio_first_sample=1), None),
                           (replace(fixed, decoded_peak=fixed.decoded_peak + 1), None),
                           (replace(fixed, audio_samples=9599), None),
                           (fixed, "0" * 64)):
            with self.subTest(clock=clock, pin=pin), self.assertRaises(MediaError) as error:
                _observe(planned, planned, clock=clock, pin=pin)
            self.assertEqual(error.exception.code, "FINAL_WAVEFORM_INPUT")
        calls = 0

        def cancelled():
            nonlocal calls
            calls += 1
            if calls == 5:
                raise MediaError("MEDIA_CANCELLED", "This disposable check was cancelled.")

        with self.assertRaises(MediaError) as error:
            _observe(planned, planned, live=cancelled)
        self.assertEqual(error.exception.code, "MEDIA_CANCELLED")


class PrivateOwnedWaveformAdapterTests(unittest.TestCase):
    def test_matching_clock_and_sealed_wrong_content_cannot_return_waveform_facts(self):
        reference = _tone(9600)
        equal_extent_wrong_sound = _tone(9600, frequency=640)
        extent = len(reference)
        mix_hash = sha256(reference).hexdigest()
        with TemporaryDirectory() as work:
            root = Path(work)
            pcm = root / _PCM_NAME
            pcm.write_bytes(equal_extent_wrong_sound)
            attempt = SimpleNamespace(cwd=root, runner=ToolRunner(),
                recipe=SimpleNamespace(media_limits=DEFAULT_LIMITS, planned_audio_samples=9600,
                                       verification_pcm_limit_bytes=extent + 4096))
            report = SimpleNamespace(mixed_pcm_sha256=mix_hash, audio_program_samples_per_channel=9600,
                                     decoded_audio_samples_per_channel=9600)
            planned = AssembledFixturePCM(reference, mix_hash, "a" * 64, 9600)
            heard_clock = _clock(equal_extent_wrong_sound)
            strict_pcm = SealedIntermediate(_PCM_NAME, heard_clock.decoded_pcm_sha256, extent)
            with self.assertRaises(MediaError) as wrong_wave:
                _collect_retained_waveform(attempt, report, strict_pcm, heard_clock, planned,
                                           policy="external_narration")
            self.assertEqual(wrong_wave.exception.code, "FINAL_WAVEFORM_HELD")

            # A replacement after the PCM/clock were sealed can have precisely
            # the same extent, but cannot satisfy the independently read hash.
            pcm.write_bytes(reference)
            with self.assertRaises(MediaError) as changed:
                _collect_retained_waveform(attempt, report, strict_pcm, heard_clock, planned,
                                           policy="external_narration")
            self.assertEqual(changed.exception.code, "FINAL_WAVEFORM_INPUT")


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "private native waveform cases require hosted media tools")
class PrivateNativeWaveformHosted(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline waveform only")))
        self.runner = ToolRunner()

    def roundtrip(self, raw, label):
        (self.directory / (label + ".s16")).write_bytes(raw)
        candidate = label + ".m4a"
        opts = ["-nostdin", "-v", "error", "-n", "-threads", "1", "-protocol_whitelist", "file"]
        extent = len(raw) + 4 * 1024
        self.runner.run("ffmpeg", [*opts, "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", label + ".s16",
                        "-map", "0:a:0", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", candidate],
                        cwd=self.directory, timeout=15, file_limit=extent)
        self.runner.run("ffmpeg", [*opts, "-xerror", "-err_detect", "explode", "-f", "mov",
                        "-enable_drefs", "0", "-use_absolute_path", "0", "-i", candidate,
                        "-map", "0:a:0", "-c:a", "pcm_s16le", "-f", "s16le", "verified.pcm"],
                        cwd=self.directory, timeout=15, file_limit=extent)
        path = self.directory / "verified.pcm"
        heard = path.read_bytes()
        path.unlink()
        native = self.runner.run("ffprobe", _audio_probe_args(candidate, 1), cwd=self.directory,
                                 timeout=15, output_limit=1_048_576)
        clock = observe_private_decoded_audio_clock(native, heard,
            sealed_pcm=SealedIntermediate("verified.pcm", sha256(heard).hexdigest(), len(heard)),
            probe_limit_bytes=1_048_576, pcm_limit_bytes=extent)
        return heard, clock

    def test_real_flite_aac_accepts_source_and_rejects_missing_late_speech_or_added_tone(self):
        path = self.directory / "source.wav"
        synthesize_offline("The light passes through the prism. The blue band stays visible at the end.",
                           path, runner=self.runner)
        self.runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-threads", "1",
            "-protocol_whitelist", "file", "-f", "wav", "-i", path.name, "-af", "volume=0.75",
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", "-f", "s16le", "source.s16"],
            cwd=self.directory, timeout=15, file_limit=3_840_000)
        spoken = (self.directory / "source.s16").read_bytes()
        ending = len(spoken) // 4
        other_samples = (-ending % 4800) + 9600
        reference = spoken + bytes(other_samples * 4)
        (self.directory / "source.s16").unlink()
        heard, clock = self.roundtrip(reference, "original")
        self.assertEqual(_observe(reference, heard, clock=clock).outcome, "pinned_waveform_verified")
        self.assertNotEqual(sha256(reference).hexdigest(), clock.decoded_pcm_sha256)

        shortened = reference[:(ending // 2) * 4] + bytes(len(reference) - (ending // 2) * 4)
        replaced, edited_clock = self.roundtrip(shortened, "erased_late_speech")
        self.assertEqual(edited_clock.audio_samples, clock.audio_samples)
        self.assertEqual(_observe(reference, replaced, clock=edited_clock).outcome, "mismatch")
        added = reference[:-4800 * 4] + _tone(4800)
        replaced, edited_clock = self.roundtrip(added, "contaminated_quiet")
        self.assertEqual(edited_clock.audio_samples, clock.audio_samples)
        self.assertEqual(_observe(reference, replaced, clock=edited_clock).reason, "quiet_window_mismatch")
        self.network.assert_not_called()
