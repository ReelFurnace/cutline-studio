"""Hosted ordinary Worker verification of actual mux defects and authored controls."""
from copy import deepcopy
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import APIError
from cutline.v3.assets import AssetStore
from cutline.v3.audio import synthesize_offline
from cutline.v3.execution import TrustedScope, canonical, compile_execution
from cutline.v3.export_technical_status import _unassessed_mix_coverage
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.media_probe import MediaError, ToolRunner, probe_audio, probe_video, sha256_file
from cutline.v3.motion_preview import MotionPreviewAPI
from cutline.v3.ordinary_export_evidence import _scan_fence, video_placement_filters
from cutline.v3.quiet_join_execution import compile_ordinary_execution, quiet_join_mix_enabled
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
    elif fault in ("late", "late-window"):
        interval = (f"gte(t,{audio_from:.6f})" if fault == "late"
                    else f"between(t,{audio_from:.6f},{audio_from + .3:.6f})")
        args += ["-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy",
                 "-af", f"volume=0:enable='{interval}'", "-c:a", "aac", "-b:a", "128k"]
    else:
        raise AssertionError("Use one explicit checked contrast per export")
    _ffmpeg(root, [*args, "-movflags", "+faststart", str(destination)])
    return destination


def _take(root, assets, logical, words, *, suffix, opening, weak):
    """Synthetic tone witness with real quiet edge samples and measured cue windows, not speech."""
    path = root / f"{logical}-{suffix}.wav"
    rate, channels = (24_000, 1) if opening else (48_000, 2)
    peak, frequency = (40 if weak else 5_000), (410 if opening else 730)
    pcm = bytearray()
    for i in range(2 * rate):
        if opening and i >= 19 * rate // 10:
            value = 30
        elif not opening and i < rate // 10:
            value = -28
        elif not opening and i >= 19 * rate // 10:
            value = 0
        else:
            value = round(peak * math.sin(math.tau * frequency * i / rate))
        pcm.extend(struct.pack("<h", value) if channels == 1
                   else struct.pack("<hh", value, value * 6 // 7))
    with wave.open(str(path), "wb") as output:
        output.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        output.writeframes(pcm)
    meta = probe_audio(path)
    meta["alignment"] = {"precision": "utterance_window", "method": "offline-flite-measured-utterances-v1",
        "transcript_sha256": sha256(words.encode()).hexdigest(),
        "cues": [{"text": words, "start_sample": 0 if opening else rate // 10, "end_sample": 19 * rate // 10}]}
    return assets.ingest(path, asset_id=logical, kind="audio", metadata=meta, provenance="synthetic_offline")


def _observed_peaks(root, mp4, stem):
    decoded = root / f"{stem}.wav"
    _ffmpeg(root, [*_LOCAL, "-i", str(mp4), "-map", "0:a:0", "-vn", "-ac", "2", "-ar", "48000",
                   "-c:a", "pcm_s16le", str(decoded)])
    windows = (1.50, 3.55, 4.18, 4.23, 4.65)
    with wave.open(str(decoded), "rb") as stream:
        peaks = []
        for second in windows:
            stream.setpos(round(second * 48_000))
            block = stream.readframes(2400)
            assert len(block) == 9600
            peaks.append(max(abs(value) for left, right in struct.iter_unpack("<hh", block)
                                      for value in (left, right)))
    return peaks


def _bound_fixture_tick(timeline, frame, visual, audible):
    """A compiled movie tick, not an absolute container PTS or word alignment."""
    if type(frame) is not int or not 0 <= frame < timeline["duration_frames"]:
        return None
    for kind, source in (("video", visual), ("audio", audible)):
        matches = [clip for clip in timeline[kind]
                   if clip["start_frame"] <= frame < clip["start_frame"] + clip["duration_frames"]
                   and (kind == "video" or clip["kind"] == "narration")]
        if len(matches) != 1 or (matches[0]["asset_id"], matches[0]["asset_revision_id"]) != (
                source.asset_id, source.revision_id):
            return None
        if (timeline["source_revisions"].get(source.asset_id),
                timeline["source_hashes"].get(source.asset_id)) != (source.revision_id, source.sha256):
            return None
    return frame, frame * 1600, (frame + 1) * 1600


def _mixed_export_witness(root, retained, expected, clock):
    """Only for this offline fixture: run both extracts from one checked copy."""
    if (clock is None or len(retained) != expected.size_bytes
            or sha256(retained).hexdigest() != expected.sha256):
        return None
    frame, first, end = clock
    with TemporaryDirectory(prefix="mixed-witness-", dir=root) as scratch:
        copied = Path(scratch) / "fixture.mp4"
        with copied.open("xb") as staged:
            staged.write(retained)
        base = ["-nostdin", "-v", "error", "-xerror", "-threads", "1",
                "-filter_threads", "1", *_LOCAL, "-i", str(copied)]
        runner = ToolRunner()
        rgb = runner.run("ffmpeg", [*base, "-map", "0:v:0", "-an",
            "-vf", rf"select=eq(n\,{frame}),scale=48:80:flags=area,format=rgb24",
            "-frames:v", "1", "-fps_mode", "passthrough", "-threads:v", "1",
            "-f", "rawvideo", "pipe:1"], cwd=scratch, timeout=15, output_limit=12_000)
        pcm = runner.run("ffmpeg", [*base, "-map", "0:a:0", "-vn",
            "-af", f"atrim=start_sample={first}:end_sample={end}",
            "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"],
            cwd=scratch, timeout=15, output_limit=7_000)
    if len(rgb) != 48 * 80 * 3 or len(pcm) != (end - first) * 4:
        return None
    return {"artifact_sha256": expected.sha256, "compiled_frame": frame, "decoded_pcm": (first, end),
            "frame_sha256": sha256(rgb).hexdigest(), "signal_sha256": sha256(pcm).hexdigest(),
            "channel_sums": tuple(sum(rgb[i::3]) for i in range(3)),
            "peak": max(abs(value) for (value,) in struct.iter_unpack("<h", pcm)),
            "word_alignment": False, "factual_authority": None, "human_review": "not_reviewed"}


def _two_takes_manifest():
    data = _manifest(60)
    data["audio"], data["timeline"]["audio"] = [], []
    start = 0
    for logical, kind, frames, phrase in (("intro_quiet", "silence", 30, ""),
        ("first", "narration", 60, "Opening calibration."),
        ("second", "narration", 60, "Closing calibration."),
        ("ending_quiet", "silence", _FRAMES - 150, "")):
        data["audio"].append({"id": logical, "kind": kind, "text": phrase, "planned_duration_frames": frames,
                              "measured_duration_frames": None, "depends_on": []})
        data["timeline"]["audio"].append({"id": logical + "_placement", "audio_id": logical, "start_frame": start,
                                          "duration_frames": frames, "source_in_frame": 0})
        start += frames
    return data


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

    def test_pinned_and_legacy_mixes_report_a_weak_second_take_and_hold_a_real_late_loss(self):
        network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"PATH": os.environ.get("PATH", os.defpath),
            "CUTLINE_V3_OFFLINE": "1", "CUTLINE_ENABLE_LIVE": "0", "CUTLINE_V3_REVIEW_UI": "1"}, clear=True))
        scope = TrustedScope("owner", "default")
        legacy = Store(root / "workspace", allow_legacy_key=False)
        studio = Studio(legacy, "ordinary-multi-coverage-fixture")
        graph = V3Store(legacy, scope)
        assets = AssetStore(graph)
        api = MotionPreviewAPI(legacy, scope, enabled=True, export_technical_status_enabled=True)
        selected = {}
        for logical, color, fps in (("shot_0", "gray", 30), ("shot_1", "blue", 24)):
            path = _visual(root, logical, color, fps)
            item = assets.ingest(path, asset_id=logical, kind="video", metadata=probe_video(path),
                                 provenance="synthetic_offline")
            selected[logical] = item.revision_id
        first = _take(root, assets, "first", "Opening calibration.", suffix="full", opening=True, weak=False)
        weak = _take(root, assets, "second", "Closing calibration.", suffix="quiet", opening=False, weak=True)
        strong = _take(root, assets, "second", "Closing calibration.", suffix="full", opening=False, weak=False)
        manifest = _two_takes_manifest()
        prior = []
        for name, quiet_joins, second in (("legacy-weak", False, weak), ("pinned-weak", True, weak),
                                          ("pinned-active", True, strong)):
            resolved = compile_ordinary_execution(canonical(manifest), capabilities=offline_profiles(), scope=scope,
                quiet_joins=quiet_joins, asset_bindings={**selected, "first": first.revision_id, "second": second.revision_id})
            self.assertTrue(resolved.valid, resolved.issues)
            self.assertEqual(quiet_join_mix_enabled(resolved.revision), quiet_joins)
            run = graph.create(resolved.revision, request_id="ordinary-multi-coverage-" + name)
            WorkspaceWorker(studio, None, "default", legacy).v3.run_until_idle(run)
            state = graph.get_run(run)
            self.assertEqual(state["state"], "review", state["public_error"])
            output = assets.get(graph.artifact_for_run(run, "_render"))
            prior.append((run, output, api.run(run)["exports"]))
            verification = assets.get(graph.artifact_for_run(run, "_verification"))
            record = json.loads(assets.path(verification, verify=True).read_bytes())
            proof = record["ordinary_mix_signal"]
            self.assertEqual(proof["planned_narration_placements"], 2)
            self.assertEqual([x["placement_id"] for x in proof["placements"]], ["first_placement", "second_placement"])
            self.assertEqual([x["asset_revision_id"] for x in proof["placements"]], [first.revision_id, second.revision_id])
            self.assertGreater(proof["placements"][0]["compared_active_windows"], 2)
            self.assertFalse(proof["word_alignment"])
            if quiet_joins:
                mix = output.metadata["verification"]["mix"]["quiet_join_mix"]
                self.assertEqual(mix["joins"][0]["status"], "tapered")
                self.assertNotEqual(mix["original_pcm_sha256"], mix["pcm_sha256"])
                self.assertEqual(proof["reference_mix_version"], "cutline.mix.quiet-joins.v1")
                self.assertEqual(proof["reference_quiet_join_pcm_sha256"], mix["pcm_sha256"])
            else:
                self.assertEqual(proof["reference_mix_version"], "cutline.mix.v1")
                self.assertNotIn("reference_quiet_join_pcm_sha256", proof)
            if second == weak:
                self.assertEqual(proof["status"], "partially_checked_expected_active_windows")
                self.assertEqual(proof["narration_placements_with_active_windows"], 1)
                self.assertEqual((proof["placements"][1]["status"], proof["placements"][1]["compared_active_windows"]),
                                 ("unassessed_no_measurable_window", 0))
                detail = api.get(f"/api/v3/runs/{run}/export-technical-status")
                self.assertEqual(detail["coverage"]["audio"], "mix_windows_partially_assessed")
                self.assertNotIn("second_placement", json.dumps(detail))
                timeline = read_timeline(assets.path(assets.get(graph.artifact_for_run(run, "_timeline")), verify=True))
                changed = deepcopy(record)
                changed["ordinary_mix_signal"]["placements"][1]["asset_revision_id"] = first.revision_id
                self.assertIsNone(_unassessed_mix_coverage(timeline, changed))
            else:
                self.assertEqual(proof["status"], "checked_expected_active_windows")
                self.assertEqual(proof["narration_placements_with_active_windows"], 2)
                self.assertGreater(proof["placements"][1]["compared_active_windows"], 2)
                vivid = assets.path(output, verify=True)
                saved_timeline = assets.get(graph.artifact_for_run(run, "_timeline"))
                timeline = read_timeline(assets.path(saved_timeline, verify=True))
                self.assertEqual(record["artifact_sha256"], output.sha256)
                self.assertEqual(record["timeline_digest"], saved_timeline.sha256)
                self.assertEqual(record["source_revisions"], timeline["source_revisions"])
                self.assertEqual(record["source_hashes"], timeline["source_hashes"])
                self.assertEqual(record["creative_status"], "not_reviewed")
                observed = record["video"]
                self.assertEqual((observed["fps_num"], observed["fps_den"], observed["audio_channels"],
                                  observed["audio_sample_rate"]), (30, 1, 2, 48000))
                visual = assets.get(selected["shot_0"])
                wrong_visual = assets.get(selected["shot_1"])
                for source in (visual, wrong_visual, first):
                    assets.path(source, verify=True)
                opening = timeline["video"][0]
                self.assertEqual((opening["start_frame"], opening["source_in_frame"],
                                  visual.metadata["fps_num"], visual.metadata["fps_den"]), (0, 0, 30, 1))
                # The opening source draws black through frame 47 and starts
                # its flashing overlay at frame 64. Frame 54 is stable gray
                # and lies within the first active tone placement (30–89).
                tick = 54
                clock = _bound_fixture_tick(timeline, tick, visual, first)
                self.assertEqual(clock, (54, 86_400, 88_000))
                self.assertIsNone(_bound_fixture_tick(timeline, tick, wrong_visual, first))
                self.assertIsNone(_bound_fixture_tick(timeline, 90, visual, first))
                self.assertIsNone(_bound_fixture_tick(timeline, timeline["duration_frames"], visual, first))
                stale = deepcopy(timeline)
                stale["source_hashes"][visual.asset_id] = "0" * 64
                self.assertIsNone(_bound_fixture_tick(stale, tick, visual, first))
                with vivid.open("rb") as source:
                    retained = source.read(24 * 1024 * 1024 + 1)
                self.assertLessEqual(len(retained), 24 * 1024 * 1024)
                quiet = _bound_fixture_tick(timeline, 15, visual, first)
                self.assertIsNone(quiet)
                with patch(f"{__name__}.TemporaryDirectory", side_effect=AssertionError("No evidence decode")):
                    self.assertIsNone(_mixed_export_witness(root, retained, output, quiet))
                self.assertIsNone(_mixed_export_witness(root, bytes([retained[0] ^ 1]) + retained[1:], output, clock))
                witness = _mixed_export_witness(root, retained, output, clock)
                self.assertIsNotNone(witness)
                self.assertEqual((witness["artifact_sha256"], witness["compiled_frame"], witness["decoded_pcm"]),
                                 (output.sha256, 54, (86_400, 88_000)))
                # The intended first shot is gray; this checks the decoded frame,
                # not just the placement label or existence of a frame digest.
                channels = witness["channel_sums"]
                self.assertGreater(min(channels), 48 * 80 * 30)
                self.assertLess(max(channels) - min(channels), 48 * 80 * 8)
                self.assertGreater(witness["peak"], 1024)
                self.assertLess(witness["peak"], 32767)
                self.assertFalse(witness["word_alignment"])
                self.assertIsNone(witness["factual_authority"])
                self.assertEqual(witness["human_review"], "not_reviewed")
                damaged = _variant(root, vivid, "late-window", audio_from=4.10)
                damage_metadata = probe_video(damaged)
                self.assertEqual(damage_metadata["frame_count"], _FRAMES)
                intact = _observed_peaks(root, vivid, "two-take-control-clock")
                missing = _observed_peaks(root, damaged, "two-take-late-loss-clock")
                self.assertTrue(all(1024 < peak < 32767 for peak in intact), intact)
                self.assertTrue(all(missing[i] > 1024 for i in (0, 1, 4)), missing)
                self.assertTrue(all(missing[i] < 128 for i in (2, 3)), missing)
                loss_run = graph.create(resolved.revision, request_id="ordinary-multi-coverage-second-drop")

                def after_mux_fault(_context, destination):
                    shutil.copyfile(damaged, destination)
                    return dict(output.metadata)

                worker = WorkspaceWorker(studio, None, "default", legacy).v3
                worker.handlers["render"] = after_mux_fault
                worker.run_until_idle(loss_run)
                result = api.get(f"/api/v3/runs/{loss_run}/export-technical-status")
                self.assertEqual((result["status"], result["verify_hold"], result["evidence"]),
                                 ("hold", "EXPORT_NARRATION_LOSS", None))
                self.assertEqual(api.run(loss_run)["exports"], [])
                self.assertIsNone(graph.artifact_for_run(loss_run, "_verification"))
        for run, item, exports in prior:
            self.assertEqual(api.run(run)["exports"], exports)
            self.assertEqual(sha256_file(assets.path(item, verify=True)), item.sha256)
        with graph.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        network.assert_not_called()
