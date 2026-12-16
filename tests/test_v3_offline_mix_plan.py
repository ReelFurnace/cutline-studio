"""Pure soundtrack planning definitions; run in hosted CI."""
from copy import deepcopy
import unittest

from cutline.v3.execution import digest_json
from cutline.v3.media_probe import MediaError
from cutline.v3.offline_mix_plan import compile_offline_mix_plan


def _timeline(*, narrated=True):
    shot, take = "asset_" + "1" * 32, "asset_" + "2" * 32
    doc = {
        "schema_version": "cutline.timeline.v1", "fps": 30, "width": 720, "height": 1280,
        "duration_frames": 450, "video": [
            {"id": "first", "asset_id": "motion", "asset_revision_id": shot,
             "start_frame": 0, "duration_frames": 15, "source_in_frame": 0},
            {"id": "second", "asset_id": "motion", "asset_revision_id": shot,
             "start_frame": 15, "duration_frames": 435, "source_in_frame": 15},
        ],
        "audio": [{"id": "quiet", "kind": "silence", "asset_id": None, "asset_revision_id": None,
                   "start_frame": 0, "duration_frames": 450, "source_in_sample": 0,
                   "sample_count": 720_000, "sample_rate": 48_000}],
        "captions": [], "caption_status": "not_applicable", "caption_precision": "utterance_window",
        "audio_policy": "fully_silent", "diagnostics": [],
        "source_revisions": {"motion": shot}, "source_hashes": {"motion": "3" * 64},
        "source_metadata": {"motion": {"width": 720, "height": 1280, "fps_num": 30, "fps_den": 1,
                                       "frame_count": 450, "duration_num": 15, "duration_den": 1}},
    }
    if narrated:
        doc["audio"].insert(0, {"id": "speech", "kind": "narration", "asset_id": "take",
                                 "asset_revision_id": take, "start_frame": 0, "duration_frames": 31,
                                 "source_in_sample": 0, "sample_count": 45_120, "sample_rate": 44_100})
        doc["audio"][1].update(start_frame=31, duration_frames=419, sample_count=670_400)
        doc["caption_status"], doc["audio_policy"] = "inconclusive", "external_narration"
        doc["source_revisions"]["take"], doc["source_hashes"]["take"] = take, "4" * 64
        doc["source_metadata"]["take"] = {"sample_rate": 44_100, "sample_count": 45_120,
                                          "channels": 1, "sample_width": 2}
    return doc


class OfflineMixPlanTests(unittest.TestCase):
    def test_full_take_crosses_cut_and_rounds_by_no_more_than_one_resampled_sample(self):
        timeline = _timeline()
        saved = deepcopy(timeline)
        plan = compile_offline_mix_plan(timeline)
        speech, quiet = plan["windows"]
        self.assertEqual(timeline, saved)
        self.assertEqual(speech["output_samples"], [0, 49_600])
        self.assertLess(timeline["video"][1]["start_frame"] * 1600, speech["resampled_count_min"])
        self.assertEqual(speech["source"]["samples"], [0, 45_120])
        self.assertEqual(speech["source"]["sha256"], "4" * 64)
        self.assertEqual((speech["resampled_count_min"], speech["resampled_count_max"]), (49_110, 49_111))
        self.assertEqual(quiet, {"placement_id": "quiet", "kind": "intentional_silence",
                                 "output_samples": [49_600, 720_000], "source": None, "fill": "exact_zero"})
        self.assertEqual(plan["native_audio_policy"], "mute_all")
        self.assertEqual(plan["gain_policy"]["maximum_gain_ratio"], [1, 1])
        self.assertEqual(plan["plan_sha256"], digest_json({k: v for k, v in plan.items() if k != "plan_sha256"}))
        self.assertEqual(compile_offline_mix_plan(deepcopy(timeline)), plan)
        timeline["source_hashes"]["take"] = "5" * 64
        self.assertNotEqual(compile_offline_mix_plan(timeline)["plan_sha256"], plan["plan_sha256"])

    def test_silence_stays_exact_and_unlicensed_optional_slots_are_rejected(self):
        timeline = _timeline(narrated=False)
        plan = compile_offline_mix_plan(timeline)
        self.assertEqual(plan["audio_policy"], "fully_silent")
        self.assertEqual(plan["windows"][0]["output_samples"], [0, plan["program_samples_per_channel"]])
        self.assertEqual(plan["windows"][0]["fill"], "exact_zero")
        self.assertEqual(plan["optional_tracks"], [])
        for slots in (({"kind": "music", "approved": True},),
                      ({"kind": "sfx", "allowed_modes": ["reference_to_video"]},), []):
            with self.subTest(slots=slots):
                with self.assertRaises(MediaError) as error:
                    compile_offline_mix_plan(timeline, optional_tracks=slots)
                self.assertEqual(error.exception.code, "MIX_PLAN_AUDIO_RIGHTS_HOLD")

    def test_bad_speech_coverage_and_unsupported_pcm_are_not_planned(self):
        timeline = _timeline()
        timeline["audio"][0]["source_in_sample"] = 1
        with self.assertRaises(MediaError) as incomplete:
            compile_offline_mix_plan(timeline)
        self.assertEqual(incomplete.exception.code, "AUDIO_PLACEMENT")
        timeline = _timeline()
        timeline["source_metadata"]["take"]["channels"] = 3
        with self.assertRaises(MediaError) as unsupported:
            compile_offline_mix_plan(timeline)
        self.assertEqual(unsupported.exception.code, "MIX_PLAN_SOURCE_PROFILE")
