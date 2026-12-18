"""One selected synthetic narrator over measured native clip speech (#83)."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.hard_cut_final_audio_clock import observe_private_decoded_audio_clock
from cutline.v3.hard_cut_final_waveform import observe_private_waveform
from cutline.v3.hard_cut_native_audio_observer import _audio_probe_args
from cutline.v3.hard_cut_native_normalize import _sealed_bytes
from cutline.v3.media_probe import ToolRunner, probe_video
from cutline.v3.offline_mix_plan import compile_offline_mix_plan
from cutline.v3.offline_native_speech import _prepare_native
from cutline.v3.offline_pcm_assembly import assemble_offline_fixture_pcm
from cutline.v3.private_claimed_export import private_narrated_native_handlers, reopen_private_claimed_export
from cutline.v3.private_narrated_revision import compile_private_narrated_export
from cutline.v3.registry import offline_profiles
from cutline.v3.speech import compile_speech
from cutline.v3.speech_media import synthesize_pinned_fixture
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from tools.v3_caption_phrase_packet import PHRASES
from tools.v3_render_fixture import fixture_manifest


_RATE, _FRAMES, _CUT, _START = 48_000, 450, 224, 200
_PROGRAM = _FRAMES * 1_600
_PCM_CAP = (_PROGRAM + 1_024) * 4
_MOV = ("-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0")
_RUN = ("-nostdin", "-v", "error", "-n", "-xerror", "-err_detect", "explode", "-threads", "1")


def _clip(root, name, code, native):
    white = {0, 2, 3, 6 + code, *(11 + n for n in range(5) if n != code)}
    boxes = [f"drawbox=x={352 + (i % 4) * 4}:y={632 + (i // 4) * 4}:"
             f"w=4:h=4:color={'white' if i in white else 'black'}:t=fill" for i in range(16)]
    boxes.append("drawbox=x=80:y=360:w=110:h=110:color=white:t=fill:enable='lt(mod(t,1),0.5)'")
    ToolRunner().run("ffmpeg", [*_RUN, "-filter_threads", "1", "-protocol_whitelist", "file", "-f", "lavfi",
        "-i", "color=c=gray:size=720x1280:rate=30:duration=8",
        "-protocol_whitelist", "file", "-f", "wav", "-i", native.name,
        "-map", "0:v:0", "-map", "1:a:0", "-vf", ",".join(boxes), "-af", "apad",
        "-c:v", "libx264", "-threads:v", "1", "-preset", "ultrafast", "-crf", "18", "-bf", "0",
        "-pix_fmt", "yuv420p", "-video_track_timescale", "15360",
        "-c:a", "aac", "-ac", "2", "-ar", str(_RATE), "-t", "8", "-f", "mp4", name],
        cwd=root, timeout=60, file_limit=12 * 1024 * 1024)
    return root / name


def _decode(path, output, runner, limit):
    runner.run("ffmpeg", [*_RUN, *_MOV, "-i", path.name,
        "-map", "0:a:0", "-vn", "-sn", "-dn", "-c:a", "pcm_s16le", "-f", "s16le", output.name],
        cwd=path.parent, timeout=45, file_limit=limit)
    seal = _sealed_bytes(output, limit, runner)
    data = output.read_bytes()
    if sha256(data).hexdigest() != seal.sha256 or len(data) != seal.size_bytes:
        raise AssertionError("The independently decoded test PCM changed.")
    return seal, data


def _peak(pcm, start, end):
    return max(abs(value) for value, in struct.iter_unpack("<h", pcm[start * 4:end * 4]))


def _plan(phrase, count):
    request = fixture_manifest(2)
    request["duration_policy"].update(target_frames=_FRAMES, minimum_frames=_FRAMES)
    request["timeline"]["duration_frames"] = _FRAMES
    request["timeline"]["video"][0].update(start_frame=0, duration_frames=_CUT)
    request["timeline"]["video"][1].update(start_frame=_CUT, duration_frames=_FRAMES - _CUT)
    request["audio"], request["timeline"]["audio"] = [], []
    for name, kind, text, start, end in (
            ("before", "silence", "", 0, _START),
            ("voice", "narration", phrase, _START, _START + count),
            ("after", "silence", "", _START + count, _FRAMES)):
        request["audio"].append({"id": name, "kind": kind, "text": text, "planned_duration_frames": end - start,
                                 "measured_duration_frames": None, "depends_on": []})
        request["timeline"]["audio"].append({"id": name + "_placement", "audio_id": name, "start_frame": start,
                                             "duration_frames": end - start, "source_in_frame": 0})
    return request


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires native media tools in hosted CI")
class PrivateSpeechOverNativeDialogueTest(unittest.TestCase):
    def test_only_selected_external_flite_take_matches_the_rendered_aac(self):
        with TemporaryDirectory() as name, patch("socket.socket", side_effect=AssertionError(
                "The private audio fixture cannot use the network")) as network:
            root = Path(name)
            legacy = Store(root / "owner-workspace", allow_legacy_key=False)
            scope = TrustedScope("owner", "default")
            store = V3Store(legacy, scope, private_narrated_worker=True)
            assets = AssetStore(store)
            _, external_phrase = PHRASES[0]
            native_phrase = "The red train is now arriving at the north station."
            native = root / "native.wav"
            native_info = synthesize_pinned_fixture(compile_speech("native", native_phrase), native,
                                                  audio_id="native", text=native_phrase)
            self.assertGreater(native_info["sample_count"], native_info["sample_rate"])
            self.assertLess(native_info["sample_count"], 6 * native_info["sample_rate"])
            window = root / "window.wav"
            timing = synthesize_pinned_fixture(compile_speech("voice", external_phrase), window,
                                             audio_id="voice", text=external_phrase)
            speech_frames = -(-timing["sample_count"] * 30 // timing["sample_rate"])
            self.assertGreater(_START + speech_frames, _CUT + 30)
            self.assertLess(_START + speech_frames, _FRAMES)
            window.unlink()  # The app Worker must create its own selected take.

            sources, embedded = {}, {}
            for logical, code in (("shot_0", 4), ("shot_1", 1)):
                clip = _clip(root, logical + ".mp4", code, native)
                measured = probe_video(clip)
                self.assertEqual((measured["native_audio_streams"], measured["audio_sample_rate"],
                                  measured["audio_channels"]), (1, _RATE, 2))
                source = assets.ingest(clip, asset_id=logical, kind="video", metadata=measured,
                                       provenance="synthetic_offline")
                retained = assets.path(source, verify=True)
                local = root / (logical + "-retained.mp4")
                shutil.copyfile(retained, local)
                self.assertEqual(sha256(local.read_bytes()).hexdigest(), source.sha256)
                _, pcm = _decode(local, root / (logical + ".pcm"), ToolRunner(), (8 * _RATE + 1_024) * 4)
                self.assertGreaterEqual(len(pcm), 8 * _RATE * 4)
                self.assertGreater(_peak(pcm, _RATE // 5, 6 * _RATE // 5), 1000)
                sources[logical], embedded[logical] = source, pcm

            compiled = compile_private_narrated_export(canonical(_plan(external_phrase, speech_frames)),
                capabilities=offline_profiles(), scope=scope,
                asset_bindings={logical: asset.revision_id for logical, asset in sources.items()})
            self.assertTrue(compiled.valid, compiled.issues)
            run = store.create(compiled.revision, request_id="native-dialogue-muted-offline")
            handlers = private_narrated_native_handlers()
            verify, attempts = handlers["verify"], []

            def record_verify(context, destination):
                result = verify(context, destination)
                attempts.append(context.claim.attempt_id)
                return result

            handlers["verify"] = record_verify
            Worker(store, handlers=handlers).run_until_idle(run)
            state = store.get_run(run)
            self.assertEqual(state["state"], "review", state["public_error"])
            check, = attempts
            receipt = reopen_private_claimed_export(store, run, check)
            self.assertEqual((receipt["technical_verdict"], receipt["creative_verdict"]), ("pass", "not_assessed"))
            self.assertFalse(receipt["publication_authorized"])
            self.assertFalse(receipt["provider_dispatch_authorized"])

            saved = store.completed_assets(run)
            raw = assets.get(saved["voice"])
            self.assertNotEqual(raw.sha256, sha256(native.read_bytes()).hexdigest())
            self.assertEqual(receipt["narration_handoff"]["narration"]["sha256"], raw.sha256)
            timeline = json.loads(assets.path(assets.get(saved["_timeline"]), verify=True).read_bytes())
            self.assertEqual([item["kind"] for item in timeline["audio"]], ["silence", "narration", "silence"])
            self.assertEqual([" ".join(cue["text"].split()) for cue in timeline["captions"]], [external_phrase])
            plan = compile_offline_mix_plan(timeline)
            take, = (entry for entry in plan["windows"] if entry["kind"] == "narration")
            prepared = _prepare_native(root, plan, take, raw, assets.path(raw, verify=True).read_bytes(), lambda: False)
            expected = assemble_offline_fixture_pcm(timeline, {take["placement_id"]: prepared.prepared})

            observed = receipt["measurements"]
            self.assertEqual(observed["mix_plan_sha256"], plan["plan_sha256"])
            self.assertEqual(observed["reference_pcm_sha256"], sha256(expected.pcm_s16le).hexdigest())
            self.assertEqual((observed["video_frames"], observed["video_end_ticks"]), (_FRAMES, _FRAMES * 512))
            self.assertEqual({(row["revision_id"], row["sha256"]) for row in observed["source_assets"]},
                             {(item.revision_id, item.sha256) for item in (*sources.values(), raw)})

            render = assets.get(saved["_render"])
            final = root / "candidate.mp4"
            shutil.copyfile(assets.path(render, verify=True), final)
            runner = ToolRunner()
            seal, decoded = _decode(final, root / "verified.pcm", runner, _PCM_CAP)
            probe = runner.run("ffprobe", _audio_probe_args(final.name, 1), cwd=root,
                               timeout=45, output_limit=1_048_576)
            clock = observe_private_decoded_audio_clock(probe, decoded, sealed_pcm=seal,
                                                        probe_limit_bytes=1_048_576, pcm_limit_bytes=_PCM_CAP)
            self.assertEqual((clock.audio_first_sample, clock.audio_clock, clock.audio_rate, clock.audio_channels),
                             (0, "continuous", _RATE, 2))
            self.assertTrue(_PROGRAM <= clock.audio_samples <= _PROGRAM + 1_024)
            self.assertEqual((clock.decoded_pcm_sha256, clock.audio_samples, clock.decoded_peak),
                             (observed["decoded_pcm_sha256"], observed["decoded_samples"],
                              observed["audio_clock"]["peak"]))
            self.assertLess(clock.decoded_peak, 32_767)
            self.assertEqual(sha256(final.read_bytes()).hexdigest(), render.sha256)

            comparison = observe_private_waveform(expected.pcm_s16le, decoded,
                reference_pcm_sha256=observed["reference_pcm_sha256"], audio_clock=clock,
                planned_samples=_PROGRAM, policy="external_narration", live=lambda: None)
            self.assertEqual(comparison.outcome, "pinned_waveform_verified")
            self.assertEqual(_peak(decoded, _RATE // 5, 6 * _RATE // 5), 0)
            cross = _CUT * 1_600
            bounds = (cross + _RATE // 5, cross + 6 * _RATE // 5)
            self.assertGreater(_peak(expected.pcm_s16le, *bounds), 1000)
            self.assertGreater(_peak(decoded, *bounds), 1000)

            # A comparison control, not a second export: build the competing
            # reference with the actual embedded dialogue mixed into the
            # selected speech across the cut and its earlier quiet window.
            bleed = bytearray(expected.pcm_s16le)
            for logical, start, count in (("shot_0", 0, _CUT), ("shot_1", _CUT, _FRAMES - _CUT)):
                native_pcm = embedded[logical][:count * 1_600 * 4]
                for i, (sample,) in enumerate(struct.iter_unpack("<h", native_pcm)):
                    if sample:
                        offset = start * 1_600 * 4 + 2 * i
                        dry, = struct.unpack_from("<h", bleed, offset)
                        struct.pack_into("<h", bleed, offset, max(-32_766, min(32_766, dry + sample)))
            competing = bytes(bleed)
            reject = observe_private_waveform(competing, decoded, reference_pcm_sha256=sha256(competing).hexdigest(),
                audio_clock=clock, planned_samples=_PROGRAM, policy="external_narration", live=lambda: None)
            self.assertEqual(reject.outcome, "mismatch")
            for item in (*sources.values(), raw, render):
                assets.path(item, verify=True)
            with store.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            network.assert_not_called()
