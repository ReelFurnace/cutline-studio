"""Actual FFmpeg/PCM/worker evidence; no external requests or AI-quality claim."""
from dataclasses import replace
from fractions import Fraction
import copy
import json
import math
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import wave

from cutline.db import Conflict, Store
from cutline.v3.api import APIError, V3API
from cutline.v3.assets import AssetStore
from cutline.v3.audio import mix_audio, synthesize_offline, utterances
from cutline.v3.execution import TrustedScope, compile_execution, digest_json
from cutline.v3.media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, probe_audio, probe_video, sha256_file
from cutline.v3.registry import offline_profiles
from cutline.v3.mix_evidence import inspect_scoped_offline_mix
from cutline.v3.offline_mix_plan import compile_offline_mix_plan
from cutline.v3.offline_native_speech import prepare_scoped_fixture_speech
from cutline.v3.offline_pcm_assembly import assemble_offline_fixture_pcm
from cutline.v3.render import generate_motion_fixture, offline_handlers, render_timeline, validate_export
from cutline.v3.store import V3Store
from cutline.v3.timeline import compile_timeline, read_timeline, validate_timeline, webvtt
from cutline.v3.worker import Worker
from tools.v3_render_fixture import SCRIPT, fixture_manifest, run_fixture


class PCMResourceTests(unittest.TestCase):
    def test_python_pcm_write_respects_file_and_temporary_limits_before_publication(self):
        timeline = {"duration_frames": 450, "audio": [{"kind": "silence", "start_frame": 0, "duration_frames": 450}]}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "oversized.wav"
            for limits, code in ((replace(DEFAULT_LIMITS, max_output_bytes=1024), "OUTPUT_LIMIT"),
                                 (replace(DEFAULT_LIMITS, max_temporary_bytes=1024), "TEMPORARY_LIMIT")):
                with self.subTest(code=code), self.assertRaises(MediaError) as error:
                    mix_audio(timeline, {}, None, path, limits=limits)
                self.assertEqual(error.exception.code, code)
                self.assertFalse(path.exists())
                self.assertEqual(list(Path(temporary).iterdir()), [])

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")), "Real media tools required")
    def test_motion_generator_enforces_small_temporary_ceiling(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "oversized.mp4"
            with self.assertRaises(MediaError):
                generate_motion_fixture(fixture_manifest(7)["shots"][0], path,
                    limits=replace(DEFAULT_LIMITS, max_temporary_bytes=1024))
            self.assertFalse(path.exists())
            self.assertEqual(list(Path(temporary).iterdir()), [])


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")), "Real offline media tools are required")
class MediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.directory = Path(cls.temp.name)
        cls.fixtures = {}
        with patch("socket.socket", side_effect=AssertionError("Network forbidden in the offline media suite")):
            for count in (2, 4, 7):
                directory = cls.directory / f"case_{count}"
                summary = run_fixture(directory, count=count, silent=count == 2)
                store = V3Store(Store(directory / "workspace"), TrustedScope("offline_fixture", "default"))
                asset_store = AssetStore(store)
                assets = {key: asset_store.get(revision) for key, revision in store.completed_assets(summary["run_id"]).items()}
                cls.fixtures[count] = {"directory": directory, "summary": summary, "store": store,
                    "asset_store": asset_store, "assets": assets,
                    "manifest": json.loads((directory / "manifest.json").read_text()),
                    "timeline": read_timeline(directory / "timeline.json"),
                    "evidence": json.loads((directory / "verification.json").read_text())}

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.work = tempfile.TemporaryDirectory(dir=self.directory)
        self.addCleanup(self.work.cleanup)
        self.path = Path(self.work.name)
        self.fixture = self.fixtures[7]

    def assert_media_error(self, code, function, *args, **kwargs):
        with self.assertRaises(MediaError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn(str(self.directory), json.dumps(caught.exception.to_dict()))

    def compile(self, manifest=None, assets=None):
        return compile_timeline(manifest or self.fixture["manifest"], assets=assets or self.fixture["assets"], asset_store=self.fixture["asset_store"])

    def test_real_worker_exports_two_four_seven_unequal_shots_at_same_duration(self):
        for count, fixture in self.fixtures.items():
            with self.subTest(shots=count):
                run = fixture["store"].get_run(fixture["summary"]["run_id"])
                self.assertEqual(run["state"], "review")
                self.assertEqual(sum(node["kind"] == "video" for node in run["nodes"]), count)
                self.assertFalse(run["production_qualified"])
                self.assertFalse(run["provider_dispatch_authorized"])
                report = fixture["evidence"]
                self.assertEqual(report["technical_status"], "pass")
                self.assertEqual(report["video"]["frame_count"], 720)
                self.assertEqual((report["video"]["width"], report["video"]["height"]), (720, 1280))
                self.assertEqual((report["video"]["fps_num"], report["video"]["fps_den"]), (30, 1))
                self.assertGreater(len({entry["duration_frames"] for entry in fixture["timeline"]["video"]}), 1)
                self.assertGreater(report["motion_evidence"]["unique_samples"], 2)
                self.assertEqual(report["artifact_sha256"], sha256_file(fixture["directory"] / "export.mp4"))
                self.assertEqual(report["creative_status"], "not_reviewed")
                with fixture["store"].legacy.tx(False) as cx:
                    self.assertEqual(cx.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)
                    self.assertEqual(cx.execute("SELECT COUNT(*) FROM budget_records").fetchone()[0], 0)

    def test_source_24fps_duration_is_preserved_and_only_output_is_30fps(self):
        fixture = self.fixtures[2]
        for entry in fixture["timeline"]["video"]:
            source = fixture["assets"][entry["asset_id"]].metadata
            self.assertEqual((source["width"], source["height"]), (720, 1280))
            self.assertEqual((source["fps_num"], source["fps_den"]), (24, 1))
            self.assertEqual(Fraction(source["frame_count"], 24), Fraction(entry["duration_frames"], 30))
        self.assertEqual(fixture["timeline"]["diagnostics"][0]["code"], "NORMALIZE_FRAME_RATE")

    def test_fully_silent_run_mutes_native_tones_and_has_no_speech_node(self):
        fixture = self.fixtures[2]
        self.assertEqual(fixture["timeline"]["audio_policy"], "fully_silent")
        self.assertEqual(fixture["evidence"]["audio"]["peak_sample"], 0)
        self.assertFalse(any(node["kind"] == "audio" for node in fixture["store"].get_run(fixture["summary"]["run_id"])["nodes"]))
        self.assertTrue(all(fixture["assets"][entry["asset_id"]].metadata["native_audio_streams"] == 1 for entry in fixture["timeline"]["video"]))

    def test_snapshot_mix_evidence_from_completed_offline_worker_without_rewriting_history(self):
        for count, sound in ((2, "fully_silent"), (7, "external_narration")):
            fixture = self.fixtures[count]
            store = fixture["store"]
            assets = fixture["asset_store"]
            run_id = fixture["summary"]["run_id"]
            prior = store.completed_assets(run_id)
            graph = store.get_run(run_id)
            verification = assets.get(prior["_verification"])
            with patch("socket.socket", side_effect=AssertionError("Offline mix must not use a network")):
                report = inspect_scoped_offline_mix(
                    run_id, asset_store=assets, include_true_peak=True)
            self.assertEqual(report["schema_version"], "cutline.offline-mix-evidence.v2")
            peak = report["mix"]["true_peak"]
            self.assertTrue(report["mix"]["true_peak_measured"])
            self.assertEqual(peak["program_samples_per_channel"], 720 * 1600)
            self.assertEqual(peak["meter_flush_samples_per_channel"], 4800)
            if count == 2:
                self.assertEqual(peak["per_channel_linear_milli_full_scale"], [0, 0])
                self.assertEqual(peak["per_channel_milli_dbtp"], [None, None])
                self.assertEqual(peak["full_scale_status"], "below_meter_resolution")
            else:
                self.assertTrue(all(0 < n < 1000 for n in peak["per_channel_linear_milli_full_scale"]))
                self.assertTrue(all(n < 0 for n in peak["per_channel_milli_dbtp"]))
                self.assertEqual(peak["full_scale_status"], "below_full_scale")
            self.assertEqual(report["report_sha256"],
                             digest_json({k: v for k, v in report.items() if k != "report_sha256"}))
            self.assertEqual(report["audio_policy"], sound)
            self.assertEqual(report["native_audio_policy"], "mute_all")
            self.assertEqual(report["artifacts"]["_verification"]["sha256"], verification.sha256)
            self.assertEqual(report["artifacts"]["_render"]["sha256"], fixture["evidence"]["artifact_sha256"])
            with store.tx(False) as cx:
                for pinned in report["artifacts"].values():
                    witness = cx.execute(
                        "SELECT t.run_id,t.request_digest,t.state FROM v3_assets a "
                        "JOIN v3_attempts t ON t.id=a.producer_attempt_id WHERE a.revision_id=?",
                        (pinned["revision_id"],)).fetchone()
                    self.assertEqual(tuple(witness), (run_id, pinned["producer_request_sha256"], "completed"))
            self.assertEqual(report["mix"]["program_samples_per_channel"], 720 * 1600)
            if count == 2:
                self.assertEqual(report["mix"]["loudness"]["status"], "not_assessed_digital_silence")
                self.assertEqual(report["mix"]["sample_peaks_s16"], [0, 0])
                self.assertEqual(report["mix"]["placements"][0]["status"], "quiet_within_full_silence_tolerance")
            else:
                self.assertEqual(report["mix"]["loudness"]["status"], "measured")
                self.assertTrue(all(v > 0 for v in report["mix"]["sample_peaks_s16"]))
                self.assertEqual([p["status"] for p in report["mix"]["placements"]],
                    ["signal_present_not_transcribed", "quiet_within_interior_tolerance"])
            self.assertFalse(report["provider_dispatch_authorized"])
            self.assertEqual(report["creative_quality"], "not_assessed")
            self.assertEqual(store.completed_assets(run_id), prior)
            self.assertEqual(store.get_run(run_id), graph)
            self.assertEqual(assets.get(verification.revision_id), verification)
            with store.legacy.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

    def test_completed_worker_wrapper_prepares_original_scoped_narration_without_writes(self):
        fixture = self.fixtures[7]
        store, assets = fixture["store"], fixture["asset_store"]
        run_id = fixture["summary"]["run_id"]
        saved_run = store.get_run(run_id)
        saved_revision = store.load_revision(run_id).digest
        asset_map = store.completed_assets(run_id)
        retained = {logical: assets.get(asset_map[logical])
                    for logical in ("voice", "_timeline", "_render", "_captions", "_verification")}
        scratch = assets.private_directory("work")
        scratch_before = set(scratch.iterdir())
        retained_timeline = read_timeline(assets.path(retained["_timeline"], verify=True))
        plan = compile_offline_mix_plan(retained_timeline)
        placements = [w for w in plan["windows"] if w["kind"] == "narration"]
        self.assertEqual([w["placement_id"] for w in placements], ["voice_placement"])
        speech = placements[0]

        with patch("socket.socket", side_effect=AssertionError("No fixture network")):
            got = prepare_scoped_fixture_speech(run_id, "voice_placement", asset_store=assets)
        self.assertEqual(got.timeline_sha256, retained["_timeline"].metadata["timeline_digest"])
        self.assertEqual(got.plan_sha256, plan["plan_sha256"])
        self.assertEqual(got.prepared.source, retained["voice"])
        self.assertEqual(got.prepared.original_wav, assets.path(retained["voice"], verify=True).read_bytes())
        self.assertIn(got.normalized_samples_per_channel, {speech["resampled_count_min"], speech["resampled_count_max"]})
        self.assertTrue(1 < got.normalized_peak_s16 <= plan["gain_policy"]["sample_peak_ceiling_s16"])
        assembled = assemble_offline_fixture_pcm(retained_timeline, {"voice_placement": got.prepared})
        start = speech["output_samples"][0] * 4
        end = start + got.normalized_samples_per_channel * 4
        self.assertEqual(assembled.samples_per_channel, retained_timeline["duration_frames"] * 1600)
        self.assertEqual(assembled.pcm_s16le[start:end], got.prepared.normalized_pcm_s16le)
        self.assertFalse(any(assembled.pcm_s16le[:start]))
        self.assertFalse(any(assembled.pcm_s16le[end:]))

        foreign = AssetStore(V3Store(Store(self.path / "foreign"), TrustedScope("offline_other_fixture", "default")))
        # A different genuine scoped store cannot resolve the same run, and an
        # intentional-silence placement cannot be prepared as speech.
        with patch("cutline.v3.offline_native_speech.ToolRunner.run", side_effect=AssertionError("Unexpected media tool")):
            self.assert_media_error("MIX_EVIDENCE_RUN", prepare_scoped_fixture_speech, run_id, "voice_placement",
                                    asset_store=foreign)
            self.assert_media_error("MIX_PREP_WINDOW", prepare_scoped_fixture_speech, run_id, "quiet_placement",
                                    asset_store=assets)
            # Fault inject only the original input reader. Keep the actual graph
            # and durable artifacts untouched, and require the wrapper to hold
            # before invoking FFmpeg even if a read returns different PCM bytes.
            from cutline.v3.offline_native_speech import _read_verified as verified_reader

            def mismatched_original(asset_store, asset, **limits):
                data = verified_reader(asset_store, asset, **limits)
                if asset.revision_id == retained["voice"].revision_id:
                    return data[:-1] + bytes([data[-1] ^ 1])
                return data

            with patch("cutline.v3.offline_native_speech._read_verified", side_effect=mismatched_original):
                self.assert_media_error("MIX_PREP_SOURCE", prepare_scoped_fixture_speech, run_id, "voice_placement",
                                        asset_store=assets)

        self.assertEqual(store.get_run(run_id), saved_run)
        self.assertEqual(store.load_revision(run_id).digest, saved_revision)
        self.assertEqual(store.completed_assets(run_id), asset_map)
        for logical, original in retained.items():
            current = assets.get(asset_map[logical])
            self.assertEqual(current, original)
            self.assertEqual(sha256_file(assets.path(current, verify=True)), original.sha256)
        self.assertEqual(set(scratch.iterdir()), scratch_before)

    def test_measured_narration_crosses_cuts_and_ends_before_explicit_silence(self):
        for count in (4, 7):
            timeline = self.fixtures[count]["timeline"]
            speech = timeline["audio"][0]
            self.assertEqual(speech["kind"], "narration")
            self.assertGreaterEqual(sum(0 < entry["start_frame"] < speech["duration_frames"] for entry in timeline["video"]), 3)
            self.assertEqual(timeline["audio"][-1]["kind"], "silence")
            self.assertLess(Fraction(speech["sample_count"], speech["sample_rate"]), 24)
            self.assertGreater(self.fixtures[count]["evidence"]["audio"]["peak_sample"], 0)

    def test_captions_use_measured_utterance_windows_and_never_claim_words(self):
        timeline = self.fixture["timeline"]
        self.assertEqual(timeline["caption_status"], "measured_utterance_windows")
        self.assertEqual(len(timeline["captions"]), 4)
        self.assertFalse(self.fixture["evidence"]["captions"]["word_alignment"])
        speech = timeline["audio"][0]
        self.assertLessEqual(timeline["captions"][-1]["end_ms"], Fraction(speech["sample_count"] * 1000, speech["sample_rate"]) + 1)
        self.assertEqual((self.fixture["directory"] / "captions.vtt").read_text(), webvtt(timeline))

    def test_sentence_boundaries_preserve_abbreviations_numbers_and_repeated_words(self):
        self.assertEqual(utterances('Dr. Lee counts 3.14 units. "Go, go!" Then wait.'), ('Dr. Lee counts 3.14 units.', '"Go, go!"', 'Then wait.'))
        self.assert_media_error("SPEECH_TEXT", utterances, "")

    def test_two_measured_segments_share_one_shot_with_mixed_rates_and_channels(self):
        fixture = self.fixtures[2]
        manifest = copy.deepcopy(fixture["manifest"])
        assets = dict(fixture["assets"])
        manifest["audio"], manifest["timeline"]["audio"] = [], []
        cursor = 0
        for index, text in enumerate(("The curtain moves.", "The leaves sway.")):
            logical = f"utterance_{index}"
            original = self.path / f"voice_{index}.wav"
            metadata = synthesize_offline(text, original)
            source = original
            if index:
                source = self.path / "stereo44100.wav"
                ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-i", str(original), "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", str(source)], cwd=self.path)
                metadata = probe_audio(source)  # No invented alignment on this new derivative.
            assets[logical] = fixture["asset_store"].ingest(source, asset_id=logical, kind="audio", metadata=metadata, provenance="synthetic_offline")
            frames = math.ceil(Fraction(metadata["sample_count"] * 30, metadata["sample_rate"]))
            manifest["audio"].append({"id": logical, "kind": "narration", "text": text, "planned_duration_frames": frames, "measured_duration_frames": None, "depends_on": []})
            manifest["timeline"]["audio"].append({"id": f"placement_{index}", "audio_id": logical, "start_frame": cursor, "duration_frames": frames, "source_in_frame": 0})
            cursor += frames
        self.assertLess(cursor, manifest["timeline"]["video"][0]["duration_frames"])
        manifest["audio"].append({"id": "quiet", "kind": "silence", "text": "", "planned_duration_frames": 720 - cursor, "measured_duration_frames": None, "depends_on": []})
        manifest["timeline"]["audio"].append({"id": "quiet_placement", "audio_id": "quiet", "start_frame": cursor, "duration_frames": 720 - cursor, "source_in_frame": 0})
        timeline = compile_timeline(manifest, assets=assets, asset_store=fixture["asset_store"]).to_dict()
        self.assertEqual(timeline["caption_status"], "inconclusive")
        mixed = mix_audio(timeline, assets, fixture["asset_store"], self.path / "mix.wav")
        self.assertEqual((mixed["sample_rate"], mixed["channels"], mixed["sample_count"]), (48000, 2, 720 * 1600))
        self.assertEqual(mixed["clipped_samples"], 0)

    def test_timeline_digest_is_repeatable_and_defensive(self):
        first, second = self.compile(), self.compile()
        self.assertEqual(first.digest, second.digest)
        mutable = first.to_dict()
        mutable["video"].clear()
        self.assertEqual(len(first.to_dict()["video"]), 7)
        self.assertEqual(first.digest, self.fixture["evidence"]["timeline_digest"])

    def test_missing_or_forged_measurement_is_held(self):
        assets = dict(self.fixture["assets"])
        del assets["shot_0"]
        self.assert_media_error("TIMELINE_ASSET", self.compile, assets=assets)
        assets = dict(self.fixture["assets"])
        metadata = assets["shot_0"].metadata
        metadata["frame_count"] += 1
        assets["shot_0"] = replace(assets["shot_0"], metadata_json=json.dumps(metadata))
        # The durable AssetStore may reject a forged record before probing.
        with self.assertRaises(Conflict):
            self.compile(assets=assets)

    def test_short_video_fails_without_freeze_padding(self):
        manifest = copy.deepcopy(self.fixture["manifest"])
        manifest["timeline"]["video"][0]["source_in_frame"] = 1
        self.assert_media_error("VIDEO_SHORT", self.compile, manifest)

    def test_audio_mismatch_and_unverified_speech_trims_hold(self):
        manifest = copy.deepcopy(self.fixture["manifest"])
        manifest["timeline"]["audio"][0]["duration_frames"] -= 60
        manifest["timeline"]["audio"][1]["start_frame"] -= 60
        manifest["timeline"]["audio"][1]["duration_frames"] += 60
        self.assert_media_error("SPEECH_TIMING_HOLD", self.compile, manifest)
        manifest = copy.deepcopy(self.fixture["manifest"])
        manifest["timeline"]["audio"][0]["source_in_frame"] = 1
        self.assert_media_error("SPEECH_TRIM_UNVERIFIED", self.compile, manifest)

    def test_minimum_is_optional_and_distinct_from_target(self):
        manifest = copy.deepcopy(self.fixture["manifest"])
        manifest["duration_policy"]["target_frames"] = 900
        self.assertEqual(self.compile(manifest).to_dict()["duration_frames"], 720)
        manifest["duration_policy"]["minimum_frames"] = 900
        self.assert_media_error("TIMELINE_DURATION", self.compile, manifest)

    def test_invalid_coverage_unknown_modes_and_caption_boundaries(self):
        for mutate in (lambda t: t["video"][1].update(start_frame=-1),
                       lambda t: t["audio"][0].update(kind="ambience"),
                       lambda t: t.update(schema_version="future.timeline"),
                       lambda t: t["captions"][-1].update(end_ms=24000),
                       lambda t: t.update(caption_status="pass\n\nforged cue")):
            timeline = copy.deepcopy(self.fixture["timeline"])
            mutate(timeline)
            with self.assertRaises(MediaError):
                validate_timeline(timeline)

    def test_unaligned_caption_source_is_inconclusive_and_text_is_escaped(self):
        timeline = copy.deepcopy(self.fixture["timeline"])
        timeline["captions"][0]["text"] = '<script>"x" & $(secret)</script>'
        text = webvtt(timeline)
        self.assertIn("&lt;script&gt;", text)
        self.assertNotIn("<script>", text)
        from cutline.v3.timeline import _caption_cues
        self.assertEqual(_caption_cues(None, SCRIPT, timeline["audio"][0]), ([], "inconclusive"))

    def test_corrupt_video_audio_wrong_extension_and_symlink_are_rejected(self):
        corrupt = self.path / "wrong.mp4"
        corrupt.write_bytes(b"not video even though named mp4")
        self.assert_media_error("VIDEO_CONTAINER", probe_video, corrupt)
        corrupt.write_bytes((self.fixture["directory"] / "export.mp4").read_bytes()[:8192])
        with self.assertRaises(MediaError):
            probe_video(corrupt)
        source = self.fixture["asset_store"].path(self.fixture["assets"]["voice"])
        audio = self.path / "short.wav"
        audio.write_bytes(source.read_bytes()[:-4000])
        self.assert_media_error("AUDIO_TRUNCATED", probe_audio, audio)
        alias = self.path / "alias.wav"
        alias.symlink_to(source)
        self.assert_media_error("MEDIA_PATH", probe_audio, alias)
        self.assert_media_error("LOCAL_PATH_REQUIRED", probe_video, "https://example.invalid/video.mp4")

    def test_audio_byte_and_sample_limits_and_clipping_measurement(self):
        path = self.path / "clipped.wav"
        with wave.open(str(path), "wb") as output:
            output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            output.writeframes(b"\xff\x7f" * 16000)
        self.assertEqual(probe_audio(path)["clipped_samples"], 16000)
        self.assert_media_error("MEDIA_SIZE", probe_audio, path, limits=replace(DEFAULT_LIMITS, max_input_bytes=100))
        self.assert_media_error("AUDIO_DURATION", probe_audio, path, limits=replace(DEFAULT_LIMITS, max_duration_seconds=0))

    def test_disk_and_process_failure_preserve_existing_assets(self):
        hashes = {key: asset.sha256 for key, asset in self.fixture["assets"].items()}
        destination = self.path / "unpublished.mp4"
        with patch("cutline.v3.media_probe.shutil.disk_usage", return_value=shutil._ntuple_diskusage(1, 1, 0)):
            self.assert_media_error("MEDIA_DISK_SPACE", render_timeline, self.fixture["timeline"], assets=self.fixture["assets"], asset_store=self.fixture["asset_store"], destination=destination)
        self.assertFalse(destination.exists())
        self.assertEqual(hashes, {key: asset.sha256 for key, asset in self.fixture["assets"].items()})
        with patch("cutline.v3.media_probe.shutil.which", return_value=None):
            self.assert_media_error("TOOL_UNAVAILABLE", ToolRunner().run, "ffmpeg", ["-version"], cwd=self.path)

    def test_tool_timeout_cancellation_and_output_limits_are_bounded(self):
        args = ["-nostdin", "-v", "error", "-re", "-f", "lavfi", "-i", "testsrc2=size=16x16:rate=1", "-t", "10", "-f", "null", "-"]
        self.assert_media_error("MEDIA_TIMEOUT", ToolRunner().run, "ffmpeg", args, cwd=self.path, timeout=0.2)
        self.assert_media_error("MEDIA_CANCELLED", ToolRunner(cancelled=lambda: True).run, "ffmpeg", ["-version"], cwd=self.path)
        self.assert_media_error("TOOL_OUTPUT_LIMIT", ToolRunner(limits=replace(DEFAULT_LIMITS, max_tool_output_bytes=16)).run, "ffmpeg", ["-version"], cwd=self.path)
        self.assert_media_error("MEDIA_TOOL_FAILED", ToolRunner().run, "ffmpeg", ["-v", "error", "-definitely_invalid_fake_secret_option"], cwd=self.path)
        self.assert_media_error("TEMPORARY_LIMIT", ToolRunner().run, "ffmpeg", ["-version"], cwd=self.path, file_limit=0)

    def test_variable_frame_rate_and_extreme_dimensions_are_explicit_holds(self):
        runner = ToolRunner()
        variable = self.path / "variable.mp4"
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x240:rate=24:duration=3",
            "-vf", "select='not(eq(mod(n,3),1))'", "-fps_mode", "vfr", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2", str(variable)], cwd=self.path)
        self.assert_media_error("VIDEO_RATE", probe_video, variable)
        wide = self.path / "extreme.mp4"
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=5000x8:r=24:d=1", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2", str(wide)], cwd=self.path)
        self.assert_media_error("VIDEO_DIMENSIONS", probe_video, wide)

    def test_malicious_filename_is_only_a_file_argument(self):
        source = self.fixture["directory"] / "export.mp4"
        named = self.path / "$(touch PWNED);'quote'.mp4"
        shutil.copyfile(source, named)
        self.assertEqual(probe_video(named)["frame_count"], 720)
        self.assertFalse((self.path / "PWNED").exists())

    def test_frozen_and_missing_audio_exports_fail_actual_validation(self):
        runner = ToolRunner()
        frozen = self.path / "frozen.mp4"
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=720x1280:r=30:d=24",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "24", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2", "-c:a", "aac", "-f", "mp4", str(frozen)], cwd=self.path, timeout=45)
        self.assert_media_error("FROZEN_EXPORT", validate_export, frozen, self.fixtures[2]["timeline"])
        no_audio = self.path / "no-audio.mp4"
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-i", str(self.fixture["directory"] / "export.mp4"), "-map", "0:v:0", "-c:v", "copy", "-an", str(no_audio)], cwd=self.path)
        self.assert_media_error("EXPORT_AUDIO_PROFILE", validate_export, no_audio, self.fixture["timeline"])

    def test_export_rejects_real_profile_and_truncation_derivatives(self):
        fixture = self.fixtures[2]
        original = fixture["directory"] / "export.mp4"
        original_sha = sha256_file(original)
        timeline = fixture["timeline"]
        runner = ToolRunner()
        # All derivatives live outside the retained workspace. Fixed paths,
        # pinned input demuxer and local file-only protocol keep the witness
        # independent of user filenames, input discovery and remote resources.
        base = ["-nostdin", "-v", "error", "-n", "-threads", "2",
                "-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0",
                "-use_absolute_path", "0", "-i", str(original), "-map", "0:v:0", "-map", "0:a:0",
                "-c:v", "copy"]
        short = self.path / "short-export.mp4"
        runner.run("ffmpeg", [*base, "-c:a", "copy", "-t", "23", "-f", "mp4", str(short)], cwd=self.path)
        self.assertLess(probe_video(short)["frame_count"], timeline["duration_frames"])
        self.assert_media_error("EXPORT_VIDEO_PROFILE", validate_export, short, timeline)

        mono = self.path / "mono-export.mp4"
        runner.run("ffmpeg", [*base, "-c:a", "aac", "-ar", "48000", "-ac", "1", "-f", "mp4", str(mono)], cwd=self.path)
        measured = probe_video(mono)
        self.assertEqual(measured["frame_count"], timeline["duration_frames"])
        self.assertEqual((measured["audio_sample_rate"], measured["audio_channels"]), (48000, 1))
        self.assert_media_error("EXPORT_AUDIO_PROFILE", validate_export, mono, timeline)

        truncated = self.path / "truncated-export.mp4"
        with original.open("rb") as input_media:
            with truncated.open("xb") as output_media:
                # Preserve the MP4 signature and leading fast-start metadata,
                # but not the original media payload or final frame coverage.
                output_media.write(input_media.read(8_192))
        self.assertEqual(truncated.read_bytes()[4:8], b"ftyp")
        with self.assertRaises(MediaError):
            validate_export(truncated, timeline)
        self.assertEqual(sha256_file(original), original_sha)

    def test_cancel_during_final_decode_hides_candidate_then_resume_reuses_it(self):
        fixture = self.fixtures[2]
        store = fixture["store"]
        # Prebind observed immutable sources from the baseline run. Neither
        # this candidate nor its deliberate interruption can mutate them.
        bindings = {item["id"]: fixture["assets"][item["id"]].revision_id for item in fixture["manifest"]["shots"]}
        built = compile_execution(json.dumps(fixture["manifest"]), capabilities=offline_profiles(),
                                  scope=store.scope, asset_bindings=bindings)
        self.assertTrue(built.valid, built.issues)
        previous_id = fixture["summary"]["run_id"]
        previous = store.artifact_for_run(previous_id, "_render")
        previous_bytes = fixture["asset_store"].path(fixture["asset_store"].get(previous), verify=True)
        previous_sha = sha256_file(previous_bytes)
        run_id = store.create(built.revision, request_id="cancel-during-verify")
        api = V3API(store.legacy, store.scope, enabled=True)
        worker = Worker(store, handlers=offline_handlers())
        for _ in range(len(built.revision.nodes)):
            if store.artifact_for_run(run_id, "_render") and store.artifact_for_run(run_id, "_captions"):
                break
            self.assertTrue(worker.tick(run_id))
        candidate = store.artifact_for_run(run_id, "_render")
        before_cancel = store.completed_assets(run_id)
        self.assertIsNotNone(candidate)
        self.assertIsNotNone(store.artifact_for_run(run_id, "_captions"))
        self.assertIsNone(store.artifact_for_run(run_id, "_verification"))
        self.assertFalse(api.run(run_id)["exports"])

        decoded = []
        native_run = ToolRunner.run

        def interrupt_after_strict_decode(runner, tool, arguments, **kwargs):
            result = native_run(runner, tool, arguments, **kwargs)
            # This patch is active only on the actual verify node, after the
            # render already completed. Let the real strict full decode finish
            # and interrupt before any sampled evidence can be published.
            if tool == "ffmpeg" and "-xerror" in arguments and arguments[-3:] == ["-f", "null", "-"]:
                decoded.append(True)
                store.cancel(run_id)
            return result

        with patch.object(ToolRunner, "run", new=interrupt_after_strict_decode):
            self.assertTrue(worker.tick(run_id))
        self.assertEqual(decoded, [True])
        self.assertEqual(store.get_run(run_id)["state"], "cancelled")
        self.assertEqual(store.completed_assets(run_id), before_cancel)
        self.assertFalse(api.run(run_id)["exports"])
        with self.assertRaises(APIError) as caught:
            api.artifact(run_id, candidate)
        self.assertEqual((caught.exception.status, caught.exception.code), (404, "EXPORT_UNAVAILABLE"))
        self.assertEqual(api.artifact(previous_id, previous).sha256, previous_sha)

        reopened = V3Store(Store(store.legacy.root, require_existing=True), store.scope)
        reopened.resume(run_id)
        Worker(reopened, handlers=offline_handlers()).run_until_idle(run_id)
        after = V3API(reopened.legacy, reopened.scope, enabled=True)
        self.assertEqual(after.run(run_id)["state"], "review")
        verification_id = reopened.artifact_for_run(run_id, "_verification")
        self.assertIsNotNone(verification_id)
        self.assertEqual({key: value for key, value in reopened.completed_assets(run_id).items()
                          if key != "_verification"}, before_cancel)
        self.assertEqual(reopened.artifact_for_run(run_id, "_render"), candidate)
        for logical, revision in bindings.items():
            self.assertEqual(reopened.artifact_for_run(run_id, logical), revision)
        self.assertNotEqual(candidate, previous)
        with self.assertRaises(APIError) as wrong_run:
            after.artifact(run_id, previous)
        self.assertEqual(wrong_run.exception.code, "EXPORT_UNAVAILABLE")
        verification = json.loads(after.artifact(run_id, verification_id).path.read_text())
        self.assertEqual(verification["artifact_sha256"], after.artifact(run_id, candidate).sha256)
        self.assertEqual((verification["technical_status"], verification["creative_status"]), ("pass", "not_reviewed"))
        self.assertEqual(after.artifact(previous_id, previous).sha256, sha256_file(previous_bytes))
        self.assertEqual(sha256_file(previous_bytes), previous_sha)
        self.assertFalse(after.run(run_id)["provider_dispatch_authorized"])
        with reopened.legacy.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT COUNT(*) FROM budget_records").fetchone()[0], 0)

    def test_changed_revision_and_existing_export_are_not_overwritten(self):
        timeline = copy.deepcopy(self.fixture["timeline"])
        timeline["source_hashes"]["shot_0"] = "0" * 64
        destination = self.path / "existing.mp4"
        destination.write_bytes(b"previous approved bytes")
        self.assert_media_error("RENDER_REVISION", render_timeline, timeline, assets=self.fixture["assets"], asset_store=self.fixture["asset_store"], destination=destination)
        self.assertEqual(destination.read_bytes(), b"previous approved bytes")

    def test_resume_after_source_commit_reuses_original_revision(self):
        directory = self.path / "restart"
        store = V3Store(Store(directory), TrustedScope("offline_fixture", "default"))
        compilation = compile_execution(json.dumps(fixture_manifest(2)), capabilities=offline_profiles(), scope=store.scope)
        self.assertTrue(compilation.valid)
        run_id = store.create(compilation.revision, request_id="restart")
        worker = Worker(store, handlers=offline_handlers())
        self.assertTrue(worker.tick(run_id))
        before = store.completed_assets(run_id)
        self.assertEqual(set(before), {"shot_0"})
        restarted = V3Store(Store(directory), store.scope)
        Worker(restarted, handlers=offline_handlers()).run_until_idle(run_id)
        self.assertEqual(restarted.get_run(run_id)["state"], "review")
        self.assertEqual(restarted.completed_assets(run_id)["shot_0"], before["shot_0"])
        self.assertEqual(next(node for node in restarted.get_run(run_id)["nodes"] if node["node_id"] == "video:shot_0")["generation"], 1)

    def test_conditioning_is_explicitly_unsupported(self):
        shot = copy.deepcopy(self.fixture["manifest"]["shots"][0])
        shot["generation"]["mode"] = "reference_to_video"
        self.assert_media_error("CONDITIONING_UNSUPPORTED", generate_motion_fixture, shot, self.path / "never.mp4")
        self.assertFalse((self.path / "never.mp4").exists())


if __name__ == "__main__":
    unittest.main()
