"""Hosted offline compiler and legacy-render bridge contracts for #84."""
from array import array
from copy import deepcopy
from fractions import Fraction
import hashlib
import math
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.caption_alignment import pinned_webvtt
from cutline.v3.caption_audio_evidence import verify_rendered_speech, verify_saved_audio_timing
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.hard_cut_commands import plan_hard_cuts
from cutline.v3.hard_cut_native_mux import _rehearse_native_hard_cut_paired_witness
from cutline.v3.hard_cut_native_vtt import _PrivateVttPlan, _identity, _inspect_private_vtt, _write_private_vtt
from cutline.v3.measured_edit import (REQUEST_SCHEMA, affected_placements, compile_measured_edit,
    legacy_cut_projection, persist_measured_edit, reopen_measured_edit)
from cutline.v3.media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, probe_audio, probe_video, sha256_file
from cutline.v3.registry import offline_profiles
from cutline.v3.render import offline_handlers, render_timeline, validate_export
from cutline.v3.speech_execution import compile_pinned_speech
from cutline.v3.store import V3Store
from cutline.v3.timeline import read_timeline
from cutline.v3.worker import Worker
from tools.v3_render_fixture import fixture_manifest


def _pin(a):
    return {"revision_id": a.revision_id, "sha256": a.sha256}


def _track(lengths, overlap=0):
    out, end = [], 0
    for i, length in enumerate(lengths):
        n = overlap if i else 0
        start = end - n
        end = start + length
        out.append({"id": f"cut_{i}", "source_id": "moving", "start_frame": start, "end_frame": end,
                    "transition": {"kind": "crossfade" if n else "cut", "frames": n},
                    "purpose": f"Authored visual beat {i}", "source_in_frame": 0,
                    "repeat_of": "cut_0" if i else None})
    return out


def _audio(i, start, end, logical=None, *, repeat_of=None):
    return {"id": i, "kind": "narration" if logical else "silence", "source_id": logical,
            "start_frame": start, "end_frame": end, "repeat_of": repeat_of,
            "purpose": "Measured whole take" if logical else "Intentional silence"}


class NativeVttByteWitnessTests(unittest.TestCase):
    def test_actual_same_length_sidecar_edit_cannot_satisfy_its_canonical_byte_pin(self):
        wire = b"WEBVTT\n\nNOTE Intended\n"
        plan = _PrivateVttPlan(wire, "not_applicable", 0, 0, "1" * 64, None)
        with tempfile.TemporaryDirectory() as work:
            attempt = SimpleNamespace(cwd=Path(work), runner=ToolRunner(),
                                      recipe=SimpleNamespace(media_limits=DEFAULT_LIMITS))
            report = SimpleNamespace(exclusive_video_end_ticks=230400, audio_program_samples_per_channel=720000)
            audio = SimpleNamespace(audio_clock="continuous", audio_first_sample=0, decoded_peak=0)
            identity = _write_private_vtt(attempt, plan, report, audio)
            observed = _inspect_private_vtt(attempt, plan, identity)
            self.assertEqual((observed.sha256, observed.size_bytes, observed.coverage, observed.cue_count),
                             (hashlib.sha256(wire).hexdigest(), len(wire), "not_applicable", 0))
            self.assertIsNone(observed.source_caption_report_sha256)
            path = attempt.cwd / "candidate.vtt"
            path.chmod(0o600)
            self.assertEqual(path.write_bytes(wire.replace(b"Intended", b"Tampered")), len(wire))
            # Even if the retained stat has been rebound to the corrupt file,
            # the expected wire digest must come from the trusted plan.
            with self.assertRaises(MediaError) as error:
                _inspect_private_vtt(attempt, plan, _identity(path.lstat()))
            self.assertEqual(error.exception.code, "FINAL_VTT_BYTES")


@unittest.skipUnless(all(shutil.which(x) for x in ("ffmpeg", "ffprobe", "prlimit")), "requires local media tools in hosted CI")
class MeasuredEditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.template = Path(directory.name)
        cls.motion_path = cls.template / "moving.mp4"
        with patch("socket.socket", side_effect=AssertionError("offline fixture must not make network requests")):
            ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-f", "lavfi", "-i",
                "testsrc2=size=160x240:rate=24:duration=15", "-an", "-c:v", "libx264", "-threads", "1",
                "-preset", "ultrafast", "-movflags", "+faststart", str(cls.motion_path)], cwd=cls.template)
            cls.video_meta = probe_video(cls.motion_path)

    def setUp(self):
        d = self.enterContext(tempfile.TemporaryDirectory())
        self.dir = Path(d)
        self.workspace = Store(self.dir / "workspace")
        self.scope = TrustedScope("owner", "default")
        self.store = V3Store(self.workspace, self.scope)
        self.assets = AssetStore(self.store)
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline fixture must not make network requests")))
        self.motion = self.assets.ingest(self.motion_path, asset_id="moving", kind="video", metadata=self.video_meta,
                                         provenance="synthetic_offline")

    def speech(self, sample_count=39600, *, signal=3500):
        path = self.dir / "speech.wav"
        pcm = array("h", (int(signal * math.sin(2 * math.pi * (160*t + 40*t*t)))
                          for t in (i / 16000 for i in range(sample_count))))
        if sys.byteorder != "little":
            pcm.byteswap()
        with wave.open(str(path), "wb") as f:
            f.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            f.writeframes(pcm.tobytes())
        return self.assets.ingest(path, asset_id="voice", kind="audio", metadata=probe_audio(path),
                                 provenance="synthetic_offline")

    def request(self, lengths=(125, 325), *, overlap=0, minimum=None, maximum=None, target=None, voice=None):
        video = _track(lengths, overlap)
        end = video[-1]["end_frame"]
        audio = [_audio("quiet", 0, end)]
        sources = {"moving": _pin(self.motion)}
        if voice is not None:
            sources["voice"] = _pin(voice)
            audio = [_audio("open", 0, 100), _audio("speech", 100, 175, "voice"), _audio("close", 175, end)]
        return {"schema_version": REQUEST_SCHEMA, "duration": {"minimum_frames": minimum, "maximum_frames": maximum,
                "target_frames": target}, "video": video, "audio": audio, "sources": sources, "caption_run_id": None}

    def compile(self, req):
        return compile_measured_edit(req, asset_store=self.assets)

    def rejects(self, req, code, *, no_probe=False):
        if no_probe:
            cm = patch("cutline.v3.measured_edit.probe_video", side_effect=AssertionError("must reject before reading media"))
        else:
            from contextlib import nullcontext
            cm = nullcontext()
        with cm, self.assertRaises(MediaError) as caught:
            self.compile(req)
        self.assertEqual(caught.exception.code, code)
        self.assertTrue(caught.exception.action)

    def test_unequal_two_and_five_shots_with_identical_target_and_original_rate_voice(self):
        voice = self.speech()
        for lengths, cuts_inside in [((128, 322), 1), ((111, 20, 25, 143, 151), 3)]:
            with self.subTest(lengths=lengths):
                result = self.compile(self.request(lengths, target=450, voice=voice)).to_dict()
                self.assertEqual(result["duration_frames"], 450)
                self.assertEqual(result["target_delta_frames"], 0)
                speech = result["audio"][1]
                self.assertEqual((speech["source_out_sample"], speech["sample_rate"]), (39600, 16000))
                self.assertEqual(sum(100 < p["start_frame"] < 175 for p in result["video"]), cuts_inside)
                self.assertEqual(result["captions"]["status"], "not_assessed")
                self.assertIsNone(result["audio"][0]["source_out_sample"])
                self.assertFalse(result["provider_dispatch_authorized"])

    def test_two_whole_takes_in_one_long_visual_and_silent_gap(self):
        voice = self.speech(40000)
        req = self.request((420, 30), voice=voice)
        req["audio"] = [_audio("open", 0, 30), _audio("first", 30, 105, "voice"), _audio("pause", 105, 150),
                        _audio("second", 150, 225, "voice", repeat_of="first"), _audio("close", 225, 450)]
        d = self.compile(req).to_dict()
        self.assertEqual([p["source_out_sample"] for p in d["audio"]], [None, 40000, None, 40000, None])
        self.assertTrue(all(p["end_frame"] <= 420 for p in d["audio"] if p["kind"] == "narration"))

    def test_transition_arithmetic_and_audio_cannot_pad_a_short_visual(self):
        req = self.request((230, 230), overlap=10, minimum=450, maximum=450)
        d = self.compile(req)
        self.assertEqual(d.to_dict()["duration_frames"], 450)
        with self.assertRaisesRegex(MediaError, "does not support"):
            legacy_cut_projection(d)
        req["audio"][-1]["end_frame"] += 10
        self.rejects(req, "EDIT_AUDIO_COVERAGE", no_probe=True)
        req["audio"][-1]["end_frame"] -= 10
        req["video"][-1]["transition"] = {"kind": "cut", "frames": 0}
        self.rejects(req, "EDIT_VIDEO_COVERAGE", no_probe=True)

    def test_optional_policy_floor_is_not_target_or_default_maximum(self):
        self.rejects(self.request((125, 324), minimum=450), "EDIT_DURATION_FLOOR", no_probe=True)
        self.rejects(self.request((125, 325), minimum=450, maximum=449), "EDIT_POLICY", no_probe=True)
        self.rejects(self.request((125, 326), maximum=450), "EDIT_DURATION_MAXIMUM", no_probe=True)
        self.assertEqual(self.compile(self.request((125, 326), minimum=450, target=450)).to_dict()["target_delta_frames"], 1)
        edit = self.compile(self.request((450, 450, 450, 450, 30), minimum=1830))
        self.assertEqual(edit.to_dict()["duration_frames"], 1830)
        with self.assertRaises(MediaError) as caught:
            legacy_cut_projection(edit)
        self.assertEqual(caught.exception.code, "EDIT_RENDERER_UNSUPPORTED")

    def test_exact_source_limit_and_bounded_track(self):
        request = self.request((450, 450))
        self.compile(request)
        request["video"][0]["source_in_frame"] = 1
        self.rejects(request, "EDIT_VIDEO_SHORT")
        self.assertEqual(self.compile(self.request((450,) * 8)).to_dict()["duration_frames"], 3600)
        self.rejects(self.request((450,) * 8 + (1,)), "EDIT_PLACEMENT", no_probe=True)
        self.rejects(self.request((15,) * 25), "EDIT_COUNT", no_probe=True)

    def test_reject_missing_pins_repetition_gap_and_undeclared_silence(self):
        req = self.request()
        req["video"][1]["repeat_of"] = None
        self.rejects(req, "EDIT_REPETITION", no_probe=True)
        req = self.request()
        req["video"][1]["start_frame"] += 1
        self.rejects(req, "EDIT_VIDEO_COVERAGE", no_probe=True)
        req = self.request()
        req["video"][0]["source_in_frame"] = -1
        self.rejects(req, "EDIT_TRIM", no_probe=True)
        req = self.request()
        req["audio"][0]["source_id"] = "moving"
        self.rejects(req, "EDIT_AUDIO_KIND", no_probe=True)
        req = self.request()
        req["sources"] = {"other": _pin(self.motion)}
        self.rejects(req, "EDIT_SOURCE_PIN", no_probe=True)

    def test_bad_pcm_shortfall_and_invalid_revision_fail_closed(self):
        self.rejects(self.request(voice=self.speech(40001)), "EDIT_SPEECH_TIMING_HOLD")
        self.rejects(self.request(voice=self.speech(39466)), "EDIT_SPEECH_TIMING_HOLD")
        self.rejects(self.request(voice=self.speech(signal=0)), "EDIT_SPEECH_SIGNAL")
        req = self.request()
        req["sources"]["moving"]["sha256"] = "1" * 64
        self.rejects(req, "EDIT_SOURCE_PIN")
        req["sources"]["moving"]["revision_id"] = "asset_" + "2" * 32
        self.rejects(req, "EDIT_SOURCE_UNAVAILABLE")
        self.assertEqual(self.store.list_runs(), [])

    def _caption_fixture(self, voice_text):
        # Produce a normal #82 timeline via the actual local pinned worker. No
        # provider, external speech API or forged lexical witness.
        manifest = fixture_manifest(2)
        manifest["duration_policy"].update(target_frames=450, minimum_frames=450)
        manifest["timeline"].update(duration_frames=450)
        cursor = 0
        for p, n in zip(manifest["timeline"]["video"], (220, 230), strict=True):
            p.update(start_frame=cursor, duration_frames=n)
            cursor += n
        lengths = (200, 100, 150)
        manifest["audio"] = [{"id": k, "kind": "narration" if i == 1 else "silence", "text": voice_text if i == 1 else "",
                              "planned_duration_frames": n, "measured_duration_frames": None, "depends_on": []}
                             for i, (k, n) in enumerate(zip(("before", "voice", "after"), lengths, strict=True))]
        manifest["timeline"]["audio"] = []
        cursor = 0
        for definition, n in zip(manifest["audio"], lengths, strict=True):
            name = definition["id"]
            manifest["timeline"]["audio"].append({"id": f"{name}_placement", "audio_id": name, "start_frame": cursor,
                                                   "duration_frames": n, "source_in_frame": 0})
            cursor += n
        # First produce the exact contract's raw narration with local Flite,
        # then choose the exact window; the executable manifest never clips it.
        from cutline.v3.speech_media import synthesize_pinned_fixture
        compiled = compile_pinned_speech(canonical(manifest), capabilities=offline_profiles(), scope=self.scope, caption_evidence=True)
        self.assertTrue(compiled.valid, compiled.issues)
        speech = next(n.request["speech"] for n in compiled.revision.nodes if n.kind == "audio")
        source = self.dir / "native.wav"
        pcm = synthesize_pinned_fixture(speech, source, audio_id="voice", text=voice_text)
        frames = -(-pcm["sample_count"] * 30 // pcm["sample_rate"])
        self.assertLess(frames, 250)
        manifest["audio"][1]["planned_duration_frames"] = frames
        manifest["audio"][2]["planned_duration_frames"] = 250 - frames
        manifest["timeline"]["audio"][1]["duration_frames"] = frames
        manifest["timeline"]["audio"][2].update(start_frame=200 + frames, duration_frames=250-frames)
        v = self.assets.ingest(source, asset_id="voice", kind="audio", provenance="synthetic_offline", metadata=pcm)
        bindings = {s["id"]: self.motion.revision_id for s in manifest["shots"]}
        bindings["voice"] = v.revision_id
        req = self.request()
        req["sources"]["voice"] = _pin(v)
        req["audio"] = [_audio("before_placement", 0, 200),
                        _audio("voice_placement", 200, 200 + frames, "voice"),
                        _audio("after_placement", 200 + frames, 450)]
        return manifest, bindings, source, pcm, req

    def _start_caption_fixture(self, manifest, bindings, request_id, handlers):
        compiled = compile_pinned_speech(canonical(manifest), capabilities=offline_profiles(), scope=self.scope,
                                          caption_evidence=True, asset_bindings=bindings)
        self.assertTrue(compiled.valid, compiled.issues)
        run = self.store.create(compiled.revision, request_id=request_id)
        Worker(self.store, handlers=handlers).run_until_idle(run)
        return run

    def test_pinned_measured_caption_proof_preserves_original_source_and_refuses_offset(self):
        voice_text = "The morning light is here."
        manifest, bindings, source, pcm, req = self._caption_fixture(voice_text)
        v = self.assets.get(bindings["voice"])
        handlers = offline_handlers()

        # Stop only after the normal timeline has been saved; this case needs
        # its proof, not an extra full renderer run.
        def stop_after_proof(_context, _destination):
            raise MediaError("FIXTURE_RENDER_DEFERRED", "This fixture stops after storing its caption proof.")
        handlers["render"] = stop_after_proof
        run = self._start_caption_fixture(manifest, bindings, "measured-edit-caption", handlers)
        req["caption_run_id"] = run
        original = self.compile(req)
        edit = original.to_dict()
        self.assertEqual(edit["captions"]["status"], "complete")
        self.assertEqual(edit["captions"]["auditory_transcript"], "not_assessed")
        self.assertEqual(edit["captions"]["cues"][0]["text"], voice_text)
        forged = deepcopy(req)
        forged["audio"][0]["end_frame"] += 1
        forged["audio"][1]["start_frame"] += 1
        forged["audio"][1]["end_frame"] += 1
        forged["audio"][2]["start_frame"] += 1
        self.rejects(forged, "EDIT_CAPTION_PIN")

        # Import the exact same native PCM as a new immutable asset. Speech
        # and cue text/timestamps do not change; source and #82 proof do.
        replacement = self.assets.ingest(source, asset_id="voice", kind="audio", provenance="synthetic_offline", metadata=pcm)
        self.assertEqual(v.sha256, replacement.sha256)
        changed = deepcopy(req)
        changed["sources"]["voice"] = _pin(replacement)
        self.rejects(changed, "EDIT_CAPTION_PIN")  # Old proof cannot transfer.
        bindings["voice"] = replacement.revision_id
        rebuilt = compile_pinned_speech(canonical(manifest), capabilities=offline_profiles(), scope=self.scope,
                                         caption_evidence=True, asset_bindings=bindings)
        self.assertTrue(rebuilt.valid, rebuilt.issues)
        new_run = self.store.create(rebuilt.revision, request_id="measured-edit-new-caption")
        Worker(self.store, handlers=handlers).run_until_idle(new_run)
        changed["caption_run_id"] = new_run
        reproofed = self.compile(changed)
        self.assertEqual(reproofed.to_dict()["captions"]["cues"], edit["captions"]["cues"])
        self.assertNotEqual(reproofed.to_dict()["captions"]["proof"], edit["captions"]["proof"])
        changed_cues = affected_placements(original, reproofed)
        self.assertTrue(changed_cues["caption_proof_invalidated"])
        self.assertEqual(changed_cues["captions"], [cue["id"] for cue in edit["captions"]["cues"]])
        self.assertEqual(changed_cues["audio"], ["voice_placement"])
        # Removing proof changes caption coverage even when the take itself
        # stays the same; invalidate previous cues, rather than retaining them.
        req["caption_run_id"] = None
        unassessed = self.compile(req)
        self.assertEqual(unassessed.to_dict()["captions"]["status"], "not_assessed")
        removed = affected_placements(original, unassessed)
        self.assertTrue(removed["caption_proof_invalidated"])
        self.assertEqual(removed["audio"], [])

    def test_captioned_measured_edit_reopens_and_renders_same_timed_cues(self):
        # Reuse #82's hosted native phrase and this suite's real Flite setup.
        # The original worker owns the immutable source timeline and VTT.
        from tools.v3_caption_phrase_packet import PHRASES
        _, phrase = PHRASES[0]
        manifest, source_bindings, _, pcm, req = self._caption_fixture(phrase)
        run = self._start_caption_fixture(manifest, source_bindings, "measured-edit-bridge", offline_handlers())
        view = self.store.get_run(run)
        self.assertEqual(view["state"], "review", view["public_error"])
        source_timeline = self.assets.get(self.store.artifact_for_run(run, "_timeline"))
        source_sidecar = self.assets.get(self.store.artifact_for_run(run, "_captions"))
        timeline_path = self.assets.path(source_timeline, verify=True)
        original_timeline = read_timeline(timeline_path)
        original_vtt = self.assets.path(source_sidecar, verify=True).read_bytes()
        self.assertEqual(sha256_file(timeline_path), source_timeline.sha256)
        self.assertEqual(hashlib.sha256(original_vtt).hexdigest(), source_sidecar.sha256)
        # Move the visual cut through the same take; speech and cue clock stay fixed.
        cut = 224
        self.assertEqual(original_timeline["caption_status"], "measured_utterance_windows")
        self.assertEqual(len(original_timeline["captions"]), 1)
        cue, = original_timeline["captions"]
        self.assertEqual((cue["asset_id"], cue["precision"]), ("voice", "utterance_window"))
        # Only the known presentation line break may differ from the exact phrase.
        self.assertEqual(cue["text"].replace("\n", " "), phrase)
        self.assertEqual(original_vtt.count(b" --> "), 1)
        self.assertIn(cue["text"].encode("utf-8"), original_vtt)
        origin_ms = Fraction(req["audio"][1]["start_frame"] * 1000, 30)
        end_ms = origin_ms + Fraction(pcm["sample_count"] * 1000, pcm["sample_rate"])
        self.assertEqual((cue["start_ms"], cue["end_ms"]), (math.ceil(origin_ms), math.floor(end_ms)))
        cut_ms = Fraction(cut * 1000, 30)
        self.assertLess(cue["start_ms"], cut_ms)
        self.assertLess(cut_ms, cue["end_ms"])
        req["video"] = _track((cut, 450 - cut))
        req["duration"]["minimum_frames"] = 450
        req["caption_run_id"] = run
        saved, edit = persist_measured_edit(req, asset_store=self.assets)
        projected = legacy_cut_projection(edit)
        timeline_hash = hashlib.sha256(canonical(projected).encode()).hexdigest()
        self.assertNotEqual(timeline_hash, source_timeline.sha256)
        self.assertEqual(projected["video"][1]["start_frame"], cut)
        self.assertEqual(projected["captions"], original_timeline["captions"])
        captions = edit.to_dict()["captions"]
        self.assertEqual((captions["status"], captions["auditory_transcript"]), ("complete", "not_assessed"))
        self.assertEqual(captions["cues"], [cue])
        proof = captions["proof"]
        self.assertEqual((proof["timeline_revision_id"], proof["timeline_sha256"]),
                         (source_timeline.revision_id, source_timeline.sha256))
        delivery = source_sidecar.metadata["caption_delivery"]
        self.assertIs(delivery["complete"], True)
        self.assertEqual((delivery["coverage"], delivery["cue_count"]), ("complete", 1))
        self.assertEqual((delivery["timeline_sha256"], delivery["caption_sha256"]),
                         (source_timeline.sha256, source_sidecar.sha256))
        self.assertEqual(proof["report_sha256"], delivery["caption_report_sha256"])
        self.assertEqual(pinned_webvtt(projected).encode(), original_vtt)
        self.assertEqual(saved.sha256, edit.digest)

        restarted = AssetStore(V3Store(Store(self.workspace.root, require_existing=True), self.scope, initialize=False))
        resumed = reopen_measured_edit(saved.revision_id, edit.digest, asset_store=restarted)
        self.assertEqual(resumed, edit)
        projection = legacy_cut_projection(resumed)
        self.assertEqual(canonical(projection), canonical(projected))
        self.assertEqual(pinned_webvtt(projection).encode(), original_vtt)
        assets = {key: restarted.get(pin["revision_id"]) for key, pin in req["sources"].items()}
        export = self.dir / "captioned-measured-edit.mp4"
        runner = ToolRunner()
        render_timeline(projection, assets=assets, asset_store=restarted, destination=export, runner=runner)
        measured = validate_export(export, projection, runner=runner,
            verify_decoded_audio=lambda path, meta: verify_rendered_speech(
                path, meta, projection, assets, restarted, limits=DEFAULT_LIMITS, cancelled=runner.cancelled))
        verify_saved_audio_timing(measured, projection)
        self.assertEqual(measured["technical_status"], "pass")
        self.assertEqual(measured["timeline_digest"], timeline_hash)
        self.assertEqual(measured["artifact_sha256"], sha256_file(export))
        self.assertEqual(measured["video"]["frame_count"], 450)
        self.assertEqual((measured["captions"]["status"], measured["captions"]["cue_count"]),
                         ("measured_utterance_windows", 1))
        self.assertIs(measured["captions"]["word_alignment"], False)
        self.assertEqual(measured["pinned_audio_timing"]["segments"][0]["asset_revision_id"],
                         source_bindings["voice"])
        self.assertFalse(measured["pinned_audio_timing"]["word_alignment"])

        stale = deepcopy(req)
        stale["audio"][0]["end_frame"] += 1
        stale["audio"][1]["start_frame"] += 1
        stale["audio"][1]["end_frame"] += 1
        stale["audio"][2]["start_frame"] += 1
        with self.assertRaises(MediaError) as e:
            persist_measured_edit(stale, asset_store=restarted)
        self.assertEqual(e.exception.code, "EDIT_CAPTION_PIN")
        self.assertEqual(reopen_measured_edit(saved.revision_id, edit.digest, asset_store=restarted), resumed)
        for key, asset in (("_timeline", source_timeline), ("_captions", source_sidecar)):
            self.assertEqual(restarted.store.artifact_for_run(run, key), asset.revision_id)
            self.assertEqual(sha256_file(restarted.path(asset, verify=True)), asset.sha256)
        self.assertEqual([row["id"] for row in restarted.store.list_runs()], [run])
        with restarted.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

    def test_joint_native_caption_witness_checks_new_vtt_across_an_actual_cut(self):
        from tools.v3_caption_phrase_packet import PHRASES

        _, phrase = PHRASES[0]
        manifest, bindings, _, _, request = self._caption_fixture(phrase)
        run = self._start_caption_fixture(manifest, bindings, "native-joint-vtt", offline_handlers())
        run_view = self.store.get_run(run)
        self.assertEqual(run_view["state"], "review", run_view["public_error"])
        complete = self.store.completed_assets(run)
        historical = {key: self.assets.get(complete[key]) for key in ("_timeline", "_captions", "_render")}
        old_vtt = self.assets.path(historical["_captions"], verify=True).read_bytes()
        cue, = read_timeline(self.assets.path(historical["_timeline"], verify=True))["captions"]
        self.assertLess(cue["start_ms"], Fraction(224000, 30))
        self.assertLess(Fraction(224000, 30), cue["end_ms"])

        # Calibrate genuinely different native visual sources, not the legacy
        # source used by the historical renderer. Speech remains unchanged.
        runner = ToolRunner()
        video_assets = {}
        for name, code in (("vtt_first", 4), ("vtt_second", 1)):
            bright = {0, 2, 3, 6 + code, *(11 + n for n in range(5) if n != code)}
            filters = [f"drawbox=x={352 + (i % 4) * 4}:y={632 + (i // 4) * 4}:"
                       f"w=4:h=4:color={'white' if i in bright else 'black'}:t=fill" for i in range(16)]
            path = self.dir / f"{name}.mp4"
            runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
                "color=c=gray:size=720x1280:rate=30:duration=8", "-an", "-vf", ",".join(filters),
                "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-crf", "18", "-bf", "0",
                "-pix_fmt", "yuv420p", "-video_track_timescale", "15360", path.name], cwd=self.dir)
            video_assets[name] = self.assets.ingest(path, asset_id=name, kind="video", metadata=probe_video(path),
                                                   provenance="synthetic_offline")
        request["video"] = _track((224, 226))
        for row, name in zip(request["video"], video_assets, strict=True):
            row.update(source_id=name, repeat_of=None)
        del request["sources"]["moving"]
        request["sources"].update({name: _pin(asset) for name, asset in video_assets.items()})
        sizes = {pin["revision_id"]: self.assets.get(pin["revision_id"]).size_bytes
                 for pin in request["sources"].values()}
        scratch = self.assets.private_directory("work")
        before = set(scratch.iterdir())

        def rehearsal(proof_run):
            request["caption_run_id"] = proof_run
            saved, edit = persist_measured_edit(request, asset_store=self.assets)
            resumed = reopen_measured_edit(saved.revision_id, edit.digest, asset_store=self.assets)
            recipe = plan_hard_cuts(resumed, revision_sizes=sizes)
            report = _rehearse_native_hard_cut_paired_witness(resumed, asset_store=self.assets,
                expected_recipe_sha256=recipe.sha256, speech_origin_run_id=run)
            return report, resumed

        with patch("cutline.v3.hard_cut_native_mux._open_normalized_attempt",
                   side_effect=AssertionError("Missing caption proof must hold before opening a mux attempt")), \
             self.assertRaises(MediaError) as error:
            rehearsal(None)
        self.assertEqual(error.exception.code, "FINAL_VTT_PROOF")
        report, resumed = rehearsal(run)
        av, caption = report.av, report.captions
        projection = legacy_cut_projection(resumed)
        proof = resumed.to_dict()["captions"]["proof"]
        self.assertEqual((caption.coverage, caption.cue_count, caption.last_cue_end_ms),
                         ("complete", 1, cue["end_ms"]))
        self.assertEqual((caption.sha256, caption.size_bytes), (hashlib.sha256(old_vtt).hexdigest(), len(old_vtt)))
        self.assertEqual(caption.projected_timeline_sha256, hashlib.sha256(canonical(projection).encode()).hexdigest())
        self.assertNotEqual(caption.projected_timeline_sha256, caption.source_timeline_sha256)
        self.assertEqual((caption.source_timeline_revision_id, caption.source_timeline_sha256,
                          caption.source_caption_report_sha256, caption.source_execution_sha256),
                         (proof["timeline_revision_id"], proof["timeline_sha256"],
                          proof["report_sha256"], proof["execution_sha256"]))
        self.assertEqual(av.markers.status, "classified")
        self.assertEqual(av.markers.candidate_sha256, av.rehearsal.candidate.sha256)
        self.assertEqual((av.audio.audio_clock, av.audio.audio_first_sample), ("continuous", 0))
        self.assertGreater(av.audio.decoded_peak, 0)
        waveform = report.waveform
        self.assertEqual(waveform.outcome, "pinned_waveform_verified")
        self.assertEqual((waveform.reference_pcm_sha256, waveform.decoded_pcm_sha256,
                          waveform.decoded_samples_per_channel),
                         (av.rehearsal.mixed_pcm_sha256, av.audio.decoded_pcm_sha256, av.audio.audio_samples))
        self.assertGreaterEqual(waveform.active_windows, 5)
        self.assertFalse(hasattr(waveform, "path"))
        self.assertEqual(set(scratch.iterdir()), before)
        self.assertEqual(self.store.completed_assets(run), complete)
        self.assertEqual([row["id"] for row in self.store.list_runs()], [run])
        for asset in historical.values():
            self.assets.path(asset, verify=True)
        self.assertFalse(hasattr(caption, "path"))

    def test_minimum_only_over_sixty_reopens_exact_edit_but_cannot_render(self):
        voice = self.speech()  # 39,600 at 16 kHz in a 75-frame placement.
        req = self.request((450, 450, 450, 450, 1), minimum=1801, voice=voice)
        saved, edit = persist_measured_edit(req, asset_store=self.assets)
        restarted = AssetStore(V3Store(Store(self.workspace.root, require_existing=True), self.scope, initialize=False))
        restored = reopen_measured_edit(saved.revision_id, saved.sha256, asset_store=restarted)
        self.assertEqual(edit, restored)
        data = restored.to_dict()
        self.assertEqual(data["request"]["duration"], {"minimum_frames": 1801, "maximum_frames": None, "target_frames": None})
        self.assertIsNone(data["target_delta_frames"])
        clock = Fraction(*data["timebase"]["video"])
        self.assertEqual(data["duration_frames"] * clock, 60 + Fraction(1, 30))
        self.assertEqual(data["video"][-1]["end_frame"] * clock, 60 + Fraction(1, 30))
        self.assertEqual(data["audio"][-1]["end_frame"] * clock, 60 + Fraction(1, 30))
        voice_placement = data["audio"][1]
        rounding = ((voice_placement["end_frame"] - voice_placement["start_frame"]) * clock
                    - Fraction(voice_placement["sample_count"], voice_placement["sample_rate"]))
        self.assertEqual(rounding, Fraction(1, 40))
        self.assertIn({"placement_id": "speech", "code": "FRAME_ROUNDING", "seconds": [1, 40]},
                      data["diagnostics"])
        with self.assertRaises(MediaError) as e:
            legacy_cut_projection(restored)
        self.assertEqual(e.exception.code, "EDIT_RENDERER_UNSUPPORTED")
        self.assertEqual(restarted.store.list_runs(), [])

    def test_decoder_uses_verified_private_snapshot_not_changed_retained_path(self):
        original = self.assets.path(self.motion)
        observed = []

        def mutate_after_snapshot(path, **kwargs):
            self.assertNotEqual(path, original)
            self.assertEqual(sha256_file(path), self.motion.sha256)
            raw = original.read_bytes()
            original.write_bytes(raw[:-1] + bytes([raw[-1] ^ 255]))
            observed.append(path)
            return probe_video(path, **kwargs)

        with patch("cutline.v3.measured_edit.probe_video", side_effect=mutate_after_snapshot):
            edit = self.compile(self.request())
        self.assertEqual(edit.to_dict()["sources"]["moving"]["sha256"], self.motion.sha256)
        self.assertEqual(len(observed), 1)
        self.assertFalse(observed[0].exists())
        self.rejects(self.request(), "EDIT_SOURCE_UNAVAILABLE", no_probe=True)

    def test_persist_restart_replacement_and_failed_edit_leave_history_unchanged(self):
        req = self.request((230, 230), overlap=10)
        saved, edit = persist_measured_edit(req, asset_store=self.assets)
        original = self.assets.path(saved)
        old_hash = sha256_file(original)
        restarted = AssetStore(V3Store(Store(self.dir / "workspace", require_existing=True), self.scope, initialize=False))
        self.assertEqual(reopen_measured_edit(saved.revision_id, edit.digest, asset_store=restarted), edit)
        changed = deepcopy(req)
        alternative = restarted.ingest(self.motion_path, asset_id="alternate", kind="video", metadata=self.video_meta,
                                       provenance="synthetic_offline")
        changed["sources"]["alternate"] = _pin(alternative)
        changed["video"][1].update(source_id="alternate", repeat_of=None)
        replacement, replacement_edit = persist_measured_edit(changed, asset_store=restarted)
        self.assertNotEqual(replacement.revision_id, saved.revision_id)
        self.assertNotEqual(replacement_edit.digest, edit.digest)
        self.assertEqual(affected_placements(edit, replacement_edit), {"video": ["cut_0", "cut_1"], "audio": [], "captions": [], "caption_proof_invalidated": False})
        changed["duration"]["minimum_frames"] = 451
        with self.assertRaises(MediaError):
            persist_measured_edit(changed, asset_store=restarted)
        self.assertEqual(sha256_file(original), old_hash)
        self.assertEqual(self.store.list_runs(), [])
        path = self.assets.path(self.motion)
        with path.open("r+b") as corrupt:
            corrupt.seek(-1, 2)
            corrupt.write(bytes([path.read_bytes()[-1] ^ 255]))
        with self.assertRaises(MediaError) as e:
            reopen_measured_edit(saved.revision_id, edit.digest, asset_store=restarted)
        self.assertEqual(e.exception.code, "EDIT_SOURCE_UNAVAILABLE")

    def test_existing_renderer_bridge_keeps_45_floor_with_53s_movement_and_native_speech(self):
        voice = self.speech()
        request = self.request((270, 360, 270, 360, 337), minimum=1350, maximum=1650, voice=voice)
        saved, edit = persist_measured_edit(request, asset_store=self.assets)
        resumed = reopen_measured_edit(saved.revision_id, edit.digest, asset_store=self.assets)
        projection = legacy_cut_projection(resumed)
        self.assertEqual(projection["duration_frames"], 1597)
        self.assertEqual(projection["audio"][1]["sample_rate"], 16000)
        raw_audio = self.assets.path(voice)
        original = sha256_file(raw_audio)
        export = self.dir / "measured-edit.mp4"
        metadata = render_timeline(projection, assets={"moving": self.motion, "voice": voice}, asset_store=self.assets,
                                   destination=export)
        self.assertEqual(metadata["frame_count"], 1597)

        # Validate the decoded export, not merely the source/projection clock.
        # The synthetic chirp is deliberately active at every native window.
        runner = ToolRunner()
        report = validate_export(export, projection, runner=runner,
            verify_decoded_audio=lambda path, pcm: verify_rendered_speech(
                path, pcm, projection, {"moving": self.motion, "voice": voice}, self.assets,
                limits=DEFAULT_LIMITS, cancelled=runner.cancelled))
        evidence = report["pinned_audio_timing"]
        self.assertEqual(evidence["status"], "sampled_waveform_verified")
        self.assertEqual(evidence["examined_silence_interiors"], 2)
        witness, = evidence["segments"]
        self.assertEqual(witness["output_start_frame"], 100)
        self.assertEqual(witness["asset_revision_id"], voice.revision_id)
        self.assertEqual(witness["source_first_window_sample"], 0)
        self.assertEqual(witness["source_final_window_end_sample"], 39600)
        self.assertEqual(witness["compared_windows"], 50)
        self.assertLessEqual(witness["max_output_lag_frames"], evidence["max_lag_frames"])

        # One bounded decode samples exact source frames 0,6,12,... in the
        # finished 30-fps program. Assess each placement, not global variety.
        values = runner.run("ffmpeg", ["-nostdin", "-v", "error", "-threads", "1", "-filter_threads", "1",
            "-protocol_whitelist", "file,pipe", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0",
            "-i", str(export), "-map", "0:v:0", "-an", "-vf", r"select=not(mod(n\,6)),scale=16:16,format=gray",
            "-fps_mode", "passthrough", "-pix_fmt", "gray", "-f", "rawvideo", "-"], cwd=export.parent,
            timeout=90, output_limit=100000)
        self.assertEqual(len(values), ((1597 + 5) // 6) * 256)
        for p in request["video"]:
            with self.subTest(placement=p["id"]):
                samples = {values[i*256:i*256+256] for i in range(len(values) // 256)
                           if p["start_frame"] <= i*6 < p["end_frame"]}
                self.assertGreater(len(samples), 1)

        self.assertEqual(sha256_file(raw_audio), original)
        self.assertEqual(self.store.list_runs(), [])
