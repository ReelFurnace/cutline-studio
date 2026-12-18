"""Hosted assertions for the sealed synthetic fixture native preparation."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.v3.media_probe import MediaError
from cutline.v3.offline_mix_plan import compile_offline_mix_plan
from cutline.v3.offline_native_speech import _prepare_native, prepare_scoped_fixture_speech
from cutline.v3.offline_pcm_assembly import assemble_offline_fixture_pcm
from test_v3_offline_mix_plan import _timeline
from test_v3_offline_pcm_assembly import _take, _wav


class NativeFixtureSpeechTests(unittest.TestCase):
    def test_native_entry_has_no_path_or_unscoped_fallback(self):
        with self.assertRaises(MediaError) as error:
            prepare_scoped_fixture_speech("run", "speech", asset_store=object())
        self.assertEqual(error.exception.code, "MIX_PREP_SCOPE")

    @unittest.skipUnless(all(shutil.which(x) for x in ("ffmpeg", "prlimit")), "Bounded hosted media tools required")
    def test_exact_prepared_bytes_feed_pcm_assembler_and_leave_no_files(self):
        timeline = _timeline()
        source = _take(timeline, original=_wav(45_120, signal=1300))
        plan = compile_offline_mix_plan(timeline)
        with TemporaryDirectory() as directory, patch("socket.socket", side_effect=AssertionError("No fixture network")):
            work = Path(directory)
            got = _prepare_native(work, plan, plan["windows"][0], source.source, source.original_wav, lambda: False)
            self.assertEqual(list(work.iterdir()), [])
        self.assertEqual(got.source_peak_s16, 1300)
        self.assertGreater(got.normalized_peak_s16, 1)
        self.assertLessEqual(got.normalized_peak_s16, plan["gain_policy"]["sample_peak_ceiling_s16"])
        self.assertEqual(got.attenuation_parts_per_million, 1_000_000)
        self.assertIn(got.normalized_samples_per_channel, (49_110, 49_111))
        self.assertEqual(got.plan_sha256, plan["plan_sha256"])
        assembled = assemble_offline_fixture_pcm(timeline, {"speech": got.prepared})
        self.assertEqual(assembled.pcm_s16le[:len(got.prepared.normalized_pcm_s16le)], got.prepared.normalized_pcm_s16le)
        self.assertFalse(any(assembled.pcm_s16le[len(got.prepared.normalized_pcm_s16le):]))

    @unittest.skipUnless(all(shutil.which(x) for x in ("ffmpeg", "prlimit")), "Bounded hosted media tools required")
    def test_source_above_ceiling_requires_attenuation_and_output_check(self):
        timeline = _timeline()
        source = _take(timeline, original=_wav(45_120, signal=30_000))
        plan = compile_offline_mix_plan(timeline)
        ceiling = plan["gain_policy"]["sample_peak_ceiling_s16"]
        with TemporaryDirectory() as directory:
            work = Path(directory)
            got = _prepare_native(work, plan, plan["windows"][0], source.source, source.original_wav, lambda: False)
            self.assertFalse(any(work.iterdir()))
        self.assertEqual(got.source_peak_s16, 30_000)
        self.assertEqual(got.attenuation_parts_per_million, (ceiling * 1_000_000) // 30_000)
        self.assertGreater(got.normalized_peak_s16, 1)
        self.assertLessEqual(got.normalized_peak_s16, ceiling)

    def test_cancellation_after_dispatch_cleans_the_snapshot(self):
        timeline = _timeline()
        source = _take(timeline)
        plan = compile_offline_mix_plan(timeline)
        started = False

        def complete_with_cancellation(*args, **kwargs):
            nonlocal started
            started = True

        with TemporaryDirectory() as directory, patch("cutline.v3.offline_native_speech.ToolRunner.run",
                                                        side_effect=complete_with_cancellation):
            work = Path(directory)
            with self.assertRaises(MediaError) as error:
                _prepare_native(work, plan, plan["windows"][0], source.source, source.original_wav, lambda: started)
            self.assertTrue(started)
            self.assertEqual(error.exception.code, "MEDIA_CANCELLED")
            self.assertFalse(any(work.iterdir()))

    def test_source_clip_and_cancellation_do_not_open_native_tool(self):
        timeline = _timeline()
        source = _take(timeline, original=_wav(45_120, signal=-32_768))
        plan = compile_offline_mix_plan(timeline)
        with TemporaryDirectory() as directory, patch("cutline.v3.offline_native_speech.ToolRunner",
                                                       side_effect=AssertionError("Tool must not start")):
            work = Path(directory)
            for cancel, code in ((lambda: True, "MEDIA_CANCELLED"), (lambda: False, "MIX_PREP_SOURCE_SIGNAL")):
                with self.subTest(code=code):
                    with self.assertRaises(MediaError) as error:
                        _prepare_native(work, plan, plan["windows"][0], source.source, source.original_wav, cancel)
                    self.assertEqual(error.exception.code, code)
                    self.assertFalse(any(work.iterdir()))
