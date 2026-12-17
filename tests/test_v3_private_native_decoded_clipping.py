"""Hosted-only decoded AAC clipping at the real private claim gate (#87)."""
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.api import APIError, V3API
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.hard_cut_native_waveform import observe_private_waveform
from cutline.v3.media_probe import MediaError, ToolRunner, probe_audio, probe_video
from cutline.v3.private_claimed_export import (private_narrated_native_handlers, reopen_private_claimed_export)
from cutline.v3.private_narrated_revision import compile_private_narrated_export
from cutline.v3.registry import offline_profiles
from cutline.v3.speech import compile_speech
from cutline.v3.speech_media import synthesize_pinned_fixture
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from tools.v3_caption_phrase_packet import PHRASES
from tools.v3_render_fixture import fixture_manifest


_FRAMES = 450
_CUT = 224
_PROGRAM = _FRAMES * 1600
_DISCRETE_CLIP = 32_767


def _manifest(phrase, spoken):
    draft = fixture_manifest(2)
    draft["duration_policy"].update(target_frames=_FRAMES, minimum_frames=_FRAMES)
    draft["timeline"].update(duration_frames=_FRAMES)
    draft["timeline"]["video"][0].update(start_frame=0, duration_frames=_CUT)
    draft["timeline"]["video"][1].update(start_frame=_CUT, duration_frames=_FRAMES - _CUT)
    draft["audio"], draft["timeline"]["audio"] = [], []
    cursor = 0
    for name, kind, text, frames in (("before", "silence", "", 200),
                                      ("voice", "narration", phrase, spoken),
                                      ("after", "silence", "", 250 - spoken)):
        draft["audio"].append({"id": name, "kind": kind, "text": text, "planned_duration_frames": frames,
                               "measured_duration_frames": None, "depends_on": []})
        draft["timeline"]["audio"].append({"id": name + "_placement", "audio_id": name, "start_frame": cursor,
                                           "duration_frames": frames, "source_in_frame": 0})
        cursor += frames
    return draft


def _make_visual(directory, logical, code):
    # Real independently seen boundary marks, plus moving synthetic footage.
    bright = {0, 2, 3, 6 + code, *(11 + n for n in range(5) if n != code)}
    boxes = [f"drawbox=x={352 + (i % 4) * 4}:y={632 + (i // 4) * 4}:"
             f"w=4:h=4:color={'white' if i in bright else 'black'}:t=fill" for i in range(16)]
    boxes.append("drawbox=x=80:y=360:w=110:h=110:color=white:t=fill:enable='lt(mod(t,1),0.5)'")
    path = directory / (logical + ".mp4")
    ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
        "color=c=gray:size=720x1280:rate=30:duration=8", "-an", "-vf", ",".join(boxes),
        "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-crf", "18", "-bf", "0",
        "-pix_fmt", "yuv420p", "-video_track_timescale", "15360", path.name], cwd=directory, timeout=45)
    return path


def _int16_peak(pcm):
    return max(abs(value) for (value,) in struct.iter_unpack("<h", pcm))


@unittest.skipUnless(all(shutil.which(name) for name in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires the hosted native media toolchain")
class PrivateNativeDecodedClippingHostedTest(unittest.TestCase):
    def test_clipped_actual_aac_cannot_complete_render_or_reach_verify(self):
        network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        root = Path(self.enterContext(TemporaryDirectory()))
        scope = TrustedScope("owner", "default")
        legacy = Store(root / "workspace", allow_legacy_key=False)
        store = V3Store(legacy, scope, private_narrated_worker=True)
        assets = AssetStore(store)
        _, phrase = PHRASES[0]
        seed = root / "length-probe.wav"
        sizing = synthesize_pinned_fixture(compile_speech("voice", phrase), seed, audio_id="voice", text=phrase)
        spoken = -(-sizing["sample_count"] * 30 // sizing["sample_rate"])
        self.assertTrue(_CUT - 200 < spoken < 250)
        seed.unlink()  # the real Worker must produce its own pinned Flite take
        bindings = {}
        original = {}
        for logical, code in (("shot_0", 4), ("shot_1", 1)):
            path = _make_visual(root, logical, code)
            asset = assets.ingest(path, asset_id=logical, kind="video", metadata=probe_video(path),
                                  provenance="synthetic_offline")
            bindings[logical] = asset.revision_id
            original[logical] = asset
        compilation = compile_private_narrated_export(canonical(_manifest(phrase, spoken)),
            capabilities=offline_profiles(), scope=scope, asset_bindings=bindings)
        self.assertTrue(compilation.valid, compilation.issues)
        run = store.create(compilation.revision, request_id="native-decoded-aac-clipping")
        actual_run = ToolRunner.run
        observed, injected, rendered, verify = [], [], [], []
        handlers = private_narrated_native_handlers()
        actual_render, actual_verify = handlers["render"], handlers["verify"]

        def only_final_encode(runner, tool, args, **kwargs):
            argv = tuple(args)
            if tool == "ffmpeg" and argv[-1] == "candidate.mp4" and "-c:a" in argv and "mixed.wav" in argv:
                self.assertNotIn("-af", argv)
                self.assertEqual(argv[argv.index("-c:a") + 1], "aac")
                mixed = probe_audio(kwargs["cwd"] / "mixed.wav", limits=runner.limits)
                self.assertEqual((mixed["sample_rate"], mixed["channels"], mixed["sample_count"],
                                  mixed["clipped_samples"]), (48_000, 2, _PROGRAM, 0))
                self.assertGreater(mixed["nonzero_samples"], 0)
                self.assertTrue(0 < mixed["peak_sample"] < _DISCRETE_CLIP)
                # A deliberately broken final encoder gain, on floating
                # samples only; neither the pinned raw audio nor the sealed
                # original reference WAV nor any clock can be changed.
                gain = (4 * 32_768 + mixed["peak_sample"] - 1) // mixed["peak_sample"]
                self.assertTrue(1 < gain <= 1024)
                at = argv.index("-c:a")
                argv = (*argv[:at], "-af", f"volume={gain}:precision=float", *argv[at:])
                injected.append(mixed["peak_sample"])
            return actual_run(runner, tool, argv, **kwargs)

        def inspect_without_changing_verdict(reference, decoded, **kwargs):
            clock = kwargs["audio_clock"]
            self.assertEqual((kwargs["planned_samples"], kwargs["policy"]), (_PROGRAM, "external_narration"))
            self.assertEqual(len(reference), _PROGRAM * 4)
            self.assertTrue(_PROGRAM * 4 <= len(decoded) <= (_PROGRAM + 1024) * 4)
            self.assertEqual(_int16_peak(reference), injected[0])
            self.assertEqual(_int16_peak(decoded), clock.decoded_peak)
            self.assertGreaterEqual(clock.decoded_peak, _DISCRETE_CLIP)
            # Read the actual held native samples but invoke the real guard;
            # there is no invented decoder, observation, or failure return.
            facts = observe_private_waveform(reference, decoded, **kwargs)
            observed.append((facts.outcome, facts.reason, clock.decoded_peak))
            return facts

        def record_render(context, destination):
            try:
                return actual_render(context, destination)
            except MediaError as held:
                rendered.append((context.claim.attempt_id, held.code, held.message))
                raise

        def record_verify(context, destination):
            verify.append(context.claim.attempt_id)
            return actual_verify(context, destination)

        handlers["render"], handlers["verify"] = record_render, record_verify
        with patch.object(ToolRunner, "run", only_final_encode), patch(
                "cutline.v3.hard_cut_native_waveform.observe_private_waveform", inspect_without_changing_verdict):
            Worker(store, handlers=handlers).run_until_idle(run)

        view = store.get_run(run)
        self.assertEqual(view["state"], "hold", view)
        self.assertIn("FINAL_WAVEFORM_HELD", view["public_error"])
        self.assertEqual(len(injected), 1)
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0][:2], ("mismatch", "decoded_clipping"))
        render_attempt, code, detail = rendered[0]
        self.assertEqual((len(rendered), code), (1, "FINAL_WAVEFORM_HELD"))
        self.assertIn("decoded_clipping", detail)
        self.assertEqual(verify, [])
        self.assertIsNone(store.artifact_for_run(run, "_render"))
        self.assertIsNone(store.artifact_for_run(run, "_verification"))
        self.assertIsNone(reopen_private_claimed_export(store, run, render_attempt))
        with store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_attempts WHERE run_id=? AND node_id='verify:export'",
                                        (run,)).fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        with self.assertRaises(APIError) as inaccessible:
            V3API(legacy, scope, enabled=True).run(run)
        self.assertEqual(inaccessible.exception.code, "RUN_UNAVAILABLE")
        for logical, asset in original.items():
            self.assertEqual(store.artifact_for_run(run, logical), asset.revision_id)
            assets.path(asset, verify=True)
        raw_asset = assets.get(store.artifact_for_run(run, "voice"))
        raw = probe_audio(assets.path(raw_asset, verify=True))
        self.assertEqual(raw["clipped_samples"], 0)
        self.assertGreater(raw["nonzero_samples"], 0)
        for logical in ("_timeline", "_captions"):
            assets.path(assets.get(store.artifact_for_run(run, logical)), verify=True)
        network.assert_not_called()
