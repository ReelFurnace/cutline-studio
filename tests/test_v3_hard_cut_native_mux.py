"""Hosted native #86 diagnostics, explicitly not final export acceptance."""
from dataclasses import replace
import hashlib
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.hard_cut_commands import plan_hard_cuts
from cutline.v3.hard_cut_native_mux import rehearse_native_hard_cut
from cutline.v3.measured_edit import REQUEST_SCHEMA, persist_measured_edit, reopen_measured_edit
from cutline.v3.media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, local_file, sha256_file
from cutline.v3.offline_native_speech import _LIMITS as SPEECH_PREP_LIMITS
from cutline.v3.store import V3Store
from cutline.v3.timeline import read_timeline
from tools.v3_render_fixture import run_fixture


class HardCutSpeechResourceTests(unittest.TestCase):
    def test_narrower_speech_caps_hold_before_normalization_or_any_tool(self):
        scope = "cutline.v3.hard_cut_native_mux."
        window = {"kind": "narration", "output_samples": [0, 4_800]}
        plan = {"program_samples_per_channel": 4_800, "windows": [window]}
        slot = SimpleNamespace(kind="narration", program_samples=(0, 4_800))
        for knob, value in (("max_memory_bytes", SPEECH_PREP_LIMITS.max_memory_bytes - 1),
                            ("max_process_seconds", SPEECH_PREP_LIMITS.max_process_seconds - 1),
                            ("max_operation_seconds", SPEECH_PREP_LIMITS.max_operation_seconds - 1),
                            ("max_output_bytes", SPEECH_PREP_LIMITS.max_output_bytes - 1),
                            ("max_tool_output_bytes", SPEECH_PREP_LIMITS.max_tool_output_bytes - 1),
                            ("max_temporary_bytes", SPEECH_PREP_LIMITS.max_temporary_bytes - 1),
                            ("max_input_bytes", SPEECH_PREP_LIMITS.max_input_bytes - 1),
                            ("min_free_bytes", SPEECH_PREP_LIMITS.min_free_bytes + 1)):
            with self.subTest(knob=knob):
                limits = replace(DEFAULT_LIMITS, **{knob: value})
                recipe = SimpleNamespace(operation_timeout_seconds=limits.max_operation_seconds,
                                          planned_audio_samples=4_800, mix_windows=(slot,), media_limits=limits)
                with patch(scope + "_resolve_rehearsal", return_value=({}, {}, recipe)), \
                        patch(scope + "legacy_cut_projection", return_value={}), \
                        patch(scope + "compile_offline_mix_plan", return_value=plan), \
                        patch(scope + "_origin", side_effect=AssertionError("origin inspected before resource hold")), \
                        patch(scope + "disk_preflight", side_effect=AssertionError("scratch opened before resource hold")), \
                        patch(scope + "_open_normalized_attempt",
                              side_effect=AssertionError("normalization entered before resource hold")), \
                        patch(scope + "_prepare_native", side_effect=AssertionError("speech helper entered")), \
                        self.assertRaises(MediaError) as error:
                    rehearse_native_hard_cut(object(), asset_store=object(), expected_recipe_sha256="0" * 64,
                                             speech_origin_run_id="fixture", limits=limits)
                self.assertEqual(error.exception.code, "NATIVE_MUX_SPEECH_LIMITS")


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires native media tools in hosted CI")
class HardCutNativeMuxHosted(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = tempfile.TemporaryDirectory()
        cls.addClassCleanup(root.cleanup)
        cls.directory = Path(root.name) / "source"
        with patch("socket.socket", side_effect=AssertionError("The offline fixture cannot use a network")):
            cls.run_id = run_fixture(cls.directory, count=4)["run_id"]
        cls.store = V3Store(Store(cls.directory / "workspace"), TrustedScope("offline_fixture", "default"))
        cls.assets = AssetStore(cls.store)
        cls.complete = cls.store.completed_assets(cls.run_id)
        cls.timeline = read_timeline(cls.directory / "timeline.json")

    def setUp(self):
        self.network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline means no network")))

    def _edit(self, audio_mode):
        timeline = self.timeline
        duration = timeline["duration_frames"]
        tracks = [{
            "id": p["id"], "source_id": p["asset_id"], "start_frame": p["start_frame"],
            "end_frame": p["start_frame"] + p["duration_frames"], "source_in_frame": p["source_in_frame"],
            "purpose": "Synthetic hard-cut witness", "repeat_of": None, "transition": {"kind": "cut", "frames": 0},
        } for p in timeline["video"]]
        speech, rest = timeline["audio"]
        voice_end = speech["duration_frames"]
        shift = int(audio_mode == "moved")
        if audio_mode == "silent":
            audio = [("quiet_whole", None, 0, duration)]
        else:
            audio = [(speech["id"], speech["asset_id"], shift, voice_end + shift),
                     (rest["id"], None, voice_end + shift, duration)]
            if shift:
                audio.insert(0, ("quiet_intro", None, 0, shift))
        audio = [{"id": name, "kind": "silence" if logical is None else "narration", "source_id": logical,
                  "start_frame": start, "end_frame": end, "repeat_of": None,
                  "purpose": "Pinned synthetic speech or exact silence"} for name, logical, start, end in audio]
        names = {p["source_id"] for p in tracks + audio} - {None}
        retained = {key: self.assets.get(self.complete[key]) for key in names}
        request = {"schema_version": REQUEST_SCHEMA,
            "duration": {"minimum_frames": 450, "maximum_frames": None, "target_frames": None},
            "video": tracks, "audio": audio, "caption_run_id": None,
            "sources": {key: {"revision_id": asset.revision_id, "sha256": asset.sha256}
                        for key, asset in retained.items()}}
        saved, document = persist_measured_edit(request, asset_store=self.assets)
        edit = reopen_measured_edit(saved.revision_id, document.digest, asset_store=self.assets)
        recipe = plan_hard_cuts(edit,
                               revision_sizes={v.revision_id: v.size_bytes for v in retained.values()})
        return edit, recipe

    def test_native_candidate_binds_pinned_speech_and_exact_output_clocks_without_publishing(self):
        edit, recipe = self._edit("speech")
        scratch = self.assets.private_directory("work")
        prior = set(scratch.iterdir())
        historical = {key: self.assets.get(self.complete[key]) for key in ("voice", "_render", "_captions")}
        report = rehearse_native_hard_cut(edit, asset_store=self.assets,
            expected_recipe_sha256=recipe.sha256, speech_origin_run_id=self.run_id)
        self.assertEqual((report.edit_sha256, report.recipe_sha256), (edit.digest, recipe.sha256))
        self.assertEqual(report.speech_source_sha256, historical["voice"].sha256)
        self.assertEqual(report.video_frames, self.timeline["duration_frames"])
        self.assertEqual(report.exclusive_video_end_ticks, report.video_frames * 512)
        self.assertEqual(tuple(p.ordinal for p in report.slots), tuple(range(len(recipe.normalize))))
        self.assertEqual(report.audio_program_samples_per_channel, report.video_frames * 1600)
        self.assertLessEqual(report.audio_program_samples_per_channel, report.decoded_audio_samples_per_channel)
        self.assertLessEqual(report.decoded_audio_samples_per_channel, report.audio_program_samples_per_channel + 1024)
        self.assertEqual(report.mixed_wav.size_bytes, report.audio_program_samples_per_channel * 4 + 44)
        self.assertNotEqual(report.mixed_wav.sha256, report.mixed_pcm_sha256)
        self.assertEqual(report.candidate.alias, "candidate.mp4")
        self.assertEqual(set(scratch.iterdir()), prior)
        self.assertEqual(self.store.completed_assets(self.run_id), self.complete)
        for artifact in historical.values():
            self.assertEqual(sha256_file(self.assets.path(artifact, verify=True)), artifact.sha256)
        self.network.assert_not_called()

    def test_native_explicit_silence_writes_zero_pcm_and_decodes_without_signal(self):
        edit, recipe = self._edit("silent")
        scratch = self.assets.private_directory("work")
        prior = set(scratch.iterdir())

        # A quiet result is only a mute regression witness if its exact visual
        # sources actually contained signal. Decode a short prefix from each
        # retained AAC track, not a second render or an audibility assessment.
        document = edit.to_dict()
        self.assertEqual(len(document["video"]), 4)
        runner = ToolRunner(limits=replace(DEFAULT_LIMITS, max_operation_seconds=45))
        for placement in document["video"]:
            logical = placement["source_id"]
            pin = document["sources"][logical]
            with self.subTest(source=logical):
                self.assertEqual(placement["asset_revision_id"], self.complete[logical])
                asset = self.assets.get(placement["asset_revision_id"])
                self.assertEqual((asset.asset_id, asset.revision_id, asset.sha256, asset.provenance),
                                 (logical, pin["revision_id"], pin["sha256"], "synthetic_offline"))
                measured = pin["measurements"]
                self.assertEqual((measured["native_audio_streams"], measured["audio_sample_rate"],
                                  measured["audio_channels"]), (1, 48_000, 1))
                source = local_file(self.assets.path(asset, verify=True), limits=runner.limits)
                pcm = runner.run("ffmpeg", ["-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
                    "-threads", str(runner.limits.threads), "-protocol_whitelist", "file,pipe", "-f", "mov",
                    "-enable_drefs", "0", "-use_absolute_path", "0", "-i", str(source), "-map", "0:a:0",
                    "-vn", "-sn", "-dn", "-t", "0.125", "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"],
                    cwd=scratch, timeout=10, output_limit=12_000)
                self.assertTrue(2 <= len(pcm) <= 12_000 and len(pcm) % 2 == 0)
                self.assertTrue(any(pcm), "The verified synthetic source must contain nonzero PCM")
                self.assertEqual(self.assets.path(asset, verify=True), source)

        with patch("cutline.v3.hard_cut_native_mux._prepare_native",
                   side_effect=AssertionError("No speech tool for explicit silence")):
            report = rehearse_native_hard_cut(edit, asset_store=self.assets,
                                            expected_recipe_sha256=recipe.sha256)
        program = self.timeline["duration_frames"] * 1_600
        self.assertIsNone(report.speech_source_sha256)
        self.assertEqual(report.audio_program_samples_per_channel, program)
        self.assertEqual(report.mixed_pcm_sha256, hashlib.sha256(bytes(program * 4)).hexdigest())
        self.assertEqual(report.mixed_wav.size_bytes, program * 4 + 44)
        self.assertLessEqual(program, report.decoded_audio_samples_per_channel)
        self.assertLessEqual(report.decoded_audio_samples_per_channel, program + 1_024)
        self.assertEqual(set(scratch.iterdir()), prior)
        self.assertEqual(self.store.completed_assets(self.run_id), self.complete)
        self.network.assert_not_called()

    def test_equal_same_take_at_a_different_window_is_rejected_before_media(self):
        edit, recipe = self._edit("moved")
        quiet, speech, _ = edit.to_dict()["audio"]
        self.assertEqual(quiet["end_frame"], 1)
        self.assertEqual(speech["asset_revision_id"], self.complete["voice"])
        with patch("cutline.v3.hard_cut_native_mux._open_normalized_attempt",
                   side_effect=AssertionError("A wrong origin must be rejected before media")), \
                self.assertRaises(MediaError) as e:
            rehearse_native_hard_cut(edit, asset_store=self.assets,
                expected_recipe_sha256=recipe.sha256, speech_origin_run_id=self.run_id)
        self.assertEqual(e.exception.code, "NATIVE_MUX_ORIGIN")
        self.network.assert_not_called()
