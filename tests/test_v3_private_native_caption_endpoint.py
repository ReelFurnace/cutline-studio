"""Hosted actual mux clock against a current retained authored sidecar (#87)."""
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.api import APIError, V3API
from cutline.v3.assets import AssetStore
from cutline.v3.caption_alignment import pinned_webvtt
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.media_probe import MediaError, ToolRunner, probe_video, sha256_file
from cutline.v3.private_claimed_export import (_load, private_narrated_native_handlers, reopen_private_claimed_export)
from cutline.v3.private_narrated_revision import compile_private_narrated_export
from cutline.v3.registry import offline_profiles
from cutline.v3.speech import compile_speech
from cutline.v3.speech_media import synthesize_pinned_fixture
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from test_v3_private_native_decoded_clipping import _make_visual
from tools.v3_caption_phrase_packet import PHRASES
from tools.v3_render_fixture import fixture_manifest


_FRAMES = 450
_SHORT_FRAMES = 448
_CUT = 224
_VIDEO_TIMESCALE = 15_360
_FRAME_TICKS = 512
_AUDIO_SAMPLES = _FRAMES * 1600


def _late_narration(phrase, spoken_frames):
    draft = fixture_manifest(2)
    draft["duration_policy"].update(target_frames=_FRAMES, minimum_frames=_FRAMES)
    draft["timeline"].update(duration_frames=_FRAMES)
    draft["timeline"]["video"][0].update(start_frame=0, duration_frames=_CUT)
    draft["timeline"]["video"][1].update(start_frame=_CUT, duration_frames=_FRAMES - _CUT)
    pause = _FRAMES - spoken_frames
    draft["audio"], draft["timeline"]["audio"] = [], []
    for name, kind, text, first, frames in (("before", "silence", "", 0, pause),
                                            ("voice", "narration", phrase, pause, spoken_frames)):
        draft["audio"].append({"id": name, "kind": kind, "text": text, "planned_duration_frames": frames,
                               "measured_duration_frames": None, "depends_on": []})
        draft["timeline"]["audio"].append({"id": name + "_placement", "audio_id": name, "start_frame": first,
                                           "duration_frames": frames, "source_in_frame": 0})
    return draft


@unittest.skipUnless(all(shutil.which(name) for name in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires the hosted native media toolchain")
class PrivateNativeCaptionEndpointHostedTest(unittest.TestCase):
    def test_retained_sidecar_fits_exact_media_but_shortened_final_video_is_held(self):
        network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        root = Path(self.enterContext(TemporaryDirectory()))
        legacy = Store(root / "workspace", allow_legacy_key=False)
        scope = TrustedScope("owner", "default")
        store = V3Store(legacy, scope, private_narrated_worker=True)
        assets = AssetStore(store)
        _, phrase = PHRASES[0]
        seed = root / "length-probe.wav"
        meta = synthesize_pinned_fixture(compile_speech("voice", phrase), seed, audio_id="voice", text=phrase)
        spoken_frames = -(-meta["sample_count"] * 30 // meta["sample_rate"])
        self.assertTrue(24 < spoken_frames < 250)
        seed.unlink()  # Each real run synthesizes its own immutable raw take.
        bindings = {}
        for name, code in (("shot_0", 4), ("shot_1", 1)):
            path = _make_visual(root, name, code)
            asset = assets.ingest(path, asset_id=name, kind="video", metadata=probe_video(path),
                                  provenance="synthetic_offline")
            bindings[name] = asset.revision_id
        compiled = compile_private_narrated_export(canonical(_late_narration(phrase, spoken_frames)),
            capabilities=offline_profiles(), scope=scope, asset_bindings=bindings)
        self.assertTrue(compiled.valid, compiled.issues)

        good = self._execute(store, compiled.revision, "caption-endpoint-current", shortened=False)
        bad = self._execute(store, compiled.revision, "caption-endpoint-short-video", shortened=True)
        self.assertNotEqual(good["captions"].revision_id, bad["captions"].revision_id)
        self.assertEqual((good["captions"].sha256, good["raw"].sha256, good["cue_ms"], good["mix_sha256"]),
                         (bad["captions"].sha256, bad["raw"].sha256, bad["cue_ms"], bad["mix_sha256"]))
        self.assertLess(bad["video_ms"], bad["cue_ms"], bad)
        self.assertLessEqual(good["cue_ms"], good["video_ms"], good)
        self.assertLess(good["video_ms"] - good["cue_ms"], Fraction(1000, 30) + 1, good)
        with store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        network.assert_not_called()

    def _execute(self, store, revision, request_id, *, shortened):
        run = store.create(revision, request_id=request_id)
        worker = Worker(store, handlers=private_narrated_native_handlers())
        assets = worker.assets
        render, = (node for node in revision.nodes if node.kind == "render")
        verify, = (node for node in revision.nodes if node.kind == "verify")
        original_run = ToolRunner.run
        facts, parents, render_holds = [], [], []

        def pinned_assets():
            bound = store.completed_assets(run)
            names = ("shot_0", "shot_1", "voice", "_timeline", "_captions")
            keep = {name: assets.get(bound[name]) for name in names}
            for asset in keep.values():
                assets.path(asset, verify=True)
            return keep

        def actual_output_clock(runner, cwd):
            args = ["-v", "error", "-threads", "1", "-protocol_whitelist", "file", "-f", "mov",
                    "-enable_drefs", "0", "-use_absolute_path", "0"]
            streams = json.loads(original_run(runner, "ffprobe", [*args, "-show_entries",
                "stream=codec_type,time_base,start_pts,duration_ts", "-of", "json", "candidate.mp4"],
                cwd=cwd, timeout=20))["streams"]
            video, audio = streams
            self.assertEqual((video["codec_type"], video["time_base"], video["start_pts"]),
                             ("video", "1/15360", 0))
            self.assertEqual((audio["codec_type"], audio["time_base"], audio["start_pts"], audio["duration_ts"]),
                             ("audio", "1/48000", 0, _AUDIO_SAMPLES))
            frames = json.loads(original_run(runner, "ffprobe", [*args, "-select_streams", "v:0", "-show_frames",
                "-show_entries", "frame=best_effort_timestamp,duration,pkt_duration", "-of", "json", "candidate.mp4"],
                cwd=cwd, timeout=40))["frames"]
            count = _SHORT_FRAMES if shortened else _FRAMES
            self.assertEqual([frame["best_effort_timestamp"] for frame in frames],
                             [index * _FRAME_TICKS for index in range(count)])
            lengths = {frames[-1][key] for key in ("duration", "pkt_duration") if frames[-1].get(key) is not None}
            self.assertEqual(lengths, {_FRAME_TICKS})
            endpoint = frames[-1]["best_effort_timestamp"] + _FRAME_TICKS
            self.assertEqual(endpoint, video["duration_ts"])
            return Fraction(endpoint * 1000, _VIDEO_TIMESCALE)

        def final_encode(runner, tool, args, **kwargs):
            argv = tuple(args)
            if tool != "ffmpeg" or argv[-1] != "candidate.mp4" or "mixed.wav" not in argv or "-c:a" not in argv:
                return original_run(runner, tool, argv, **kwargs)
            retained = pinned_assets()
            timeline = json.loads(assets.path(retained["_timeline"], verify=True).read_bytes())
            sidecar = assets.path(retained["_captions"], verify=True).read_bytes()
            self.assertEqual(hashlib.sha256(sidecar).hexdigest(), retained["_captions"].sha256)
            self.assertEqual(sidecar, pinned_webvtt(timeline).encode("utf-8"))
            self.assertEqual(retained["_captions"].metadata["caption_delivery"]["coverage"], "complete")
            cue, = timeline["captions"]
            self.assertEqual(timeline["duration_frames"], _FRAMES)
            mix = kwargs["cwd"] / "mixed.wav"
            original_mix = sha256_file(mix)
            if shortened:
                index = argv.index("-filter_complex") + 1
                chain = argv[index]
                suffix = ",settb=1/30,setpts=N[outv]"
                self.assertTrue(chain.endswith(suffix))
                # Real video-only loss of the last two frames. Audio and all
                # source/caption bytes and independently committed pins stay fixed.
                short = chain[:-len(suffix)] + f",trim=end_frame={_SHORT_FRAMES}" + suffix
                argv = (*argv[:index], short, *argv[index + 1:])
            result = original_run(runner, tool, argv, **kwargs)
            self.assertEqual(sha256_file(mix), original_mix)
            seen = actual_output_clock(runner, kwargs["cwd"])
            if shortened:
                self.assertLess(seen, cue["end_ms"])
            else:
                self.assertLessEqual(cue["end_ms"], seen)
            parents.append(retained)
            facts.append({"video_ms": seen, "cue_ms": cue["end_ms"], "mix_sha256": original_mix,
                          "raw": retained["voice"], "captions": retained["_captions"]})
            return result  # Real validator sees the actual bytes; no test verdict or clock is passed.

        native_render = worker.handlers["render"]

        def record_render(context, destination):
            try:
                return native_render(context, destination)
            except MediaError as failure:
                render_holds.append((context.claim.attempt_id, failure.code))
                raise

        worker.handlers["render"] = record_render
        with patch.object(ToolRunner, "run", final_encode):
            worker.run_until_idle(run)
        state = store.get_run(run)
        self.assertEqual(len(facts), 1, state["public_error"])
        self.assertEqual(pinned_assets(), parents[0])
        with store.tx(False) as cx:
            attempts = cx.execute("SELECT node_id,id,state FROM v3_attempts WHERE run_id=? "
                                  "AND node_id IN (?,?) ORDER BY rowid", (run, render.node_id, verify.node_id)).fetchall()
            if shortened:
                render_attempt, = attempts
                self.assertEqual((render_attempt[0], render_attempt[2]), (render.node_id, "failed"))
                self.assertEqual(render_holds, [(render_attempt[1], "NATIVE_MUX_VIDEO_CLOCK")])
                self.assertIsNone(_load(cx, render_attempt[1]))
            else:
                self.assertEqual([(row[0], row[2]) for row in attempts],
                                 [(render.node_id, "completed"), (verify.node_id, "completed")])
        if shortened:
            self.assertEqual(state["state"], "hold", state["public_error"])
            self.assertIn("NATIVE_MUX_VIDEO_CLOCK", state["public_error"])
            self.assertIsNone(store.artifact_for_run(run, "_render"))
            self.assertIsNone(store.artifact_for_run(run, "_verification"))
            with self.assertRaises(APIError) as unavailable:
                V3API(store.legacy, store.scope, enabled=True).run(run)
            self.assertEqual(unavailable.exception.code, "RUN_UNAVAILABLE")
        else:
            self.assertEqual(state["state"], "review", state["public_error"])
            receipt = reopen_private_claimed_export(store, run, attempts[1][1])
            self.assertIsNotNone(receipt)
            self.assertEqual(receipt["assets"]["_captions"]["asset_revision_id"], facts[0]["captions"].revision_id)
            self.assertEqual(receipt["measurements"]["caption_clock"]["last_cue_end_ms"], facts[0]["cue_ms"])
            self.assertEqual(receipt["measurements"]["video_end_ticks"], _FRAMES * _FRAME_TICKS)
            self.assertFalse(receipt["publication_authorized"])
        return facts[0]
