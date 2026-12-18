"""The actual private worker holds missing late narration in a valid native mux."""
from hashlib import sha256
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.hard_cut_final_waveform import observe_private_waveform
from cutline.v3.media_probe import MediaError, ToolRunner, probe_video
from cutline.v3.private_claimed_export import private_narrated_native_handlers, reopen_private_claimed_export
from cutline.v3.private_narrated_revision import compile_private_narrated_export
from cutline.v3.registry import offline_profiles
from cutline.v3.speech import compile_speech
from cutline.v3.speech_media import synthesize_pinned_fixture
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from test_v3_private_native_decoded_clipping import _CUT, _PROGRAM, _int16_peak, _make_visual, _manifest
from tools.v3_caption_phrase_packet import PHRASES


_RATE, _WINDOW, _RMS = 48_000, 960, 512
_VOICE_START = 200 * 1600


def _energy(pcm, start):
    left = right = 0
    for a, b in struct.iter_unpack("<hh", pcm[start * 4:(start + _WINDOW) * 4]):
        left += a * a
        right += b * b
    return left, right


@unittest.skipUnless(all(shutil.which(name) for name in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires the hosted native media toolchain")
class PrivateNativeLostLateSpeechHostedTest(unittest.TestCase):
    def test_lost_final_active_speech_holds_same_clock_private_native_mux(self):
        network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        root = Path(self.enterContext(TemporaryDirectory()))
        scope = TrustedScope("owner", "default")
        store = V3Store(Store(root / "workspace", allow_legacy_key=False), scope, private_narrated_worker=True)
        assets = AssetStore(store)
        _, phrase = PHRASES[0]
        seed = root / "length-probe.wav"
        sizing = synthesize_pinned_fixture(compile_speech("voice", phrase), seed, audio_id="voice", text=phrase)
        spoken = -(-sizing["sample_count"] * 30 // sizing["sample_rate"])
        self.assertTrue(_CUT - 200 < spoken < 250)
        seed.unlink()  # Actual worker synthesizes and retains its own take.
        originals = {}
        for logical, code in (("shot_0", 4), ("shot_1", 1)):
            path = _make_visual(root, logical, code)
            originals[logical] = assets.ingest(path, asset_id=logical, kind="video",
                metadata=probe_video(path), provenance="synthetic_offline")
        compilation = compile_private_narrated_export(canonical(_manifest(phrase, spoken)),
            capabilities=offline_profiles(), scope=scope,
            asset_bindings={logical: asset.revision_id for logical, asset in originals.items()})
        self.assertTrue(compilation.valid, compilation.issues)
        run = store.create(compilation.revision, request_id="native-lost-late-speech")
        actual_run = ToolRunner.run
        injected, observed, held_render, reached_verify = [], [], [], []
        handlers = private_narrated_native_handlers()
        actual_render, actual_verify = handlers["render"], handlers["verify"]

        def final_mux_only(runner, tool, args, **kwargs):
            argv = tuple(args)
            if tool == "ffmpeg" and argv[-1] == "candidate.mp4" and "-c:a" in argv and "mixed.wav" in argv:
                self.assertNotIn("-af", argv)
                self.assertEqual(argv[argv.index("-c:a") + 1], "aac")
                with wave.open(str(kwargs["cwd"] / "mixed.wav"), "rb") as source:
                    self.assertEqual((source.getframerate(), source.getnchannels(), source.getsampwidth(),
                                      source.getnframes()), (_RATE, 2, 2, _PROGRAM))
                    pcm = source.readframes(_PROGRAM)
                self.assertEqual(len(pcm), _PROGRAM * 4)
                self.assertTrue(0 < _int16_peak(pcm) < 32_767)
                end = _VOICE_START + spoken * 1600
                first = -(-_VOICE_START // _WINDOW) * _WINDOW
                threshold = _WINDOW * _RMS ** 2
                energetic = [(start, energies) for start in range(first, end - _WINDOW + 1, _WINDOW)
                             if min(energies := _energy(pcm, start)) >= threshold]
                self.assertTrue(energetic, "The real mixed narration must contain measurable windows")
                late, _ = energetic[-1]
                self.assertGreater(late, _VOICE_START + (end - _VOICE_START) // 2)
                # Keep full informative windows on both sides, away from the
                # volume transition and AAC frame boundaries. Don't infer a
                # word boundary or mute an already quiet end of the take.
                cut = late - 5 * _WINDOW
                early = max(((start, energies) for start, energies in energetic
                             if start + _WINDOW + 5 * _WINDOW <= cut),
                            key=lambda entry: min(entry[1]), default=None)
                self.assertIsNotNone(early, "Need intact speech energy before the injected loss")
                self.assertEqual(cut * 100 % _RATE, 0)
                at = argv.index("-c:a")
                time = f"{cut // _RATE}.{cut % _RATE * 100 // _RATE:02d}"
                argv = (*argv[:at], "-af", f"volume=0:precision=float:enable='gte(t,{time})'", *argv[at:])
                injected.append((sha256(pcm).hexdigest(), early[0], late))
            return actual_run(runner, tool, argv, **kwargs)

        def inspect_native_waveform(reference, decoded, **kwargs):
            self.assertEqual(len(injected), 1)
            pinned_mix, early, late = injected[0]
            clock = kwargs["audio_clock"]
            self.assertEqual(kwargs["reference_pcm_sha256"], pinned_mix)
            self.assertEqual(sha256(reference).hexdigest(), pinned_mix)
            self.assertEqual((kwargs["planned_samples"], kwargs["policy"]), (_PROGRAM, "external_narration"))
            self.assertEqual((len(reference), clock.audio_codec, clock.audio_rate, clock.audio_channels,
                              clock.audio_first_sample, clock.audio_clock),
                             (_PROGRAM * 4, "aac", _RATE, 2, 0, "continuous"))
            self.assertEqual(len(decoded), 4 * clock.audio_samples)
            self.assertTrue(_PROGRAM <= clock.audio_samples <= _PROGRAM + 1024)
            self.assertEqual(_int16_peak(decoded), clock.decoded_peak)
            self.assertTrue(0 < clock.decoded_peak < 32_767)
            for keep, mute, heard_keep, heard_mute in zip(_energy(reference, early), _energy(reference, late),
                    _energy(decoded, early), _energy(decoded, late), strict=True):
                self.assertGreaterEqual(keep, _WINDOW * _RMS ** 2)
                self.assertGreaterEqual(mute, _WINDOW * _RMS ** 2)
                self.assertGreaterEqual(4 * heard_keep, keep)
                self.assertLess(4 * heard_mute, mute)
            facts = observe_private_waveform(reference, decoded, **kwargs)
            observed.append((facts.outcome, facts.reason))
            return facts

        def record_render(context, destination):
            try:
                return actual_render(context, destination)
            except MediaError as error:
                held_render.append((context.claim.attempt_id, error.code, error.message))
                raise

        def record_verify(context, destination):
            reached_verify.append(context.claim.attempt_id)
            return actual_verify(context, destination)

        handlers["render"], handlers["verify"] = record_render, record_verify
        with patch.object(ToolRunner, "run", final_mux_only), patch(
                "cutline.v3.hard_cut_native_waveform.observe_private_waveform", inspect_native_waveform):
            Worker(store, handlers=handlers).run_until_idle(run)

        self.assertEqual(observed, [("mismatch", "active_window_mismatch")])
        self.assertEqual(len(held_render), 1)
        attempt, reason, detail = held_render[0]
        self.assertEqual(reason, "FINAL_WAVEFORM_HELD")
        self.assertIn("active_window_mismatch", detail)
        state = store.get_run(run)
        self.assertEqual(state["state"], "hold", state)
        self.assertIn("FINAL_WAVEFORM_HELD", state["public_error"])
        self.assertEqual(reached_verify, [])
        self.assertIsNone(store.artifact_for_run(run, "_render"))
        self.assertIsNone(store.artifact_for_run(run, "_verification"))
        self.assertIsNone(reopen_private_claimed_export(store, run, attempt))
        for logical, asset in originals.items():
            self.assertEqual(store.artifact_for_run(run, logical), asset.revision_id)
            assets.path(asset, verify=True)
        for logical in ("voice", "_timeline", "_captions"):
            assets.path(assets.get(store.artifact_for_run(run, logical)), verify=True)
        with store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_attempts WHERE run_id=? AND node_id='verify:export'",
                                        (run,)).fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        network.assert_not_called()
