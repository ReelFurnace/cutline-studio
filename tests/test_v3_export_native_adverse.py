"""Hosted native adverse output evidence, using real immutable byte fixtures."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import wave
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.api import APIError, V3API
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical, compile_execution
from cutline.v3.hard_cut_commands import plan_hard_cuts
from cutline.v3.hard_cut_native_mux import _inspect_candidate
from cutline.v3.measured_edit import REQUEST_SCHEMA, persist_measured_edit, reopen_measured_edit
from cutline.v3.media_probe import MediaError, ToolRunner, probe_audio, probe_video, sha256_file
from cutline.v3.registry import offline_profiles
from cutline.v3.render import offline_handlers, validate_export
from cutline.v3.speech import compile_speech
from cutline.v3.speech_media import synthesize_pinned_fixture
from cutline.v3.store import V3Store
from cutline.v3.timeline import compile_timeline
from cutline.v3.worker import Worker
from tools.v3_render_fixture import fixture_manifest

_FRAMES = 450
_FIRST = 224
_PROGRAM = _FRAMES * 1600
_FILE_CAP = 12 * 1024 * 1024
_VCODEC = ("-c:v", "libx264", "-threads:v", "1", "-preset", "ultrafast", "-crf", "23", "-bf", "0",
           "-pix_fmt", "yuv420p", "-video_track_timescale", "15360")
_FASTSTART = ("-movflags", "+faststart", "-f", "mp4")
_MOTION = "drawbox=x=80:y=360:w=180:h=180:color=white:t=fill:enable='gte(t,5)*lt(mod(t,1),0.5)'"
_NO_NETWORK = "Native verification fixtures cannot use a network."
_LOCAL_MP4 = ("-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0")


def _ffmpeg(directory, argv):
    ToolRunner().run("ffmpeg", ("-nostdin", "-v", "error", "-n", "-threads", "1", "-filter_threads", "1",
                               *argv), cwd=directory, timeout=65, file_limit=_FILE_CAP)


def _candidate(directory, name, *, color="gray", motion=None):
    argv = ["-f", "lavfi", "-i", f"color=c={color}:size=720x1280:rate=30:duration=15",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-map", "0:v:0", "-map", "1:a:0"]
    if motion is not None:
        argv += ["-vf", motion]
    path = directory / name
    _ffmpeg(directory, [*argv, "-t", "15", *_VCODEC, "-fps_mode:v", "passthrough", "-enc_time_base:v", "1:30",
        "-c:a", "aac", "-ar", "48000", "-ac", "2", *_FASTSTART, path.name])
    return path


def _variant(directory, source, name, *argv):
    result = directory / name
    _ffmpeg(directory, [*_LOCAL_MP4, "-i", source.name, *argv, *_FASTSTART, result.name])
    return result


def _truncated_mdat(source, destination):
    # Preserve ftyp/moov of a fast-start file; cut inside the actual media-data
    # atom rather than disguising a non-MP4 file with a different extension.
    assert 0 < source.stat().st_size < _FILE_CAP
    data = source.read_bytes()
    offset, saw_moov = 0, False
    while offset + 8 <= len(data):
        size = int.from_bytes(data[offset:offset + 4], "big")
        tag = data[offset + 4:offset + 8]
        assert 8 <= size <= len(data) - offset
        if tag == b"mdat":
            assert saw_moov and size > 1024
            destination.write_bytes(data[:offset + size // 2])
            return destination
        saw_moov |= tag == b"moov"
        offset += size
    raise AssertionError("Expected fast-start MP4 with real media-data payload.")


def _manifest(voice=None, text=""):
    draft = fixture_manifest(2)
    draft["duration_policy"].update(target_frames=_FRAMES, minimum_frames=_FRAMES)
    draft["timeline"].update(duration_frames=_FRAMES)
    draft["timeline"]["video"][0].update(start_frame=0, duration_frames=_FIRST)
    draft["timeline"]["video"][1].update(start_frame=_FIRST, duration_frames=_FRAMES - _FIRST)
    speech_frames = 0 if voice is None else -(-voice["sample_count"] * 30 // voice["sample_rate"])
    if voice is not None:
        assert 0 < speech_frames < _FRAMES
    draft["audio"] = []
    draft["timeline"]["audio"] = []
    cursor = 0
    for name, kind, n, wording in (("voice", "narration", speech_frames, text),
                                     ("quiet", "silence", _FRAMES - speech_frames, "")):
        if not n:
            continue
        draft["audio"].append({"id": name, "kind": kind, "text": wording, "planned_duration_frames": n,
                               "measured_duration_frames": None, "depends_on": []})
        draft["timeline"]["audio"].append({"id": name + "_placement", "audio_id": name, "start_frame": cursor,
                                           "duration_frames": n, "source_in_frame": 0})
        cursor += n
    return draft


@unittest.skipUnless(all(shutil.which(name) for name in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires the hosted native media toolchain")
class NativeAdverseExportHostedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name)
        cls.legacy = Store(cls.root / "workspace", allow_legacy_key=False)
        cls.scope = TrustedScope("offline_fixture", "default")
        cls.store = V3Store(cls.legacy, cls.scope)
        cls.assets = AssetStore(cls.store)
        with patch("socket.socket", side_effect=AssertionError(_NO_NETWORK)):
            cls.good = _candidate(cls.root, "moving-with-deliberate-still.mp4", motion=_MOTION)
            meta = probe_video(cls.good)
            cls.sources = {name: cls.assets.ingest(cls.good, asset_id=name, kind="video", metadata=meta,
                                                  provenance="synthetic_offline") for name in ("shot_0", "shot_1")}
            cls.draft = _manifest()
            cls.timeline = compile_timeline(cls.draft, assets=cls.sources, asset_store=cls.assets).to_dict()
            video = [{"id": item["id"], "start_frame": item["start_frame"],
                      "end_frame": item["start_frame"] + item["duration_frames"],
                      "source_id": item["asset_id"], "source_in_frame": item["source_in_frame"], "repeat_of": None,
                      "purpose": "Native QA fixture", "transition": {"kind": "cut", "frames": 0}}
                     for item in cls.timeline["video"]]
            saved, measured = persist_measured_edit(
                {"schema_version": REQUEST_SCHEMA, "duration": cls.draft["duration_policy"],
                 "video": video, "audio": [{"id": "quiet_placement", "kind": "silence", "source_id": None,
                                            "start_frame": 0, "end_frame": _FRAMES, "repeat_of": None,
                                            "purpose": "Intentional silence for this native QA fixture"}],
                 "caption_run_id": None, "sources": {name: {"revision_id": item.revision_id, "sha256": item.sha256}
                                                     for name, item in cls.sources.items()}}, asset_store=cls.assets)
            measured = reopen_measured_edit(saved.revision_id, measured.digest, asset_store=cls.assets)
            cls.recipe = plan_hard_cuts(measured, revision_sizes={item.revision_id: item.size_bytes
                                                                 for item in cls.sources.values()})

    def setUp(self):
        self.network = self.enterContext(patch("socket.socket", side_effect=AssertionError(_NO_NETWORK)))
        self.directory = Path(self.enterContext(TemporaryDirectory(dir=self.root)))
        self.source = self.directory / self.good.name
        shutil.copyfile(self.good, self.source)
        self.source_sha256 = sha256_file(self.source)

    def tearDown(self):
        self.assertEqual(sha256_file(self.source), self.source_sha256)
        for item in self.sources.values():
            self.assets.path(item, verify=True)
        self.network.assert_not_called()

    def _strict(self, candidate):
        # Real plan/limits and actual sealed/decode input; not a fabricated
        # final observation, claimed receipt, or delivery permission.
        provenance = SimpleNamespace(recipe=self.recipe, cwd=self.directory, runner=ToolRunner())
        return _inspect_candidate(provenance, candidate, silent=True)

    def _refuses(self, path, *, app, native=(), timeline=None):
        digest = sha256_file(path)
        with self.assertRaises(MediaError) as problem:
            validate_export(path, self.timeline if timeline is None else timeline)
        self.assertIn(problem.exception.code, app)
        if native:
            with self.assertRaises(MediaError) as strict:
                self._strict(path)
            self.assertIn(strict.exception.code, native)
        self.assertEqual(sha256_file(path), digest)

    def test_landscape_and_missing_aac_are_not_exportable(self):
        wide = _variant(self.directory, self.source, "landscape.mp4",
                        "-map", "0:v:0", "-map", "0:a:0", "-vf", "transpose=1", *_VCODEC,
                        "-fps_mode:v", "passthrough", "-enc_time_base:v", "1:30", "-c:a", "copy")
        wide_meta = probe_video(wide)
        self.assertEqual((wide_meta["width"], wide_meta["height"], wide_meta["frame_count"]), (1280, 720, _FRAMES))
        self._refuses(wide, app={"EXPORT_VIDEO_PROFILE"}, native={"NATIVE_MUX_VIDEO_CLOCK"})
        missing = _variant(self.directory, self.source, "missing-audio.mp4", "-map", "0:v:0", "-c:v", "copy", "-an")
        self.assertEqual(probe_video(missing)["native_audio_streams"], 0)
        self._refuses(missing, app={"EXPORT_AUDIO_PROFILE"}, native={"NATIVE_MUX_STREAMS"})

        # Drive one bad retained result through the *real* Verify handler.
        # Even assuming a renderer emitted it, the app cannot list or serve it.
        frozen = compile_execution(canonical(self.draft), capabilities=offline_profiles(), scope=self.scope,
            asset_bindings={name: item.revision_id for name, item in self.sources.items()})
        self.assertTrue(frozen.valid, frozen.issues)
        run = self.store.create(frozen.revision, request_id="native-adverse-landscape")
        handlers = offline_handlers()

        def retain_invalid(_context, destination):
            shutil.copyfile(wide, destination)
            return wide_meta

        handlers["render"] = retain_invalid
        Worker(self.store, handlers=handlers).run_until_idle(run)
        held = self.store.get_run(run)
        self.assertEqual(held["state"], "hold", held["public_error"])
        self.assertIn("EXPORT_VIDEO_PROFILE", held["public_error"])
        bad_id = self.store.artifact_for_run(run, "_render")
        self.assertIsNotNone(bad_id)
        self.assertIsNone(self.store.artifact_for_run(run, "_verification"))
        self.assertEqual(self.assets.get(bad_id).sha256, sha256_file(wide))
        api = V3API(self.legacy, self.scope, enabled=True)
        self.assertEqual(api.run(run)["exports"], [])
        with self.assertRaises(APIError) as forbidden:
            api.artifact(run, bad_id)
        self.assertEqual(forbidden.exception.code, "EXPORT_UNAVAILABLE")

    def test_shorter_clock_vfr_and_real_mdat_truncation_never_pass(self):
        short = _variant(self.directory, self.source, "short.mp4", "-t", "14", "-map", "0", "-c", "copy")
        self.assertLess(probe_video(short)["frame_count"], _FRAMES)
        self._refuses(short, app={"EXPORT_VIDEO_PROFILE"}, native={"NATIVE_MUX_VIDEO_CLOCK"})

        vfr = _variant(self.directory, self.source, "irregular-pts.mp4", "-map", "0:v:0", "-map", "0:a:0",
                       "-vf", "select='not(eq(n,149))'", *_VCODEC,
                       "-fps_mode:v", "vfr", "-enc_time_base:v", "1:30", "-c:a", "copy")
        observed = ToolRunner().run("ffprobe", ["-v", "error", *_LOCAL_MP4, "-select_streams", "v:0",
            "-show_frames", "-show_entries", "frame=best_effort_timestamp", "-of", "json", vfr.name],
            cwd=self.directory, timeout=30)
        ticks = [int(x["best_effort_timestamp"]) for x in json.loads(observed)["frames"]]
        self.assertEqual(len(ticks), _FRAMES - 1)
        self.assertEqual({b - a for a, b in zip(ticks, ticks[1:])}, {512, 1024})
        self._refuses(vfr, app={"VIDEO_RATE", "VIDEO_TIMESTAMPS"}, native={"NATIVE_MUX_VIDEO_CLOCK"})

        cut = _truncated_mdat(self.source, self.directory / "truncated.mp4")
        self.assertEqual(cut.read_bytes()[:12], self.source.read_bytes()[:12])
        self.assertLess(cut.stat().st_size, self.source.stat().st_size)
        self._refuses(cut, app={"MEDIA_TOOL_FAILED", "VIDEO_DURATION", "VIDEO_TIMESTAMPS", "VIDEO_FRAME_COUNT"},
                      native={"MEDIA_TOOL_FAILED", "NATIVE_MUX_VIDEO_CLOCK"})

    def test_silent_aac_is_not_narration_and_caption_cannot_outlive_output(self):
        phrase = "The morning light is here."
        narration = self.directory / "native-test-voice.wav"
        metadata = synthesize_pinned_fixture(compile_speech("voice", phrase), narration,
                                             audio_id="voice", text=phrase)
        voice = self.assets.ingest(narration, asset_id="voice", kind="audio", metadata=metadata,
                                   provenance="synthetic_offline")
        timeline = compile_timeline(_manifest(metadata, phrase), assets={**self.sources, "voice": voice},
                                    asset_store=self.assets).to_dict()
        self.assertEqual(timeline["audio_policy"], "external_narration")
        self.assertGreater(timeline["source_metadata"]["voice"]["nonzero_samples"], 0)
        self._refuses(self.source, app={"MISSING_NARRATION"}, timeline=timeline)

        bad = deepcopy(timeline)
        bad["captions"] = [{"id": "voice_cue", "asset_id": "voice", "start_ms": 0, "end_ms": 15_001,
                            "text": phrase, "precision": "utterance_window"}]
        self._refuses(self.source, app={"CAPTION_TIMING"}, timeline=bad)
        self.assets.path(voice, verify=True)

    def test_saturated_raw_wav_is_rejected_before_it_can_be_used_as_narration(self):
        # Actual saturated PCM frames, not an invented clipped metadata flag.
        path = self.directory / "raw-clipped.wav"
        with wave.open(str(path), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(48000)
            output.writeframes(b"\xff\x7f\x00\x80" * 24_000)
        meta = probe_audio(path)
        self.assertEqual((meta["sample_count"], meta["clipped_samples"]), (48_000, 48_000))
        asset = self.assets.ingest(path, asset_id="voice", kind="audio", metadata=meta,
                                   provenance="synthetic_offline")
        with self.assertRaises(MediaError) as rejected:
            compile_timeline(_manifest(meta, "This deliberately clipped recording cannot be used."),
                             assets={**self.sources, "voice": asset}, asset_store=self.assets)
        self.assertEqual(rejected.exception.code, "SPEECH_SIGNAL")
        self.assets.path(asset, verify=True)

    def test_static_and_black_whole_outputs_hold_but_deliberate_still_prefix_can_pass(self):
        for color in ("gray", "black"):
            with self.subTest(color=color):
                path = _candidate(self.directory, f"frozen-{color}.mp4", color=color)
                meta = probe_video(path)
                self.assertEqual((meta["width"], meta["height"], meta["frame_count"]), (720, 1280, _FRAMES))
                self._refuses(path, app={"FROZEN_EXPORT"})

        observed = ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", *_LOCAL_MP4, "-i", self.source.name,
            "-map", "0:v:0", "-an", "-vf", "fps=4,scale=16:16,format=gray", "-pix_fmt", "gray",
            "-f", "rawvideo", "-"], cwd=self.directory, timeout=20, output_limit=16_384)
        frames = [observed[i:i + 256] for i in range(0, len(observed), 256)]
        self.assertEqual(len(frames), 60)
        self.assertEqual(len(set(frames[:16])), 1)
        self.assertGreater(len(set(frames[24:])), 1)
        result = validate_export(self.source, self.timeline)
        self.assertEqual((result["technical_status"], result["creative_status"]), ("pass", "not_reviewed"))
        self.assertEqual(result["artifact_sha256"], self.source_sha256)
        self.assertGreater(result["motion_evidence"]["unique_samples"], 1)
        self.assertIn("sampled_variation_only", result["motion_evidence"]["assessment"])
        seal, frames, endpoint, samples, _ = self._strict(self.source)
        self.assertEqual((seal.sha256, frames, endpoint), (self.source_sha256, _FRAMES, _FRAMES * 512))
        self.assertTrue(_PROGRAM <= samples <= _PROGRAM + 1024)
