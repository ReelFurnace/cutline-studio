"""Hosted ordinary Worker verification of actual mux defects and authored controls."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import APIError
from cutline.v3.assets import AssetStore
from cutline.v3.audio import synthesize_offline
from cutline.v3.execution import TrustedScope, canonical, compile_execution
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.media_probe import MediaError, ToolRunner, probe_video, sha256_file
from cutline.v3.motion_preview import MotionPreviewAPI
from cutline.v3.ordinary_export_evidence import _scan_fence, video_placement_filters
from cutline.v3.registry import offline_profiles
from cutline.v3.render import validate_export
from cutline.v3.store import V3Store
from cutline.v3.timeline import read_timeline
from tools.v3_render_fixture import fixture_manifest


_FRAMES, _CUT = 450, 224
_FIRST, _LAST = 81, 84
_PHRASE = "The morning light is falling softly across the quiet room. Now count one thousand twenty four."
_LOCAL = ["-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]
_VIDEO = ["-c:v", "libx264", "-threads:v", "1", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p",
          "-video_track_timescale", "15360", "-fps_mode", "passthrough"]
_AUTHORED = ("drawbox=x=32:y=80:w=480:h=900:color=white:t=fill:enable='gte(n,64)*lt(mod(n,2),1)',"
             "drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:enable='lt(n,48)'")


def _ffmpeg(root, args):
    ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-threads", "1", "-filter_threads", "1",
                               "-filter_complex_threads", "1", *args],
                     cwd=root, timeout=65, file_limit=20 * 1024 * 1024)


def _visual(root, logical, color, fps):
    name = root / (logical + ".mp4")
    _ffmpeg(root, ["-f", "lavfi", "-i", f"color=c={color}:size=720x1280:rate={fps}:duration=8",
                   "-map", "0:v:0", "-vf", _AUTHORED, "-an", *_VIDEO, str(name)])
    return name


def _manifest(narration_frames):
    data = deepcopy(fixture_manifest(2))
    data["duration_policy"].update(target_frames=_FRAMES, minimum_frames=_FRAMES)
    data["timeline"]["duration_frames"] = _FRAMES
    data["timeline"]["video"][0].update(start_frame=0, duration_frames=_CUT)
    data["timeline"]["video"][1].update(start_frame=_CUT, duration_frames=_FRAMES - _CUT, source_in_frame=11)
    data["audio"], data["timeline"]["audio"] = [], []
    start = 0
    for logical, kind, frames, phrase in (("intro_silence", "silence", 180, ""),
        ("voice", "narration", narration_frames, _PHRASE),
        ("ending_silence", "silence", _FRAMES - 180 - narration_frames, "")):
        assert frames > 0
        data["audio"].append({"id": logical, "kind": kind, "text": phrase, "planned_duration_frames": frames,
                              "measured_duration_frames": None, "depends_on": []})
        data["timeline"]["audio"].append({"id": logical + "_placement", "audio_id": logical, "start_frame": start,
                                          "duration_frames": frames, "source_in_frame": 0})
        start += frames
    return data


def _variant(root, good, fault, audio_from):
    destination = root / (fault + ".mp4")
    args = [*_LOCAL, "-i", str(good)]
    if fault == "black":
        args += ["-map", "0:v:0", "-map", "0:a:0", "-vf",
                 f"drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:enable='between(n,{_FIRST},{_LAST})'",
                 *_VIDEO, "-c:a", "copy"]
    elif fault == "held":
        args += ["-filter_complex", "[0:v]split[seen][keep];"
                 f"[seen][keep]freezeframes=first={_FIRST}:last={_LAST}:replace={_FIRST - 1}[v]",
                 "-map", "[v]", "-map", "0:a:0", *_VIDEO, "-c:a", "copy"]
    elif fault == "late":
        args += ["-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy",
                 "-af", f"volume=0:enable='gte(t,{audio_from:.6f})'", "-c:a", "aac", "-b:a", "128k"]
    else:
        raise AssertionError("Use one explicit checked contrast per export")
    _ffmpeg(root, [*args, "-movflags", "+faststart", str(destination)])
    return destination


class OrdinaryCoverageFenceTest(unittest.TestCase):
    def test_cpu_scan_uses_time_bounded_polling_and_catches_cancel_and_timeout(self):
        now, calls = [0.0], []
        cancelled = [False]

        def state():
            calls.append(now[0])
            return cancelled[0]

        with patch("cutline.v3.ordinary_export_evidence.time.monotonic", side_effect=lambda: now[0]):
            check = _scan_fence(SimpleNamespace(deadline=1.0, cancelled=state))
            check(force=True)
            for _ in range(1024):
                check()
            self.assertEqual(calls, [0.0])
            now[0] = .126
            check()
            self.assertEqual(calls, [0.0, .126])
            cancelled[0] = True
            now[0] = .26
            with self.assertRaises(MediaError) as cancelled_poll:
                check()
            self.assertEqual(cancelled_poll.exception.code, "MEDIA_CANCELLED")
            now[0] = 1.0
            with self.assertRaises(MediaError) as timeout:
                check()
            self.assertEqual(timeout.exception.code, "MEDIA_TIMEOUT")


@unittest.skipUnless(all(shutil.which(name) for name in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native media")
class OrdinaryExportCoverageHostedTest(unittest.TestCase):
    def test_brief_visual_contradictions_and_lost_late_audio_cannot_open_exports(self):
        network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"PATH": os.environ.get("PATH", os.defpath),
            "CUTLINE_V3_OFFLINE": "1", "CUTLINE_ENABLE_LIVE": "0", "CUTLINE_V3_REVIEW_UI": "1"}, clear=True))
        scope = TrustedScope("owner", "default")
        legacy = Store(root / "workspace", allow_legacy_key=False)
        studio = Studio(legacy, "ordinary-export-coverage-fixture")
        store = V3Store(legacy, scope)
        assets = AssetStore(store)
        bindings = {}
        for logical, color, fps in (("shot_0", "gray", 30), ("shot_1", "blue", 24)):
            path = _visual(root, logical, color, fps)
            original = probe_video(path)
            self.assertEqual((original["fps_num"], original["fps_den"]), (fps, 1))
            asset = assets.ingest(path, asset_id=logical, kind="video", metadata=original,
                                  provenance="synthetic_offline")
            bindings[logical] = asset.revision_id
        narration = root / "voice.wav"
        measured = synthesize_offline(_PHRASE, narration)
        voice = assets.ingest(narration, asset_id="voice", kind="audio", metadata=measured,
                              provenance="synthetic_offline")
        bindings["voice"] = voice.revision_id
        frames = -(-measured["sample_count"] * 30 // measured["sample_rate"])
        compiled = compile_execution(canonical(_manifest(frames)), capabilities=offline_profiles(),
                                     scope=scope, asset_bindings=bindings)
        self.assertTrue(compiled.valid, compiled.issues)

        good_run = store.create(compiled.revision, request_id="ordinary-coverage-control")
        command = ToolRunner.run
        render_filters = []

        def observe_filters(runner, tool, args, **kwargs):
            argv = tuple(map(str, args))
            if tool == "ffmpeg" and Path(argv[-1]).name.startswith("segment_") and "-vf" in argv:
                render_filters.append(argv[argv.index("-vf") + 1])
            return command(runner, tool, args, **kwargs)

        with patch.object(ToolRunner, "run", observe_filters):
            WorkspaceWorker(studio, None, "default", legacy).v3.run_until_idle(good_run)
        self.assertEqual(store.get_run(good_run)["state"], "review", store.get_run(good_run)["public_error"])
        # Historical render.py is source-locked. Observe its real filters
        # rather than editing historical code to import a new Verify helper.
        self.assertEqual(render_filters, [video_placement_filters(0, _CUT),
                                          video_placement_filters(11, _FRAMES - _CUT)])
        api = MotionPreviewAPI(legacy, scope, enabled=True, export_technical_status_enabled=True)
        good = assets.get(store.artifact_for_run(good_run, "_render"))
        good_path = assets.path(good, verify=True)
        good_exports = api.run(good_run)["exports"]
        saved = assets.get(store.artifact_for_run(good_run, "_verification"))
        report = json.loads(assets.path(saved, verify=True).read_bytes())
        self.assertEqual(report["source_relative_visual"]["frame_count"], _FRAMES)
        self.assertEqual(report["source_relative_visual"]["minimum_interval_frames"], 3)
        self.assertEqual(report["ordinary_mix_signal"]["status"], "checked_expected_active_windows")
        self.assertGreater(report["ordinary_mix_signal"]["compared_active_windows"], 2)
        self.assertEqual(report["creative_status"], "not_reviewed")
        timeline = read_timeline(assets.path(assets.get(store.artifact_for_run(good_run, "_timeline")), verify=True))
        self.assertEqual(timeline["video"][1]["source_in_frame"], 11)
        self.assertEqual(timeline["source_metadata"]["shot_1"]["fps_num"], 24)

        for fault, code in (("black", "EXPORT_VISUAL_CONTRADICTION"), ("held", "EXPORT_VISUAL_CONTRADICTION"),
                            ("late", "EXPORT_NARRATION_LOSS")):
            with self.subTest(fault=fault):
                variant = _variant(root, good_path, fault, audio_from=6 + frames / 90)
                variant_hash = sha256_file(variant)
                # Characterize the old sampled/presence-only checks, without
                # using them as an export authority.
                old = validate_export(variant, timeline)
                self.assertEqual(old["technical_status"], "pass")
                self.assertGreater(old["audio"]["nonzero_samples"], 0)
                self.assertEqual(old["video"]["frame_count"], _FRAMES)
                run = store.create(compiled.revision, request_id="ordinary-coverage-" + fault)

                def renderer_fault(_context, destination):
                    # Fault at the Render/Verify boundary only. Real Worker
                    # owns output storage, node attempts and Verify handling.
                    shutil.copyfile(variant, destination)
                    return dict(good.metadata)

                worker = WorkspaceWorker(studio, None, "default", legacy).v3
                worker.handlers["render"] = renderer_fault
                worker.run_until_idle(run)
                state = store.get_run(run)
                self.assertEqual(state["state"], "hold", state)
                self.assertTrue(state["public_error"].startswith(code + ":"), state)
                bad = assets.get(store.artifact_for_run(run, "_render"))
                self.assertEqual(bad.sha256, variant_hash)
                self.assertIsNone(store.artifact_for_run(run, "_verification"))
                self.assertEqual(api.run(run)["exports"], [])
                endpoint = f"/api/v3/runs/{run}/export-technical-status"
                status = api.get(endpoint)
                self.assertEqual((status["status"], status["reason"], status["verify_hold"], status["evidence"]),
                                 ("hold", "RUN_HELD", code, None))
                summary = json.dumps(status)
                self.assertNotIn(str(root), summary)
                self.assertNotIn(str(variant_hash), summary)
                self.assertNotIn(_PHRASE, summary)
                with self.assertRaises(APIError) as error:
                    api.artifact(run, bad.revision_id)
                self.assertEqual(error.exception.code, "EXPORT_UNAVAILABLE")
                self.assertEqual(api.run(good_run)["exports"], good_exports)
                self.assertEqual(assets.get(good.revision_id).sha256, sha256_file(good_path))
        for revision_id in bindings.values():
            assets.path(assets.get(revision_id), verify=True)
        with store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        network.assert_not_called()
