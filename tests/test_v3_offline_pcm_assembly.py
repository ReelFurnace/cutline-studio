"""Scoped synthetic PCM assembly assertions for hosted CI."""
from dataclasses import replace
import hashlib
import io
import struct
import unittest
import wave

from cutline.v3.assets import AssetRevision
from cutline.v3.media_probe import MediaError
from cutline.v3.offline_mix_plan import compile_offline_mix_plan
from cutline.v3.offline_pcm_assembly import PreparedFixtureSpeech, assemble_offline_fixture_pcm
from test_v3_offline_mix_plan import _timeline


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _wav(frames, rate=44_100, signal=112):
    handle = io.BytesIO()
    with wave.open(handle, "wb") as wav:
        wav.setparams((1, 2, rate, frames, "NONE", "not compressed"))
        wav.writeframes(struct.pack("<h", signal) * frames)
    return handle.getvalue()


def _take(timeline, *, original=None, count=49_111, peak=1000):
    data = _wav(45_120) if original is None else original
    raw = struct.pack("<hh", -peak, 20) * count
    timeline["source_hashes"]["take"] = _sha(data)
    asset = AssetRevision("take", timeline["source_revisions"]["take"], "audio", _sha(data), len(data),
                          "not_read.wav", "{}", "synthetic_offline")
    return PreparedFixtureSpeech(asset, data, raw, _sha(raw), 48_000, 2, 2)


class OfflinePCMAssemblyTests(unittest.TestCase):
    def test_copies_full_approved_count_across_cut_and_zeroes_remainder_and_silence(self):
        for count in (49_110, 49_111):
            with self.subTest(count=count):
                timeline = _timeline()
                take = _take(timeline, count=count)
                report = assemble_offline_fixture_pcm(timeline, {"speech": take})
                self.assertEqual(report.plan_sha256, compile_offline_mix_plan(timeline)["plan_sha256"])
                self.assertEqual(report.samples_per_channel, 720_000)
                self.assertEqual(report.pcm_sha256, _sha(report.pcm_s16le))
                self.assertEqual(report.pcm_s16le[:count * 4], take.normalized_pcm_s16le)
                self.assertEqual(report.pcm_s16le[count * 4:49_600 * 4], bytes((49_600 - count) * 4))
                self.assertEqual(report.pcm_s16le[49_600 * 4:], bytes(670_400 * 4))
        silent = assemble_offline_fixture_pcm(_timeline(narrated=False), {})
        self.assertEqual(silent.pcm_s16le, bytes(720_000 * 4))

    def test_two_independent_takes_cannot_be_swapped(self):
        timeline = _timeline()
        first = _take(timeline)
        second_revision = "asset_" + "6" * 32
        second_original = _wav(45_120, signal=333)
        second_pcm = struct.pack("<hh", -750, 400) * 49_111
        second_source = replace(first.source, asset_id="take_two", revision_id=second_revision,
                                sha256=_sha(second_original), size_bytes=len(second_original))
        second = PreparedFixtureSpeech(second_source, second_original, second_pcm,
                                       _sha(second_pcm), 48_000, 2, 2)
        timeline["source_revisions"]["take_two"] = second_revision
        timeline["source_hashes"]["take_two"] = second_source.sha256
        timeline["source_metadata"]["take_two"] = dict(timeline["source_metadata"]["take"])
        timeline["audio"].insert(1, {**timeline["audio"][0], "id": "speech_two", "asset_id": "take_two",
                                     "asset_revision_id": second_revision, "start_frame": 31})
        timeline["audio"][2].update(start_frame=62, duration_frames=388, sample_count=620_800)
        result = assemble_offline_fixture_pcm(timeline, {"speech": first, "speech_two": second})
        self.assertEqual(result.pcm_s16le[49_600 * 4:(49_600 + 49_111) * 4], second_pcm)
        with self.assertRaises(MediaError) as caught:
            assemble_offline_fixture_pcm(timeline, {"speech": second, "speech_two": first})
        self.assertEqual(caught.exception.code, "MIX_ASSEMBLY_SOURCE")

    def test_actual_source_identity_rate_and_full_length_are_required(self):
        timeline = _timeline()
        take = _take(timeline)
        failures = [
            (timeline, replace(take, source=replace(take.source, revision_id="asset_" + "9" * 32))),
            (timeline, replace(take, source=replace(take.source, provenance="owned_import"))),
            (timeline, replace(take, original_wav=take.original_wav[:-2] + b"\x00\x01")),
        ]
        for original in (_wav(45_120, rate=48_000), _wav(45_120)[:-2], _wav(45_119)):
            doc = _timeline()
            failures.append((doc, _take(doc, original=original)))
        for index, (doc, invalid) in enumerate(failures):
            with self.subTest(index=index):
                with self.assertRaises(MediaError) as caught:
                    assemble_offline_fixture_pcm(doc, {"speech": invalid})
                self.assertEqual(caught.exception.code, "MIX_ASSEMBLY_SOURCE")

    def test_handoff_coverage_checksum_format_peak_and_rights_fail_closed(self):
        timeline = _timeline()
        take = _take(timeline)
        cases = [
            ({}, (), "MIX_ASSEMBLY_COVERAGE"),
            ({"speech": take, "quiet": take}, (), "MIX_ASSEMBLY_COVERAGE"),
            ({"speech": replace(take, normalized_pcm_sha256="0" * 64)}, (), "MIX_ASSEMBLY_HASH"),
            ({"speech": replace(take, sample_rate=44_100)}, (), "MIX_ASSEMBLY_COUNT"),
            ({"speech": replace(take, channels=1)}, (), "MIX_ASSEMBLY_COUNT"),
            ({"speech": take}, ({"kind": "music", "approved": True},), "MIX_PLAN_AUDIO_RIGHTS_HOLD"),
        ]
        for count, peak, code in ((49_109, 1000, "MIX_ASSEMBLY_COUNT"), (49_112, 1000, "MIX_ASSEMBLY_COUNT"),
                                  (49_111, 27_853, "MIX_ASSEMBLY_SIGNAL")):
            cases.append(({"speech": _take(timeline, count=count, peak=peak)}, (), code))
        for prepared, optional_tracks, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(MediaError) as caught:
                    assemble_offline_fixture_pcm(timeline, prepared, optional_tracks=optional_tracks)
                self.assertEqual(caught.exception.code, code)
