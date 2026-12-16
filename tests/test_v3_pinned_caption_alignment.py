"""Opt-in #82 output clocks and measured proof; no provider or word alignment."""
from array import array
from contextlib import ExitStack
from copy import deepcopy
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

from cutline.db import Store
from cutline.v3.assets import AssetStore
from cutline.v3.caption_alignment import METHOD, verify_pinned_caption_report
from cutline.v3.caption_audio_evidence import verify_rendered_speech
from cutline.v3.execution import TrustedScope, canonical, digest_json
from cutline.v3.media_probe import DEFAULT_LIMITS, MediaError, ToolRunner
from cutline.v3.registry import offline_profiles
from cutline.v3.render import offline_handlers
from cutline.v3.review_service import PLAYBACK_ATTESTATION, ReviewError, ReviewService
from cutline.v3.speech import CAPTION_COMPILER_VERSION, CAPTION_METHOD, NATIVE_RATE, SPEECH_COMPILER_VERSION
from cutline.v3.speech_execution import compile_pinned_speech, read_supported_revision
from cutline.v3.speech_media import synthesize_pinned_fixture
from cutline.v3.store import V3Store
from cutline.v3.timeline import read_timeline, webvtt
from cutline.v3.worker import Worker
from tools.v3_render_fixture import fixture_manifest


TEXT = "Go, go, 1,024 & café <tag> --> now!"
CASE = (("before", "silence", "", 300), ("voice", "narration", TEXT, 75), ("after", "silence", "", 75))


def scene(audio=CASE, *, four=True):
    base = fixture_manifest(4 if four else 2)
    lengths = (315, 21, 24, 90) if four else (450,)
    sources = (330, 90, 90, 90) if four else (450,)
    base["shots"] = base["shots"][:len(lengths)]
    base["events"] = base["events"][:len(lengths)]
    base["scenes"][0]["event_ids"] = [event["id"] for event in base["events"]]
    base["duration_policy"].update(target_frames=450, minimum_frames=450)
    base["timeline"].update(duration_frames=450, video=base["timeline"]["video"][:len(lengths)], audio=[])
    cursor = 0
    for shot, placement, frames, source_frames in zip(base["shots"], base["timeline"]["video"], lengths, sources, strict=True):
        shot["generation"]["duration_frames"] = source_frames
        placement.update(start_frame=cursor, duration_frames=frames)
        cursor += frames
    base["audio"] = []
    cursor = 0
    for name, kind, transcript, frames in audio:
        base["audio"].append({"id": name, "kind": kind, "text": transcript, "planned_duration_frames": frames,
                              "measured_duration_frames": None, "depends_on": []})
        base["timeline"]["audio"].append({"id": name + "_placement", "audio_id": name, "start_frame": cursor,
                                          "duration_frames": frames, "source_in_frame": 0})
        cursor += frames
    return base


def calibrated_native_samples(samples, *, aligned=4000, orthogonal=0):
    """Two disjoint, zero-mean pulse pairs in each 50 ms comparison window."""
    if samples % 800:
        raise AssertionError("The waveform calibrator needs full windows.")
    pcm = array("h", [0]) * samples
    for start in range(0, samples, 800):
        # Native offsets are multiples of 4. On the 48 kHz lag grid these
        # become indexes 39, 93, 115, 164. Different pairs cannot alias at
        # ±16 grid steps; the same pair cannot alias even across 33 steps.
        for position, value in ((156, aligned), (372, -aligned), (460, orthogonal), (656, -orthogonal)):
            pcm[start + position] = value
    return pcm


def fake_take(sample_count, *, tail=0, waveform=None):
    def write(utterance, directory, _runner, *, file_limit):
        target = directory / (utterance["utterance_id"] + ".wav")
        pcm = (waveform(sample_count - tail) if waveform is not None else
               array("h", (int(6000 * math.sin(2 * math.pi * 440 * index / NATIVE_RATE))
                           for index in range(sample_count - tail))))
        if sys.byteorder != "little":
            pcm.byteswap()
        with wave.open(str(target), "wb") as output:
            output.setparams((1, 2, NATIVE_RATE, 0, "NONE", "not compressed"))
            output.writeframes(pcm.tobytes() + b"\0\0" * tail)
        if target.stat().st_size >= file_limit:
            raise AssertionError("Fixture hit the file guard.")
        return target, "complete"
    return write


def fake_motion_read(path, **_kwargs):
    frames = int(path.read_bytes())
    return {"width": 720, "height": 1280, "fps_num": 30, "fps_den": 1, "frame_count": frames,
            "duration_num": frames, "duration_den": 30}


def fake_motion(context, destination):
    destination.write_text(str(context.node.request["shot"]["generation"]["duration_frames"]))
    return fake_motion_read(destination)


class CaptionEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name)
        self.workspace = Store(self.path / "workspace")
        self.scope = TrustedScope("owner", "default")
        self.store = V3Store(self.workspace, self.scope)
        self.assets = AssetStore(self.store)
        network = patch("socket.socket", side_effect=AssertionError("No network in fixture"))
        self.addCleanup(network.stop)
        self.network = network.start()
        for target in ("disk_preflight", "preflight_tools"):
            patcher = patch("cutline.v3.speech_media." + target)
            self.addCleanup(patcher.stop)
            patcher.start()

    def start(self, manifest, *, request, real=False, opt_in=True, samples=39600, tail=0, damage=None,
              restart_before_timeline=False, waveform=None):
        compiled = compile_pinned_speech(canonical(manifest), capabilities=offline_profiles(), scope=self.scope,
                                         caption_evidence=opt_in)
        self.assertTrue(compiled.valid, [issue.to_dict() for issue in compiled.issues])
        revision = compiled.revision
        run_id = self.store.create(revision, request_id=request)
        handlers = offline_handlers()
        if not real:
            handlers["video"] = fake_motion
        stack = ExitStack()
        with stack:
            if not real:
                stack.enter_context(patch("cutline.v3.timeline.probe_video", side_effect=fake_motion_read))
            spy = stack.enter_context(patch("cutline.v3.speech_media._fixture_take",
                                            side_effect=fake_take(samples, tail=tail, waveform=waveform)))
            if damage:
                def damaged(*args, **kwargs):
                    metadata = synthesize_pinned_fixture(*args, **kwargs)
                    damage(metadata)
                    return metadata
                stack.enter_context(patch("cutline.v3.render.synthesize_pinned_fixture", side_effect=damaged))
            worker = Worker(self.store, handlers=handlers)
            for _ in range(len(manifest["shots"]) + len(manifest["audio"])):
                self.assertTrue(worker.tick(run_id), self.store.get_run(run_id)["public_error"])
            if restart_before_timeline:
                self.assertIsNone(self.store.artifact_for_run(run_id, "_timeline"))
                self.workspace = Store(self.workspace.root, require_existing=True)
                self.store = V3Store(self.workspace, self.scope, initialize=False)
                self.assets = AssetStore(self.store)
                self.assertEqual(self.store.load_revision(run_id), revision)
                worker = Worker(self.store, handlers=handlers)
            self.assertTrue(worker.tick(run_id), self.store.get_run(run_id)["public_error"])
            self.assertEqual(spy.call_count, sum(len(node.request["speech"]["utterances"])
                                               for node in revision.nodes if node.kind == "audio"))
        return run_id, revision

    def saved(self, run_id, logical):
        identifier = self.store.artifact_for_run(run_id, logical)
        self.assertIsNotNone(identifier, self.store.get_run(run_id)["public_error"])
        return self.assets.get(identifier)

    def timeline(self, run_id):
        saved = self.saved(run_id, "_timeline")
        return read_timeline(self.assets.path(saved, verify=True)), saved.metadata.get("pinned_caption_evidence")

    def decoded_fixture(self, run_id, *, name, shift=0, muted=None, waveform=None):
        data, _ = self.timeline(run_id)
        frames = data["duration_frames"] * 1600
        output = array("h", [0]) * (frames * 2)
        assets = {entry["asset_id"]: self.saved(run_id, entry["asset_id"])
                  for entry in data["audio"] if entry["kind"] == "narration"}
        for entry in data["audio"]:
            if entry["kind"] != "narration":
                continue
            origin = entry["start_frame"] * 1600 + shift
            if waveform is not None:
                native = waveform(entry["sample_count"])
            else:
                with wave.open(str(self.assets.path(assets[entry["asset_id"]], verify=True)), "rb") as source:
                    native = array("h", source.readframes(entry["sample_count"]))
                    if sys.byteorder != "little":
                        native.byteswap()
            for index, sample in enumerate(native):
                position = origin + index * 3
                output[2 * position:2 * position + 6] = array("h", [sample]) * 6
        if muted is not None:
            start, end = muted
            output[2 * start:2 * end] = array("h", [0]) * (2 * (end - start))
        if sys.byteorder != "little":
            output.byteswap()
        target = self.path / (name + ".wav")
        with wave.open(str(target), "wb") as pcm:
            pcm.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            pcm.writeframes(output.tobytes())
        return target, {"sample_count": frames, "sample_rate": 48000, "channels": 2}, assets

    def test_new_caption_policy_is_durable_and_rehashed_forgery_rejected(self):
        data = canonical(scene())
        profiles = offline_profiles()
        previous = compile_pinned_speech(data, capabilities=profiles, scope=self.scope).revision
        self.assertEqual(previous.compiler_version, SPEECH_COMPILER_VERSION)
        run_id, current = self.start(scene(), request="durable-caption-pin", restart_before_timeline=True)
        self.assertEqual(current.compiler_version, CAPTION_COMPILER_VERSION)
        self.assertNotEqual(previous.revision_id, current.revision_id)
        historical = next(node for node in previous.nodes if node.kind == "timeline")
        pinned = next(node for node in current.nodes if node.kind == "timeline")
        self.assertNotIn("caption_method", historical.request)
        self.assertEqual(pinned.request["caption_method"], CAPTION_METHOD)
        self.assertEqual(self.timeline(run_id)[1]["method"], CAPTION_METHOD)
        original = current.to_dict()
        self.assertEqual(read_supported_revision(original), current)
        forged = deepcopy(original)
        next(node for node in forged["nodes"] if node["kind"] == "timeline")["request"]["caption_method"] = "unknown"
        forged["digest"] = digest_json({key: value for key, value in forged.items() if key not in
                                      {"digest", "revision_id", "provider_dispatch_authorized", "production_qualified"}})
        forged["revision_id"] = "execution_" + forged["digest"]
        with self.assertRaisesRegex(ValueError, "caption method"):
            read_supported_revision(forged)

    def test_native_sample_window_spans_three_cuts_and_legacy_default_is_unchanged(self):
        run_id, revision = self.start(scene(), request="bridge")
        data, report = self.timeline(run_id)
        cue, = data["captions"]
        self.assertEqual((cue["start_ms"], cue["end_ms"]), (10000, 12475))
        self.assertEqual([e["start_frame"] for e in data["video"]][1:], [315, 336, 360])
        self.assertEqual(cue["text"], TEXT)
        self.assertEqual((report["method"], report["status"], report["precision"], report["word_alignment"]),
                         (METHOD, "measured_utterance_windows", "utterance_window", False))
        segment, = report["segments"]
        self.assertEqual((segment["sample_rate"], segment["sample_count"], segment["output_start_frame"]),
                         (NATIVE_RATE, 39600, 300))
        window, = segment["windows"]
        self.assertEqual((window["start_sample"], window["end_sample"]), (0, 39600))
        self.assertEqual(Fraction(data["audio"][1]["duration_frames"], 30) - Fraction(39600, NATIVE_RATE),
                         Fraction(25, 1000))
        self.assertEqual(verify_pinned_caption_report(data, report, revision), report)
        altered = dict(report, word_alignment=True)
        with self.assertRaisesRegex(MediaError, "saved measured captions"):
            verify_pinned_caption_report(data, altered, revision)
        rehashed = deepcopy(report)
        rehashed["segments"][0]["windows"][0]["start_ms"] += 1
        rehashed["report_sha256"] = digest_json({k: v for k, v in rehashed.items() if k != "report_sha256"})
        with self.assertRaisesRegex(MediaError, "saved measured captions"):
            verify_pinned_caption_report(data, rehashed, revision)
        legacy_id, _ = self.start(scene(), request="legacy", opt_in=False)
        legacy, legacy_report = self.timeline(legacy_id)
        self.assertEqual((legacy["caption_status"], legacy["captions"], legacy_report), ("inconclusive", [], None))
        self.assertNotIn("line:76%", webvtt(legacy))

    def test_adjacent_fractional_audio_windows_do_not_overlap(self):
        audio = (("before", "silence", "", 1), ("first", "narration", "Go, go.", 30),
                 ("second", "narration", "Now count 1,024.", 30), ("after", "silence", "", 389))
        run_id, _ = self.start(scene(audio, four=False), request="adjacent", samples=NATIVE_RATE)
        data, report = self.timeline(run_id)
        self.assertEqual(len(data["video"]), 1)
        self.assertEqual([(c["start_ms"], c["end_ms"], c["text"]) for c in data["captions"]],
                         [(34, 1033, "Go, go."), (1034, 2033, "Now count 1,024.")])
        self.assertEqual([segment["output_start_frame"] for segment in report["segments"]], [1, 31])

    def test_declared_join_is_preserved_and_bad_or_unreadable_evidence_is_inconclusive(self):
        audio = (("voice", "narration", "Go, go. Count 1,024.", 66), ("after", "silence", "", 384))
        run_id, _ = self.start(scene(audio, four=False), request="join", samples=NATIVE_RATE)
        data, report = self.timeline(run_id)
        self.assertEqual([(c["start_ms"], c["end_ms"]) for c in data["captions"]], [(0, 1000), (1200, 2200)])
        self.assertEqual([w["start_sample"] for w in report["segments"][0]["windows"]], [0, 19200])

        def mutate(metadata):
            metadata["speech"]["utterances"][1]["start_sample"] += 1

        broken_id, _ = self.start(scene(audio, four=False), request="gap", samples=NATIVE_RATE, damage=mutate)
        broken_data, broken_report = self.timeline(broken_id)
        self.assertEqual((broken_data["caption_status"], broken_data["captions"]), ("inconclusive", []))
        self.assertEqual(broken_report["segments"][0]["reason"], "WINDOW_LAYOUT_UNVERIFIED")

        unreadable = (("voice", "narration", "Unreasonablylongunbreakablereadabilitycheckforthecaption.", 30),
                      ("after", "silence", "", 420))
        bad_id, _ = self.start(scene(unreadable, four=False), request="unreadable", samples=NATIVE_RATE)
        bad_data, bad_report = self.timeline(bad_id)
        self.assertEqual((bad_data["caption_status"], bad_data["captions"]), ("inconclusive", []))
        self.assertEqual(bad_report["segments"][0]["reason"], "CAPTION_READABILITY_UNVERIFIED")

    def test_mixed_track_is_partial_and_silent_track_is_not_applicable(self):
        two = (("first", "narration", "Go, go.", 30), ("second", "narration", "Now count 1,024.", 30),
               ("after", "silence", "", 390))

        def later_window_missing(metadata):
            if metadata["speech"]["audio_segment_id"] == "second":
                metadata["speech"]["utterances"].clear()

        def saved_sidecar(run_id):
            video = {"width": 720, "height": 1280, "fps_num": 30, "fps_den": 1,
                     "frame_count": 450, "duration_num": 450, "duration_den": 30}

            def fake_render(context, destination):
                destination.write_bytes(b"fixture graph witness; not a media qualification")
                return {**video, "timeline_digest": context.inputs["_timeline"].sha256}

            decoded, metadata, _ = self.decoded_fixture(run_id, name=run_id)

            def fake_export(path, data, *, verify_decoded_audio, **_kwargs):
                return {"schema_version": "cutline.media-verification.v1", "technical_status": "pass",
                        "creative_status": "not_reviewed", "video": video, "audio": metadata,
                        "artifact_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                        "timeline_digest": digest_json(data), "source_revisions": data["source_revisions"],
                        "source_hashes": data["source_hashes"], "captions": {"status": data["caption_status"]},
                        "pinned_audio_timing": verify_decoded_audio(decoded, metadata)}

            worker = Worker(self.store, handlers={**offline_handlers(), "render": fake_render})
            with patch("cutline.v3.render._sources"), patch("cutline.v3.render.validate_export", side_effect=fake_export):
                worker.run_until_idle(run_id)
            state = self.store.get_run(run_id)
            self.assertEqual(state["state"], "review", state["public_error"])
            asset = self.saved(run_id, "_captions")
            return asset, self.assets.path(asset, verify=True).read_text()

        mixed_id, mixed_revision = self.start(scene(two, four=False), request="partial",
                                               samples=NATIVE_RATE, damage=later_window_missing)
        data, proof = self.timeline(mixed_id)
        self.assertEqual((data["caption_status"], proof["coverage"], proof["confidence"]),
                         ("inconclusive", "partial_preview", "inconclusive"))
        self.assertEqual([cue["text"] for cue in data["captions"]], ["Go, go."])
        self.assertEqual([segment["status"] for segment in proof["segments"]],
                         ["measured_utterance_windows", "inconclusive"])
        self.assertEqual(verify_pinned_caption_report(data, proof, mixed_revision), proof)
        partial_caption, partial_text = saved_sidecar(mixed_id)
        self.assertIn("Partial preview; this does not cover the whole narration.", partial_text)
        self.assertIn("Go, go.", partial_text)
        self.assertNotIn("Now count 1,024.", partial_text)
        self.assertEqual(partial_caption.metadata["caption_delivery"],
                         {"schema_version": "cutline.pinned-caption-delivery.v1", "coverage": "partial_preview",
                          "complete": False, "cue_count": 1, "caption_sha256": partial_caption.sha256,
                          "caption_report_sha256": proof["report_sha256"], "timeline_sha256": proof["timeline_sha256"]})
        self.saved(mixed_id, "_render")  # Clean video remains available in the pipeline.
        review = ReviewService(self.store)
        session = review.create_session(mixed_id, {"request_id": "partial-review"})
        self.assertEqual(session["binding"]["caption_delivery"]["caption_revision_id"], partial_caption.revision_id)
        self.assertEqual(session["binding"]["caption_delivery"]["coverage"], "partial_preview")
        self.assertFalse(session["binding"]["caption_evidence_available"])
        with self.assertRaises(ReviewError) as held:
            review.record_evidence(mixed_id, session["session_id"],
                {"request_id": "compare", "kind": "caption_comparison", "start_frame": 0, "end_frame": 450,
                 "attestation": PLAYBACK_ATTESTATION, "note": "Synthetic partial track evidence fixture."})
        self.assertEqual(held.exception.code, "REVIEW_CAPTIONS_UNAVAILABLE")
        self.assertTrue(review.session(mixed_id, session["session_id"])["current_binding"])
        silent_id, silent_revision = self.start(scene((("silence", "silence", "", 450),), four=False), request="silent")
        silent, silent_proof = self.timeline(silent_id)
        self.assertEqual((silent["caption_status"], silent["captions"], silent_proof["coverage"]),
                         ("not_applicable", [], "not_applicable"))
        self.assertEqual(verify_pinned_caption_report(silent, silent_proof, silent_revision), silent_proof)
        silent_asset, silent_text = saved_sidecar(silent_id)
        self.assertIn("Intentionally silent; captions do not apply.", silent_text)
        self.assertNotIn("-->", silent_text)
        self.assertEqual(silent_asset.metadata["caption_delivery"]["coverage"], "not_applicable")
        self.assertFalse(silent_asset.metadata["caption_delivery"]["complete"])
        session = review.create_session(silent_id, {"request_id": "silent-review"})
        self.assertEqual(session["binding"]["caption_delivery"]["coverage"], "not_applicable")
        self.assertNotIn("caption_accuracy", session["applicable_dimensions"])

    def test_bad_window_tail_and_empty_transcript_are_held_without_regenerating(self):
        for frames, code in ((74, "SPEECH_WINDOW_SHORT"), (76, "SPEECH_WINDOW_EXTRA_SILENCE")):
            with self.subTest(code=code):
                changes = (CASE[0], (*CASE[1][:3], frames), (*CASE[2][:3], 150 - frames))
                run_id, _ = self.start(scene(changes), request=code)
                self.assertIn(code, self.store.get_run(run_id)["public_error"])
                self.assertIsNone(self.store.artifact_for_run(run_id, "_timeline"))
                self.saved(run_id, "voice")
        tail_run, _ = self.start(scene(), request="tail", tail=NATIVE_RATE)
        self.assertIn("SPEECH_UNEXPLAINED_TAIL", self.store.get_run(tail_run)["public_error"])
        self.saved(tail_run, "voice")
        empty = (("voice", "narration", "", 30), ("after", "silence", "", 420))
        invalid = compile_pinned_speech(canonical(scene(empty, four=False)),
                                        capabilities=offline_profiles(), scope=self.scope)
        self.assertFalse(invalid.valid)
        self.assertIn("AUDIO_INTENT", [issue.code for issue in invalid.issues])

    def test_runtime_waveform_checks_hold_shifted_and_partly_missing_delivery(self):
        run_id, _ = self.start(scene(), request="runtime-compare")
        data, _ = self.timeline(run_id)
        for name, options, wanted in (
            ("aligned", {}, None),
            ("shifted", {"shift": 4800}, "SPEECH_OUTPUT_SHIFT_OR_LOSS"),
            ("missing", {"muted": (11 * 48000, 11 * 48000 + 9600)}, "SPEECH_OUTPUT_SHIFT_OR_LOSS"),
        ):
            with self.subTest(name=name):
                path, meta, assets = self.decoded_fixture(run_id, name=name, **options)
                check = lambda: verify_rendered_speech(path, meta, data, assets, self.assets,
                                                       limits=DEFAULT_LIMITS, cancelled=lambda: False)
                if wanted:
                    with self.assertRaises(MediaError) as error:
                        check()
                    self.assertEqual(error.exception.code, wanted)
                else:
                    evidence = check()
                    self.assertEqual(evidence["status"], "sampled_waveform_verified")
                    self.assertFalse(evidence["word_alignment"])
                    self.assertGreater(evidence["segments"][0]["compared_windows"], 40)

    def assert_calibrated_waveform(self, run_id, data, *, wanted, shift=0, aligned=4000, orthogonal=0):
        path, meta, assets = self.decoded_fixture(
            run_id, name="calibrated", shift=shift,
            waveform=lambda samples: calibrated_native_samples(samples, aligned=aligned, orthogonal=orthogonal))

        def check():
            return verify_rendered_speech(path, meta, data, assets, self.assets,
                                          limits=DEFAULT_LIMITS, cancelled=lambda: False)

        if not wanted:
            with self.assertRaises(MediaError) as error:
                check()
            self.assertEqual(error.exception.code, "SPEECH_OUTPUT_SHIFT_OR_LOSS")
            return
        evidence = check()
        self.assertEqual(evidence["status"], "sampled_waveform_verified")
        self.assertEqual(evidence["max_lag_frames"], 192)
        self.assertFalse(evidence["word_alignment"])
        self.assertEqual(evidence["examined_silence_interiors"], 2)
        segment, = evidence["segments"]
        self.assertEqual((segment["asset_revision_id"], segment["output_start_frame"]),
                         (assets["voice"].revision_id, 300))
        self.assertEqual((segment["source_first_window_sample"], segment["source_final_window_end_sample"],
                          segment["compared_windows"], segment["max_output_lag_frames"]),
                         (0, 40000, 50, abs(shift)))

    def test_calibrated_decoded_waveform_confidence_and_minimum_energy_boundaries(self):
        run_id, _ = self.start(scene(four=False), request="confidence-boundaries", samples=40000,
                               waveform=calibrated_native_samples)
        data, _ = self.timeline(run_id)
        # For disjoint equal-energy, zero-mean pairs, r² = a²/(a²+b²);
        # this independent exact oracle doesn't use the decoder's dot product
        # or any implementation constants. Correlation must also be positive.
        limit_r2 = Fraction(9, 25)
        for name, aligned, orthogonal, expected_order, wanted in (
            ("just above r=0.60", 3000, 3950, 1, True),
            ("equal to r=0.60", 3000, 4000, 0, True),
            ("just below r=0.60", 3000, 4050, -1, False),
            ("full energy, uncorrelated", 0, 4000, -1, False),
            ("full energy, polarity reversed", -4000, 0, 1, False),
        ):
            with self.subTest(name=name):
                r2 = Fraction(aligned ** 2, aligned ** 2 + orthogonal ** 2)
                self.assertEqual((r2 > limit_r2) - (r2 < limit_r2), expected_order)
                self.assertGreater(Fraction(aligned ** 2 + orthogonal ** 2, 4000 ** 2), Fraction(1, 16))
                self.assert_calibrated_waveform(run_id, data, aligned=aligned, orthogonal=orthogonal, wanted=wanted)
        # Mere scalar gain gives perfect positive correlation; only the
        # independent energy floor distinguishes these three cases.
        for gain, expected_order, wanted in ((1001, 1, True), (1000, 0, True), (999, -1, False)):
            with self.subTest(gain=gain):
                energy_ratio = Fraction(gain ** 2, 4000 ** 2)
                minimum = Fraction(1, 16)
                self.assertEqual((energy_ratio > minimum) - (energy_ratio < minimum), expected_order)
                self.assert_calibrated_waveform(run_id, data, aligned=gain, wanted=wanted)
        self.network.assert_not_called()

    def test_calibrated_decoded_waveform_lag_boundary_in_48k_samples(self):
        run_id, _ = self.start(scene(four=False), request="lag-boundaries", samples=40000,
                               waveform=calibrated_native_samples)
        data, _ = self.timeline(run_id)
        for direction in (-1, 1):
            for magnitude, wanted in ((180, True), (192, True), (204, False)):
                shift = direction * magnitude
                with self.subTest(shift_48k_samples=shift):
                    self.assert_calibrated_waveform(run_id, data, wanted=wanted, shift=shift)
        self.network.assert_not_called()

    def test_pinned_timeline_holds_one_native_sample_outside_either_placement_edge(self):
        # At 16 kHz, 40,000 samples exactly fill 75 frames, and leave
        # exactly one frame of allowed slack in a 76-frame slot.
        for frames, samples, hold in (
            (75, 39999, None), (75, 40000, None), (75, 40001, "SPEECH_WINDOW_SHORT"),
            (76, 40001, None), (76, 40000, None), (76, 39999, "SPEECH_WINDOW_EXTRA_SILENCE"),
        ):
            with self.subTest(frames=frames, native_samples=samples):
                edit = (CASE[0], (*CASE[1][:3], frames), (*CASE[2][:3], 150 - frames))
                run_id, revision = self.start(scene(edit, four=False), request=f"edge-{frames}-{samples}",
                                              samples=samples, restart_before_timeline=True)
                speech = self.saved(run_id, "voice")
                self.assertEqual((speech.metadata["sample_count"], speech.metadata["sample_rate"]), (samples, 16000))
                self.assertEqual(self.store.load_revision(run_id), revision)
                if hold:
                    run = self.store.get_run(run_id)
                    self.assertEqual(run["state"], "hold")
                    self.assertTrue(run["public_error"].startswith(hold + ":"), run["public_error"])
                    self.assertIsNone(self.store.artifact_for_run(run_id, "_timeline"))
                    self.assertIsNone(self.store.artifact_for_run(run_id, "_render"))
                    continue
                data, report = self.timeline(run_id)
                self.assertEqual(verify_pinned_caption_report(data, report, revision), report)
                narration = data["audio"][1]
                segment, = report["segments"]
                self.assertEqual((narration["start_frame"], narration["duration_frames"],
                                  narration["sample_count"], narration["asset_revision_id"]),
                                 (300, frames, samples, speech.revision_id))
                self.assertEqual((segment["asset_revision_id"], segment["content_sha256"], segment["request_sha256"]),
                                 (speech.revision_id, speech.sha256, speech.metadata["speech"]["request_sha256"]))
                remaining = Fraction(frames, 30) - Fraction(samples, 16000)
                expected = [] if not remaining else [{
                    "code": "AUDIO_FRAME_ROUNDING", "asset_id": "voice",
                    "silence_num": remaining.numerator, "silence_den": remaining.denominator,
                }]
                self.assertEqual([item for item in data["diagnostics"] if item["code"] == "AUDIO_FRAME_ROUNDING"], expected)
                cue, = data["captions"]
                actual_end_ms = Fraction(10000) + Fraction(samples, 16)
                self.assertEqual((cue["start_ms"], cue["end_ms"]),
                                 (10000, actual_end_ms.numerator // actual_end_ms.denominator))
                self.assertLess(actual_end_ms - cue["end_ms"], 1)
        self.network.assert_not_called()

    def test_native_activity_threshold_marks_63_inconclusive_and_64_measured(self):
        for magnitude, wanted in ((63, False), (64, True)):
            with self.subTest(native_magnitude=magnitude):
                # End on a negative sample to verify measurement is absolute.
                def waveform(count):
                    return array("h", (magnitude if index % 2 == 0 else -magnitude for index in range(count)))

                run_id, revision = self.start(scene(four=False), request=f"native-activity-{magnitude}",
                                              samples=40000, waveform=waveform)
                native = self.saved(run_id, "voice")
                self.assertEqual(native.metadata["peak_sample"], magnitude)
                data, report = self.timeline(run_id)
                self.assertEqual(verify_pinned_caption_report(data, report, revision), report)
                segment, = report["segments"]
                window, = segment["windows"]
                if wanted:
                    self.assertEqual((report["status"], report["coverage"], segment["reason"]),
                                     ("measured_utterance_windows", "complete", None))
                    self.assertEqual((window["first_active_sample"], window["active_end_sample"]), (0, 40000))
                    cue, = data["captions"]
                    self.assertEqual((cue["start_ms"], cue["end_ms"]), (10000, 12500))
                else:
                    self.assertEqual((report["status"], report["coverage"], segment["reason"]),
                                     ("inconclusive", "inconclusive", "ACTIVITY_UNVERIFIED"))
                    self.assertEqual((window["first_active_sample"], window["active_end_sample"]), (None, None))
                    self.assertEqual(data["captions"], [])
        self.network.assert_not_called()

    def test_native_quiet_tail_holds_one_sample_above_500_milliseconds(self):
        for tail, wanted in ((8000, True), (8001, False)):
            with self.subTest(native_tail_samples=tail):
                run_id, revision = self.start(scene(four=False), request=f"native-tail-{tail}",
                                              samples=40000, tail=tail,
                                              waveform=lambda count: array("h", [-4000]) * count)
                asset = self.saved(run_id, "voice")
                with wave.open(str(self.assets.path(asset, verify=True)), "rb") as raw:
                    self.assertEqual((raw.getframerate(), raw.getnframes()), (16000, 40000))
                    raw.setpos(40000 - tail - 1)
                    self.assertEqual(int.from_bytes(raw.readframes(1), "little", signed=True), -4000)
                    self.assertEqual(raw.readframes(tail), b"\0\0" * tail)
                if not wanted:
                    run = self.store.get_run(run_id)
                    self.assertEqual(run["state"], "hold")
                    self.assertTrue(run["public_error"].startswith("SPEECH_UNEXPLAINED_TAIL:"), run["public_error"])
                    self.assertIsNone(self.store.artifact_for_run(run_id, "_timeline"))
                    self.assertIsNone(self.store.artifact_for_run(run_id, "_render"))
                    continue
                data, report = self.timeline(run_id)
                self.assertEqual(verify_pinned_caption_report(data, report, revision), report)
                self.assertEqual((report["status"], report["coverage"]), ("measured_utterance_windows", "complete"))
                segment, = report["segments"]
                window, = segment["windows"]
                self.assertEqual((segment["asset_revision_id"], segment["content_sha256"]), (asset.revision_id, asset.sha256))
                self.assertEqual((window["first_active_sample"], window["active_end_sample"], window["end_sample"]),
                                 (0, 32000, 40000))
                self.assertEqual(Fraction(window["end_sample"] - window["active_end_sample"], 16000), Fraction(1, 2))
        self.network.assert_not_called()

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")), "Actual offline media tools required")
    def test_worker_resume_keeps_absolute_captions_and_decoded_export_activity(self):
        run_id, revision = self.start(scene(), request="export", real=True, restart_before_timeline=True)
        before = self.saved(run_id, "_timeline")
        native = self.saved(run_id, "voice")
        timeline, proof = self.timeline(run_id)
        raw = self.assets.path(native, verify=True).read_bytes()
        # Re-open under the default factory: the completed timeline carries the
        # exact renderer choice. No timeline reconstruction or second speech.
        with patch("cutline.v3.render.compile_pinned_caption_timeline", side_effect=AssertionError("No new timeline")), \
                patch("cutline.v3.render.synthesize_pinned_fixture", side_effect=AssertionError("No new speech")):
            self.workspace = Store(self.workspace.root, require_existing=True)
            self.store = V3Store(self.workspace, self.scope, initialize=False)
            self.assets = AssetStore(self.store)
            Worker(self.store, handlers=offline_handlers()).run_until_idle(run_id)
        self.assertEqual(self.store.get_run(run_id)["state"], "review", self.store.get_run(run_id)["public_error"])
        self.assertEqual(self.saved(run_id, "_timeline"), before)
        self.assertEqual(self.timeline(run_id), (timeline, proof))
        self.assertEqual(self.assets.path(self.saved(run_id, "voice"), verify=True).read_bytes(), raw)
        caption_asset = self.saved(run_id, "_captions")
        vtt = self.assets.path(caption_asset, verify=True).read_text()
        self.assertIn("00:00:10.000 --> 00:00:12.475 line:76% position:50% size:80% align:center", vtt)
        self.assertIn("Go, go, 1,024 &amp; café &lt;tag&gt; --&gt; now!", vtt)
        self.assertIn("No word alignment.", vtt)
        self.assertNotIn("<tag>", vtt)
        verification = self.assets.path(self.saved(run_id, "_verification"), verify=True)
        report = json.loads(verification.read_bytes())
        self.assertEqual((report["technical_status"], report["captions"]["word_alignment"]), ("pass", False))
        self.assertEqual(report["pinned_caption_evidence_sha256"], proof["report_sha256"])
        delivery = report["caption_delivery"]
        self.assertEqual(delivery, {**caption_asset.metadata["caption_delivery"],
                                     "caption_revision_id": caption_asset.revision_id})
        self.assertEqual((delivery["complete"], delivery["coverage"], delivery["caption_sha256"]),
                         (True, "complete", caption_asset.sha256))
        self.assertEqual(report["pinned_audio_timing"]["status"], "sampled_waveform_verified")
        self.assertFalse(report["pinned_audio_timing"]["word_alignment"])
        review = ReviewService(self.store)
        session = review.create_session(run_id, {"request_id": "complete-caption-review"})
        self.assertEqual(session["binding"]["caption_delivery"], delivery)
        self.assertTrue(session["binding"]["caption_evidence_available"])
        self.assertTrue(review.session(run_id, session["session_id"])["current_binding"])
        if shutil.which("node"):
            import base64
            from cutline.server import Studio
            from test_v3_review_ui import HumanReviewUI
            with patch.dict(os.environ, {"PATH": os.environ.get("PATH", os.defpath), "CUTLINE_V3_OFFLINE": "1",
                                         "CUTLINE_V3_REVIEW_UI": "1", "CUTLINE_ENABLE_LIVE": "0"}, clear=True):
                self.run_id = run_id
                self.studio = Studio(self.workspace, "pinned-caption-review-fixture")
                self.auth = "Basic " + base64.b64encode(b"owner:pinned-caption-review-fixture").decode()
                self.cookie = ""
                self.call = HumanReviewUI.call.__get__(self)
                self.assertEqual(sum(r["method"] == "POST" for r in HumanReviewUI.dom(self, "pinned_caption_copy")), 1)
        output = self.assets.path(self.saved(run_id, "_render"), verify=True)
        self.assertEqual(report["artifact_sha256"], hashlib.sha256(output.read_bytes()).hexdigest())
        self.assertEqual(self.store.load_revision(run_id), revision)
        decoded = self.path / "delivered.wav"
        ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-protocol_whitelist", "file",
            "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0", "-i", str(output), "-map", "0:a:0",
            "-vn", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", "-f", "wav", str(decoded)],
            cwd=self.path, timeout=30, file_limit=4_000_000)
        with wave.open(str(decoded), "rb") as source:
            self.assertEqual((source.getframerate(), source.getnchannels()), (48000, 2))
            def peak(a_ms, b_ms):
                source.setpos(a_ms * 48)
                samples = array("h", source.readframes((b_ms - a_ms) * 48))
                if sys.byteorder != "little":
                    samples.byteswap()
                return max(map(abs, samples))
            # Calibrated signal, not lexical/first-word recognition. Inspect
            # time windows in the real decoded MP4 instead of the source WAV.
            self.assertLess(peak(9800, 9950), 100)
            for a, b in ((10025, 10065), (10510, 10550), (11210, 11250), (12010, 12050), (12400, 12445)):
                self.assertGreater(peak(a, b), 1000)
            self.assertLess(peak(12530, 12600), 100)
        self.network.assert_not_called()
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        if evidence_dir := os.environ.get("CUTLINE_PINNED_CAPTION_EVIDENCE_DIR"):
            dest = Path(evidence_dir)
            dest.mkdir(parents=True, exist_ok=False)
            shutil.copyfile(output, dest / "export.mp4")
            (dest / "captions.vtt").write_text(vtt, encoding="utf-8")
            for name, data in (("timeline", timeline), ("caption-evidence", proof), ("verification", report)):
                (dest / (name + ".json")).write_text(canonical(data) + "\n", encoding="utf-8")
