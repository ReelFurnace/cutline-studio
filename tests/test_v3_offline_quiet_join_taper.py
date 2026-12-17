"""Quiet-join pure invariants and actual AAC clocks, runnable in hosted CI."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import io
import math
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

from cutline.v3.assets import AssetRevision
from cutline.v3.caption_alignment import pinned_webvtt
from cutline.v3.hard_cut_final_audio_clock import observe_private_decoded_audio_clock
from cutline.v3.hard_cut_final_waveform import observe_private_waveform
from cutline.v3.hard_cut_native_audio_observer import _audio_probe_args
from cutline.v3.hard_cut_native_normalize import _sealed_bytes
from cutline.v3.media_probe import MediaError, ToolRunner
from cutline.v3.offline_pcm_assembly import PreparedFixtureSpeech, assemble_offline_fixture_pcm
from cutline.v3.offline_quiet_join_taper import PROFILE, taper_offline_quiet_narration_join
from test_v3_offline_mix_plan import _timeline


_JOIN, _PROGRAM = 48_000, 720_000
_RIGHT = 640_000
_CAP = (_PROGRAM + 1_024) * 4
_PREFIX = ("-nostdin", "-v", "error", "-n", "-xerror", "-threads", "1", "-protocol_whitelist", "file")


def _sha(raw):
    return sha256(raw).hexdigest()


def _cycle(size, channels, frames):
    wavelet = tuple(round(size * math.sin(index * math.tau / 120)) for index in range(120))
    cycle = b"".join(struct.pack("<h", level) if channels == 1 else struct.pack("<hh", level, -level)
                     for level in wavelet)
    return (cycle * ((frames + 119) // 120))[:frames * channels * 2]


def _wav(raw, channels, rate):
    data = io.BytesIO()
    with wave.open(data, "wb") as out:
        out.setparams((channels, 2, rate, len(raw) // (channels * 2), "NONE", "not compressed"))
        out.writeframes(raw)
    return data.getvalue()


def _fixture(*, left_frames=24_000, normalize_left=None):
    timeline = _timeline()
    left_mono = _cycle(3_500, 1, left_frames - 2_400) + struct.pack("<h", 31) * 2_400
    if normalize_left is None:
        # Pure unit path: authenticated handoff shape, not a resampler proof.
        left_pcm = b"".join(struct.pack("<hhhh", x, x, x, x) for (x,) in struct.iter_unpack("<h", left_mono))
    else:
        left_pcm = normalize_left(_wav(left_mono, 1, 24_000))
    right_pcm = struct.pack("<hh", -30, -27) * 4_800 + _cycle(4_800, 2, _RIGHT - 4_800)
    timeline["audio"][0].update(duration_frames=30, sample_rate=24_000, sample_count=left_frames)
    timeline["audio"][-1].update(start_frame=430, duration_frames=20, sample_count=32_000)
    right_ident = "asset_" + "6" * 32
    timeline["audio"].insert(1, {
        "id": "answer", "asset_id": "second_take", "asset_revision_id": right_ident, "kind": "narration",
        "start_frame": 30, "duration_frames": 400, "source_in_sample": 0, "sample_rate": 48_000,
        "sample_count": _RIGHT})
    timeline["caption_status"] = "measured_utterance_windows"
    timeline["captions"] = [
        {"id": "opening", "asset_id": "take", "start_ms": 0, "end_ms": 900,
         "text": "Opening calibration.", "precision": "utterance_window"},
        {"id": "closing", "asset_id": "second_take", "start_ms": 1_100, "end_ms": 14_300,
         "text": "Final calibration.", "precision": "utterance_window"},
    ]
    takes = {}
    for placement, logical, revision, native, pcm, rate, channels in (
            ("speech", "take", timeline["source_revisions"]["take"], left_mono, left_pcm, 24_000, 1),
            ("answer", "second_take", right_ident, right_pcm, right_pcm, 48_000, 2)):
        wave_bytes = _wav(native, channels, rate)
        pin = AssetRevision(logical, revision, "audio", _sha(wave_bytes), len(wave_bytes), "not_read.wav", "{}",
                            "synthetic_offline")
        timeline["source_revisions"][logical], timeline["source_hashes"][logical] = revision, pin.sha256
        timeline["source_metadata"][logical] = {"sample_rate": rate, "channels": channels, "sample_width": 2,
                                                 "sample_count": len(native) // (channels * 2)}
        takes[placement] = PreparedFixtureSpeech(pin, wave_bytes, pcm, _sha(pcm), 48_000, 2, 2)
    return timeline, takes


def _taper(timeline, takes, baseline, **changes):
    return taper_offline_quiet_narration_join(timeline, takes, **{
        "expected_plan_sha256": baseline.plan_sha256, "expected_original_pcm_sha256": baseline.pcm_sha256,
        "left_placement": "speech", "right_placement": "answer", **changes,
    })


class OfflineQuietJoinTests(unittest.TestCase):
    def test_two_sided_signed_ramp_preserves_duration_captions_and_all_other_samples(self):
        timeline, takes = _fixture()
        prior = deepcopy(timeline)
        original = assemble_offline_fixture_pcm(timeline, takes)
        new = _taper(timeline, takes, original)
        self.assertEqual(new, _taper(timeline, takes, original))
        self.assertEqual(new.profile, PROFILE)
        self.assertEqual(new.plan_sha256, original.plan_sha256)
        self.assertEqual(new.original_pcm_sha256, original.pcm_sha256)
        self.assertNotEqual(new.pcm_sha256, original.pcm_sha256)
        self.assertEqual(new.captions_sha256, _sha(pinned_webvtt(prior).encode("utf-8")))
        self.assertEqual(timeline, prior)
        self.assertEqual(new.samples_per_channel, _PROGRAM)
        self.assertEqual(len(new.pcm_s16le), len(original.pcm_s16le))
        self.assertEqual(new.join_sample, _JOIN)
        self.assertEqual(new.inspected_samples, (_JOIN - 480, _JOIN + 480))
        self.assertEqual(new.tapered_samples, (_JOIN - 240, _JOIN + 240))
        self.assertEqual((new.original_left_peaks_s16, new.original_right_peaks_s16), ((31, 31), (30, 27)))
        self.assertEqual((new.original_join_steps_s16, new.tapered_join_steps_s16), ((61, 58), (0, 0)))
        self.assertEqual((new.original_band_max_steps_s16, new.tapered_band_max_steps_s16), ((61, 58), (1, 1)))
        begin, end = new.tapered_samples
        self.assertEqual(new.pcm_s16le[:begin * 4], original.pcm_s16le[:begin * 4])
        self.assertEqual(new.pcm_s16le[end * 4:], original.pcm_s16le[end * 4:])
        self.assertEqual(struct.unpack_from("<hh", new.pcm_s16le, (begin + 120) * 4), (15, 15))
        self.assertEqual(struct.unpack_from("<hhhh", new.pcm_s16le, (_JOIN - 1) * 4), (0, 0, 0, 0))
        self.assertEqual(struct.unpack_from("<hh", new.pcm_s16le, (_JOIN + 120) * 4), (-15, -14))
        self.assertEqual(new.pcm_s16le[688_000 * 4:], bytes(32_000 * 4))
        self.assertEqual(assemble_offline_fixture_pcm(timeline, takes), original)

    def test_hold_on_stale_caption_active_unknown_or_unmeasured_boundary(self):
        timeline, takes = _fixture()
        original = assemble_offline_fixture_pcm(timeline, takes)
        for changes, code in (
                ({"expected_plan_sha256": "0" * 64}, "MIX_JOIN_PLAN_CHANGED"),
                ({"expected_original_pcm_sha256": "0" * 64}, "MIX_JOIN_SOURCE_CHANGED"),
                ({"left_placement": "answer", "right_placement": "speech"}, "MIX_JOIN_PAIR"),
                ({"right_placement": "quiet"}, "MIX_JOIN_PAIR")):
            with self.subTest(code=code), self.assertRaises(MediaError) as stopped:
                _taper(timeline, takes, original, **changes)
            self.assertEqual(stopped.exception.code, code)
        for status, end_ms in (("inconclusive", 900), ("measured_utterance_windows", 999)):
            held = deepcopy(timeline)
            held["caption_status"], held["captions"][0]["end_ms"] = status, end_ms
            baseline = assemble_offline_fixture_pcm(held, takes)
            with self.subTest(status=status), self.assertRaises(MediaError) as stopped:
                _taper(held, takes, baseline)
            self.assertEqual(stopped.exception.code, "MIX_JOIN_CAPTION_HOLD")
        for role, offset in (("speech", (_JOIN - 5) * 4), ("answer", 5 * 4)):
            changed = takes.copy()
            hot = bytearray(changed[role].normalized_pcm_s16le)
            struct.pack_into("<h", hot, offset + 2, 33)  # one channel above the exact ceiling
            raw = bytes(hot)
            changed[role] = replace(changed[role], normalized_pcm_s16le=raw, normalized_pcm_sha256=_sha(raw))
            high = assemble_offline_fixture_pcm(timeline, changed)
            with self.subTest(role=role), self.assertRaises(MediaError) as stopped:
                _taper(timeline, changed, high)
            self.assertEqual(stopped.exception.code, "MIX_JOIN_EDGE_NOT_QUIET")
        # Right channel has no original step, so tapering it would introduce
        # adjacent changes merely because the other channel needs repair.
        unchanged_right = takes.copy()
        pocket = bytearray(unchanged_right["answer"].normalized_pcm_s16le)
        for index in range(480):
            struct.pack_into("<h", pocket, index * 4 + 2, 31)
        raw = bytes(pocket)
        unchanged_right["answer"] = replace(unchanged_right["answer"], normalized_pcm_s16le=raw,
                                            normalized_pcm_sha256=_sha(raw))
        baseline = assemble_offline_fixture_pcm(timeline, unchanged_right)
        with self.assertRaises(MediaError) as stopped:
            _taper(timeline, unchanged_right, baseline)
        self.assertEqual(stopped.exception.code, "MIX_JOIN_STEPS_HOLD")
        padded, left_short = _fixture(left_frames=23_999)
        unknown = assemble_offline_fixture_pcm(padded, left_short)
        with self.assertRaises(MediaError) as stopped:
            _taper(padded, left_short, unknown)
        self.assertEqual(stopped.exception.code, "MIX_JOIN_EDGE_UNKNOWN")
        self.assertEqual(assemble_offline_fixture_pcm(timeline, takes), original)


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native audio tools")
class HostedOfflineQuietJoinTests(unittest.TestCase):
    def test_actual_aac_preserves_bounded_join_and_existing_audio_clock(self):
        with TemporaryDirectory() as name, patch("socket.socket", side_effect=AssertionError("No network")) as network:
            root = Path(name)
            runner = ToolRunner()

            def normalize_left(native):
                source = root / "mono24k.wav"
                source.write_bytes(native)
                return runner.run("ffmpeg", [*_PREFIX, "-f", "wav", "-i", source.name, "-map", "0:a:0",
                    "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", "-f", "s16le", "-"],
                    cwd=root, timeout=30, output_limit=_JOIN * 4)

            timeline, takes = _fixture(normalize_left=normalize_left)
            before = assemble_offline_fixture_pcm(timeline, takes)
            after = _taper(timeline, takes, before)
            self.assertGreater(max(after.original_join_steps_s16), 0)
            self.assertEqual(after.tapered_join_steps_s16, (0, 0))
            self.assertEqual(after.captions_sha256, _sha(pinned_webvtt(timeline).encode("utf-8")))
            observations = []
            for key, signal in (("before", before), ("after", after)):
                work = root / key
                work.mkdir()
                (work / "input.pcm").write_bytes(signal.pcm_s16le)
                runner.run("ffmpeg", [*_PREFIX, "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "input.pcm",
                    "-map", "0:a:0", "-c:a", "aac", "-b:a", "128k", "-movie_timescale", "48000",
                    "-f", "mp4", "sample.m4a"], cwd=work, timeout=45, file_limit=4 * 1024 * 1024)
                audio_file = work / "sample.m4a"
                sealed = _sealed_bytes(audio_file, 4 * 1024 * 1024, runner)
                pcm = work / "verified.pcm"
                runner.run("ffmpeg", [*_PREFIX, "-err_detect", "explode", "-f", "mov", "-enable_drefs", "0",
                    "-use_absolute_path", "0", "-i", audio_file.name, "-map", "0:a:0", "-c:a", "pcm_s16le",
                    "-f", "s16le", pcm.name], cwd=work, timeout=45, file_limit=_CAP)
                decoded = pcm.read_bytes()
                clocks = observe_private_decoded_audio_clock(
                    runner.run("ffprobe", _audio_probe_args(audio_file.name, 1), cwd=work, timeout=45),
                    decoded, sealed_pcm=_sealed_bytes(pcm, _CAP, runner),
                    probe_limit_bytes=1_048_576, pcm_limit_bytes=_CAP)
                self.assertEqual(_sealed_bytes(audio_file, 4 * 1024 * 1024, runner), sealed)
                self.assertEqual((clocks.audio_first_sample, clocks.audio_clock, clocks.audio_rate, clocks.audio_channels),
                                 (0, "continuous", 48_000, 2))
                self.assertLessEqual(_PROGRAM, clocks.audio_samples)
                self.assertLessEqual(clocks.audio_samples, _PROGRAM + 1_024)
                observed = observe_private_waveform(signal.pcm_s16le, decoded, reference_pcm_sha256=signal.pcm_sha256,
                    audio_clock=clocks, planned_samples=_PROGRAM, policy="external_narration", live=lambda: None)
                self.assertEqual(observed.outcome, "pinned_waveform_verified")
                quiet_edge = decoded[(_JOIN - 480) * 4:(_JOIN + 480) * 4]
                edge_peak = max(abs(sample) for (sample,) in struct.iter_unpack("<h", quiet_edge))
                self.assertLessEqual(edge_peak, 160)  # bounded codec excursion, not true peak or audible improvement
                self.assertTrue(any(decoded[682_000 * 4:686_000 * 4]))  # final covered calibration signal remains
                self.assertFalse(any(decoded[696_000 * 4:_PROGRAM * 4]))  # interior authored ending silence
                observations.append(clocks.audio_samples)
            self.assertEqual(observations[0], observations[1])
            network.assert_not_called()
