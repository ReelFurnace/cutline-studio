"""Synthetic speech-only evidence via the durable V3 graph and worker."""
from dataclasses import replace
import hashlib
import json
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

from cutline.db import Conflict, Store
from cutline.v3.assets import AssetStore
from cutline.v3.audio import mix_audio
from cutline.v3.execution import ExecutionRevision, TrustedScope, canonical, compile_execution, digest_json
from cutline.v3.media_probe import DEFAULT_LIMITS, MediaError, disk_preflight, preflight_tools
from cutline.v3.registry import offline_profiles
from cutline.v3.render import offline_handlers
from cutline.v3.speech import JOIN_PAUSE_SAMPLES, NATIVE_RATE, SPEECH_COMPILER_VERSION
from cutline.v3.speech_execution import compile_pinned_speech, read_supported_revision
from cutline.v3.speech_media import _fixture_take as run_local_take, synthesize_pinned_fixture
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from tools.v3_render_fixture import fixture_manifest


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "v3_speech_transcripts.json"
TRANSCRIPTS = {case["id"]: case for case in json.loads(FIXTURE_PATH.read_text())["transcripts"]}
SAMPLE_COUNT = 4800


class InterruptedAfterPersistence(BaseException):
    pass


def manifest(case="long-take", *, shots=2, voice_frames=390):
    data = fixture_manifest(2 if shots == 1 else shots,
                            speech_metadata={"sample_count": voice_frames * 1600, "sample_rate": 48000})
    data["audio"][0]["text"] = TRANSCRIPTS[case]["exact_text"]
    if shots == 1:
        data["shots"] = data["shots"][:1]
        data["events"] = data["events"][:1]
        data["scenes"][0]["event_ids"] = [data["events"][0]["id"]]
        data["shots"][0]["generation"]["duration_frames"] = 450
        data["timeline"]["duration_frames"] = 450
        data["timeline"]["video"] = data["timeline"]["video"][:1]
        data["timeline"]["video"][0]["duration_frames"] = 450
        data["timeline"]["audio"][1]["duration_frames"] = 450 - voice_frames
        data["audio"][1]["planned_duration_frames"] = 450 - voice_frames
    return data


def speech_node(revision):
    return next(node for node in revision.nodes if node.kind == "audio")


def native_pcm(index):
    peak = 5000 + index
    return peak.to_bytes(2, "little", signed=True) + (-peak).to_bytes(2, "little", signed=True)


def fake_take(utterance, directory, runner, *, file_limit):
    destination = directory / (utterance["utterance_id"] + ".wav")
    with wave.open(str(destination), "wb") as output:
        output.setparams((1, 2, NATIVE_RATE, 0, "NONE", "not compressed"))
        output.writeframes(native_pcm(utterance["start_char"]) * (SAMPLE_COUNT // 2))
    return destination, "complete"


def fake_motion(context, destination):
    destination.write_bytes(b"synthetic metadata/graph witness only")
    frames = context.node.request["shot"]["generation"]["duration_frames"]
    return {"width": 720, "height": 1280, "fps_num": 30, "fps_den": 1,
            "frame_count": frames, "duration_num": frames, "duration_den": 30}


class PinnedSpeechTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Store(Path(self.temp.name) / "workspace")
        self.scope = TrustedScope("owner", "default")
        self.store = V3Store(self.workspace, self.scope)
        self.assets = AssetStore(self.store)
        for target, options in (
            ("cutline.v3.speech_media.preflight_tools", {}),
            ("cutline.v3.speech_media.disk_preflight", {}),
            ("cutline.v3.speech_media._fixture_take", {"side_effect": fake_take}),
            ("socket.socket", {"side_effect": AssertionError("Network forbidden in this offline fixture")}),
        ):
            mock = patch(target, **options)
            handle = mock.start()
            self.addCleanup(mock.stop)
            if target.endswith("._fixture_take"):
                self.take = handle
            elif target == "socket.socket":
                self.network = handle

    def compilation(self, data, **kwargs):
        return compile_pinned_speech(canonical(data), capabilities=offline_profiles(), scope=self.scope, **kwargs)

    def compile(self, data, **kwargs):
        result = self.compilation(data, **kwargs)
        self.assertTrue(result.valid, result.issues)
        return result.revision

    def worker(self, **handlers):
        return Worker(self.store, handlers={**offline_handlers(), "video": fake_motion, **handlers})

    def ready_to_speak(self, revision, request="fixture-run"):
        run_id = self.store.create(revision, request_id=request)
        worker = self.worker()
        for _ in revision.manifest["shots"]:
            self.assertTrue(worker.tick(run_id))
        self.assertIsNone(self.store.artifact_for_run(run_id, "voice"))
        return run_id, worker

    def attempts(self, run_id):
        with self.store.tx(False) as cx:
            rows = cx.execute("SELECT id,state,asset_revision_id,receipt,transport,request_digest FROM v3_attempts "
                              "WHERE run_id=? AND node_id='audio:voice' ORDER BY rowid", (run_id,))
            return [tuple(row) for row in rows]

    def assert_no_exposure(self):
        with self.workspace.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

    def test_exact_fixture_transcripts_speaker_controls_and_original_rate_pin(self):
        for name, case in TRANSCRIPTS.items():
            with self.subTest(name=name):
                revision = self.compile(manifest(name))
                speech = speech_node(revision).request["speech"]
                self.assertEqual(revision.compiler_version, SPEECH_COMPILER_VERSION)
                self.assertEqual(speech["text"], case["exact_text"])
                self.assertEqual(speech["transcript_sha256"], hashlib.sha256(case["exact_text"].encode()).hexdigest())
                self.assertEqual([take["text"] for take in speech["utterances"]], case["phrases"])
                for index, take in enumerate(speech["utterances"]):
                    self.assertEqual(take["text"], speech["text"][take["start_char"]:take["end_char"]])
                    self.assertEqual(take["pause_before_samples"], JOIN_PAUSE_SAMPLES if index else 0)
                self.assertEqual(len({u["utterance_id"] for u in speech["utterances"]}), len(case["phrases"]))
                self.assertEqual(speech["speaker_id"], "narrator-main")
                self.assertEqual(speech["language"], "en-US")
                self.assertEqual(speech["voice"], "offline-flite-slt")
                self.assertEqual(speech["settings"]["sample_rate"], NATIVE_RATE)
                self.assertIsNone(speech["credential_version"])
                self.assertFalse(speech["auto_paid_retry"])
                self.assertEqual(speech["pronunciation_notes"], [])
                self.assertEqual(speech["supported_custom_controls"], [])
                self.assertEqual(speech["request_sha256"], digest_json(
                    {k: v for k, v in speech.items() if k != "request_sha256"}))
                self.assertEqual(read_supported_revision(revision.to_dict()), revision)
        self.take.assert_not_called()

    def test_scene_and_shot_counts_do_not_set_phrase_count_or_request_identity(self):
        one = self.compile(manifest("long-take", shots=1))
        self.assertEqual((len(one.manifest["shots"]), len(speech_node(one).request["speech"]["utterances"])), (1, 3))
        two = self.compile(manifest("cross-cuts", shots=2))
        four = self.compile(manifest("cross-cuts", shots=4))
        self.assertEqual(speech_node(two).request["speech"], speech_node(four).request["speech"])
        speech = speech_node(four).request["speech"]
        self.assertEqual(len(speech["utterances"]), 1)
        self.assertNotIn("shots", speech)
        self.assertNotIn("across all four clips", canonical(speech))
        self.assertEqual(sum(0 < p["start_frame"] < four.manifest["timeline"]["audio"][0]["duration_frames"]
                             for p in four.manifest["timeline"]["video"]), 3)
        silence = next(n for n in four.nodes if n.kind == "silence")
        self.assertNotIn("speech", silence.request)

    def test_pinned_raw_pcm_metadata_exact_join_and_silence_without_synthesis(self):
        revision = self.compile(manifest(shots=1))
        run_id, worker = self.ready_to_speak(revision)
        self.assertTrue(worker.tick(run_id))
        self.assertTrue(worker.tick(run_id))  # deliberate silence node
        self.assertEqual(self.take.call_count, 3)
        asset = self.assets.get(self.store.artifact_for_run(run_id, "voice"))
        metadata = asset.metadata
        plan = speech_node(revision).request["speech"]
        speech = metadata["speech"]
        self.assertEqual(asset.provenance, "synthetic_offline")
        self.assertEqual(speech["content_sha256"], asset.sha256)
        self.assertEqual(speech["request_sha256"], plan["request_sha256"])
        self.assertEqual(speech["artifact_role"], "raw_native_joined")
        self.assertTrue(metadata["raw_pcm"])
        self.assertFalse(metadata["normalization_applied"])
        self.assertNotIn("alignment", metadata)
        self.assertEqual(speech["transcript_completeness"], "not_assessed")
        expected_count = 3 * SAMPLE_COUNT + 2 * JOIN_PAUSE_SAMPLES
        self.assertEqual((metadata["sample_rate"], metadata["sample_count"], metadata["channels"],
                          speech["duration_num"], speech["duration_den"]),
                         (NATIVE_RATE, expected_count, 1, expected_count, NATIVE_RATE))
        cursor, expected_pcm = 0, b""
        for produced, requested in zip(speech["utterances"], plan["utterances"], strict=True):
            self.assertEqual(produced["utterance_id"], requested["utterance_id"])
            pause = requested["pause_before_samples"]
            cursor += pause
            self.assertEqual(produced["start_sample"], cursor)
            cursor += SAMPLE_COUNT
            self.assertEqual(produced["end_sample"], cursor)
            expected_pcm += b"\x00\x00" * pause
            expected_pcm += native_pcm(requested["start_char"]) * (SAMPLE_COUNT // 2)
        with wave.open(str(self.assets.path(asset, verify=True)), "rb") as raw:
            self.assertEqual(raw.readframes(expected_count), expected_pcm)
        self.assert_no_exposure()

    def test_restart_after_raw_save_reuses_original_attempt_after_settings_change(self):
        initial = self.workspace.workspace()
        self.workspace.save_workspace({**initial, "voice": "Kore"})
        self.assertEqual(self.workspace.workspace()["voice"], "Kore")
        revision = self.compile(manifest())
        node = speech_node(revision)
        pinned = node.request["speech"]
        run_id, worker = self.ready_to_speak(revision)

        def journal():
            with self.store.tx(False) as cx:
                claims = [dict(row) for row in cx.execute(
                    "SELECT id,revision_id,state,asset_revision_id,receipt,transport,claim_token,"
                    "request_json,request_digest FROM v3_attempts WHERE run_id=? AND node_id=? ORDER BY rowid",
                    (run_id, node.node_id))]
                artifacts = [dict(row) for row in cx.execute(
                    "SELECT a.revision_id,a.sha256,a.producer_attempt_id FROM v3_assets a "
                    "JOIN v3_attempts t ON t.id=a.producer_attempt_id WHERE t.run_id=? AND t.node_id=?",
                    (run_id, node.node_id))]
                nonlocal_claims = cx.execute("SELECT count(*) FROM v3_attempts "
                    "WHERE run_id=? AND (transport != 'local' OR receipt IS NOT NULL)", (run_id,)).fetchone()[0]
            return claims, artifacts, nonlocal_claims

        with patch("cutline.v3.render.synthesize_pinned_fixture", wraps=synthesize_pinned_fixture) as produce, \
                patch.object(self.store, "complete", side_effect=InterruptedAfterPersistence()):
            with self.assertRaises(InterruptedAfterPersistence):
                worker.tick(run_id)
        produce.assert_called_once()
        first_claims, first_artifacts, nonlocal_claims = journal()
        self.assertEqual(len(first_claims), 1)
        self.assertEqual(len(first_artifacts), 1)
        self.assertEqual(nonlocal_claims, 0)
        producer = first_claims[0]
        raw = first_artifacts[0]
        self.assertEqual(producer["state"], "running")
        self.assertIsNone(producer["asset_revision_id"])
        self.assertEqual(producer["revision_id"], revision.revision_id)
        self.assertEqual(raw["producer_attempt_id"], producer["id"])
        materialized = {"schema_version": "cutline.node-request.v1", "execution_revision_id": revision.revision_id,
                        "node_digest": digest_json(node.to_dict()), "input_assets": [],
                        "provider_dispatch_authorized": False}
        self.assertEqual(producer["request_json"], canonical(materialized))
        self.assertEqual(producer["request_digest"], digest_json(materialized))
        saved = raw["revision_id"]
        original = self.assets.get(saved)
        self.assertEqual(raw["sha256"], original.sha256)
        original_bytes = self.assets.path(original, verify=True).read_bytes()

        self.workspace.save_workspace({**initial, "voice": "Aoede"})
        with patch.dict(os.environ, {}, clear=True), \
                patch("cutline.v3.render.synthesize_pinned_fixture",
                      side_effect=AssertionError("Must reuse original raw take")) as replay:
            self.workspace = Store(self.workspace.root, require_existing=True)
            self.assertEqual(self.workspace.workspace()["voice"], "Aoede")
            self.store = V3Store(self.workspace, self.scope, initialize=False)
            self.assets = AssetStore(self.store)
            self.assertTrue(self.worker().tick(run_id))
        replay.assert_not_called()

        self.assertEqual(self.store.artifact_for_run(run_id, node.asset_id), saved)
        recovered = self.assets.get(saved)
        self.assertEqual(recovered, original)
        self.assertEqual(self.assets.path(recovered, verify=True).read_bytes(), original_bytes)
        self.assertEqual(recovered.metadata["voice"], pinned["voice"])
        self.assertEqual(recovered.metadata["speech"]["request_sha256"], pinned["request_sha256"])

        # A local worker claim changes the queue state, not the request or
        # original producer/asset. Neither claim crosses the transport boundary.
        final_claims, final_artifacts, nonlocal_claims = journal()
        self.assertEqual(final_artifacts, first_artifacts)
        self.assertEqual(nonlocal_claims, 0)
        self.assertEqual(len(final_claims), 2)
        interrupted, completion = final_claims
        self.assertEqual(interrupted, {**producer, "state": "interrupted"})
        self.assertNotEqual(completion["id"], producer["id"])
        self.assertNotEqual(completion["claim_token"], producer["claim_token"])
        self.assertEqual(completion, {**producer, "id": completion["id"], "claim_token": completion["claim_token"],
                                      "state": "completed", "asset_revision_id": saved})
        result = self.store.get_run(run_id)
        self.assertFalse(result["provider_dispatch_authorized"])
        self.assertEqual([e["kind"] for e in reversed(result["events"]) if e["node_id"] == node.node_id],
                         ["local_claim", "local_recovery", "local_claim", "completed"])
        restored = self.store.load_revision(run_id)
        self.assertEqual(restored, revision)
        self.assertEqual(speech_node(restored).request["speech"], pinned)
        self.assertEqual([call.args[0]["utterance_id"] for call in self.take.call_args_list],
                         [utterance["utterance_id"] for utterance in pinned["utterances"]])
        self.network.assert_not_called()
        self.assert_no_exposure()

    def test_tool_finishes_at_eof_and_uses_the_configured_duration_guard(self):
        requested = speech_node(self.compile(manifest("cross-cuts"))).request["speech"]

        class SyntheticFliteRunner:
            def __init__(self, samples, *, fail=False):
                self.samples = samples
                self.fail = fail
                self.calls = []

            def cancelled(self):
                return False

            def run(self, tool, args, *, cwd, timeout, file_limit):
                if tool != "ffmpeg" or "-t" in args or "-to" in args or "-fs" in args:
                    raise AssertionError("The take tool must not silently truncate duration or bytes.")
                self.calls.append(file_limit)
                with wave.open(args[-1], "wb") as output:
                    output.setparams((1, 2, NATIVE_RATE, 0, "NONE", "not compressed"))
                    output.writeframes(b"\x00\x10" * self.samples)
                if self.fail:
                    raise MediaError("MEDIA_TOOL_FAILED", "The simulated limiter stopped the local tool.")

        target = Path(self.temp.name) / "duration.wav"
        over_the_old_ceiling = 61 * NATIVE_RATE + 1
        with patch("cutline.v3.speech_media._fixture_take", run_local_take):
            complete_long = SyntheticFliteRunner(over_the_old_ceiling)
            metadata = synthesize_pinned_fixture(requested, target, audio_id="voice",
                text=requested["text"], runner=complete_long, limits=replace(DEFAULT_LIMITS, max_duration_seconds=75))
            self.assertEqual(metadata["sample_count"], over_the_old_ceiling)
            target.unlink()
            exact_short = SyntheticFliteRunner(NATIVE_RATE)
            metadata = synthesize_pinned_fixture(requested, target, audio_id="voice",
                text=requested["text"], runner=exact_short, limits=replace(DEFAULT_LIMITS, max_duration_seconds=1))
            self.assertEqual(metadata["sample_count"], NATIVE_RATE)
            target.unlink()
            beyond_short = SyntheticFliteRunner(NATIVE_RATE + 1)
            with self.assertRaisesRegex(MediaError, "complete decoded length") as error:
                synthesize_pinned_fixture(requested, target, audio_id="voice",
                    text=requested["text"], runner=beyond_short, limits=replace(DEFAULT_LIMITS, max_duration_seconds=1))
            self.assertEqual(error.exception.code, "SPEECH_INCOMPLETE")
            self.assertFalse(target.exists())
            cap = 44 + NATIVE_RATE * 2
            for failure_exit in (False, True):
                with self.subTest(failure_exit=failure_exit):
                    at_file_limit = SyntheticFliteRunner(NATIVE_RATE, fail=failure_exit)
                    with self.assertRaises(MediaError) as error:
                        synthesize_pinned_fixture(requested, target, audio_id="voice",
                            text=requested["text"], runner=at_file_limit,
                            limits=replace(DEFAULT_LIMITS, max_output_bytes=cap))
                    self.assertEqual(error.exception.code, "SPEECH_INCOMPLETE")
                    self.assertEqual(at_file_limit.calls, [cap])
                    self.assertFalse(target.exists())
        self.assertEqual(len(complete_long.calls), 1)
        self.assertGreater(complete_long.calls[0], exact_short.calls[0])
        self.assertEqual(beyond_short.calls, exact_short.calls)

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                         "Actual local media tools required")
    def test_local_flite_writes_raw_native_asset_via_worker(self):
        revision = self.compile(manifest("cross-cuts", shots=1))
        run_id, worker = self.ready_to_speak(revision)
        with patch("cutline.v3.speech_media._fixture_take", run_local_take), \
                patch("cutline.v3.speech_media.preflight_tools", preflight_tools), \
                patch("cutline.v3.speech_media.disk_preflight", disk_preflight):
            self.assertTrue(worker.tick(run_id))
        saved = self.store.artifact_for_run(run_id, "voice")
        self.assertIsNotNone(saved, self.store.get_run(run_id)["public_error"])
        asset = self.assets.get(saved)
        pcm = int(asset.metadata["sample_count"])
        self.assertGreater(pcm, 0)
        self.assertGreater(asset.metadata["nonzero_samples"], 0)
        self.assertEqual(asset.metadata["sample_rate"], NATIVE_RATE)
        self.assertEqual(asset.metadata["speech"]["content_sha256"], asset.sha256)
        self.assertEqual(asset.metadata["speech"]["duration_num"], pcm)
        self.assertEqual(asset.metadata["speech"]["transcript_completeness"], "not_assessed")
        self.take.assert_not_called()
        self.assert_no_exposure()

    def test_later_stage_failure_resume_and_same_speech_on_recut(self):
        revision = self.compile(manifest())
        run_id, worker = self.ready_to_speak(revision)
        self.assertTrue(worker.tick(run_id))
        raw_id = self.store.artifact_for_run(run_id, "voice")
        def fail(*_):
            raise MediaError("TEST_EDIT", "A synthetic downstream stage stopped.")

        failed = self.worker(timeline=fail)
        failed.run_until_idle(run_id)
        self.assertEqual(self.store.get_run(run_id)["state"], "hold")
        self.store.resume(run_id)
        failed.run_until_idle(run_id)
        self.assertEqual(self.store.artifact_for_run(run_id, "voice"), raw_id)
        recut = self.compile(manifest(shots=4, voice_frames=360), asset_bindings={"voice": raw_id})
        recut_id, recut_worker = self.ready_to_speak(recut, "recut")
        self.assertTrue(recut_worker.tick(recut_id))
        self.assertEqual(self.store.artifact_for_run(recut_id, "voice"), raw_id)
        self.assertEqual(self.take.call_count, 3)
        changed = self.compile(manifest("dialogue"), asset_bindings={"voice": raw_id})
        with self.assertRaisesRegex(Conflict, "pinned speech request"):
            self.store.create(changed, request_id="changed-dialogue")
        self.assert_no_exposure()

    def test_a_derived_or_unproven_asset_cannot_replace_pinned_raw(self):
        raw = self.compile(manifest())
        run_id, worker = self.ready_to_speak(raw)
        self.assertTrue(worker.tick(run_id))
        original = self.assets.get(self.store.artifact_for_run(run_id, "voice"))
        class LocalResampleFixture:
            def cancelled(self):
                return False

            def run(self, _tool, args, **_options):
                filters = args[args.index("-af") + 1]
                if "atempo" in filters or "aresample=48000:async=0" not in filters:
                    raise AssertionError("Fixture mix changed speech tempo.")
                with wave.open(args[-1], "wb") as output:
                    output.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
                    output.writeframes(b"\x00\x10\x00\x10" * 62400)

        raw_path = self.assets.path(original, verify=True)
        before = raw_path.read_bytes()
        target = Path(self.temp.name) / "fixture-mix.wav"
        timeline = {"duration_frames": 450, "audio": [
            {"kind": "narration", "asset_id": "voice", "source_in_sample": 0, "start_frame": 0,
             "duration_frames": 39, "sample_count": original.metadata["sample_count"]},
            {"kind": "silence", "start_frame": 39, "duration_frames": 411},
        ]}
        measured = mix_audio(timeline, {"voice": original}, self.assets, target, runner=LocalResampleFixture())
        derived = self.assets.ingest(target, asset_id="voice", kind="audio",
                                     provenance="derived_offline", metadata=measured)
        self.assertNotEqual(original.revision_id, derived.revision_id)
        self.assertNotEqual(original.sha256, derived.sha256)
        self.assertEqual((derived.metadata["sample_rate"], derived.metadata["channels"]), (48000, 2))
        self.assertEqual(raw_path.read_bytes(), before)
        self.assertFalse(original.metadata["normalization_applied"])
        selected = self.compile(manifest(), asset_bindings={"voice": derived.revision_id})
        with self.assertRaisesRegex(Conflict, "pinned speech request"):
            self.store.create(selected, request_id="unproven-derivative")

    def test_unsupported_controls_even_with_rehashed_record_and_legacy_upgrade_hold(self):
        revision = self.compile(manifest())
        for key, value in (("voice", "custom"), ("pronunciation_notes", ["say each word twice"]),
                           ("language", "fr-FR"), ("credential_version", "other-pin")):
            with self.subTest(key=key):
                document = revision.to_dict()
                request = next(n["request"] for n in document["nodes"] if n["kind"] == "audio")
                request["speech"][key] = value
                request["speech"]["request_sha256"] = digest_json(
                    {k: v for k, v in request["speech"].items() if k != "request_sha256"})
                document["digest"] = digest_json({k: v for k, v in document.items() if k not in
                    ("digest", "revision_id", "provider_dispatch_authorized", "production_qualified")})
                document["revision_id"] = "execution_" + document["digest"]
                with self.assertRaisesRegex(ValueError, "cannot honor"):
                    read_supported_revision(document)
        with self.assertRaisesRegex(ValueError, "Unsupported or modified"):
            ExecutionRevision.from_dict(revision.to_dict())
        prior = compile_execution(canonical(manifest()), capabilities=offline_profiles(), scope=self.scope).revision
        self.assertNotIn("speech", speech_node(prior).request)
        self.assertEqual(read_supported_revision(prior.to_dict()), prior)
        self.take.assert_not_called()
        self.assert_no_exposure()

    def test_missing_media_refusal_and_incompleteness_stop_without_automatic_retry(self):
        def anomalous(code, utterance, directory, runner, *, file_limit):
            take = directory / (utterance["utterance_id"] + ".wav")
            if code == "SPEECH_REFUSED":
                return take, "refused"
            if code == "SPEECH_INCOMPLETE":
                take, _ = fake_take(utterance, directory, runner, file_limit=file_limit)
                take.write_bytes(take.read_bytes()[:-2])
            elif code == "SPEECH_MALFORMED":
                take.write_bytes(b"not a WAV")
            else:
                with wave.open(str(take), "wb") as output:
                    output.setparams((1, 2, NATIVE_RATE, 0, "NONE", "not compressed"))
                    output.writeframes(b"\0\0" * SAMPLE_COUNT)
            return take, "complete"

        for code in ("SPEECH_REFUSED", "SPEECH_INCOMPLETE", "SPEECH_MALFORMED", "SPEECH_EMPTY"):
            with self.subTest(code=code):
                self.take.reset_mock()
                self.take.side_effect = lambda *args, **kwargs: anomalous(code, *args, **kwargs)
                run_id, worker = self.ready_to_speak(self.compile(manifest()), code)
                worker.run_until_idle(run_id)
                run = self.store.get_run(run_id)
                self.assertEqual(run["state"], "hold")
                self.assertIn(code, run["public_error"])
                self.assertIsNone(self.store.artifact_for_run(run_id, "voice"))
                self.assertEqual(len(self.attempts(run_id)), 1)
                self.assertEqual(self.attempts(run_id)[0][1], "failed")
                self.take.assert_called_once()
        self.assert_no_exposure()

    def test_uncertain_synthetic_dispatch_cannot_be_replayed(self):
        revision = self.compile(manifest())
        run_id, worker = self.ready_to_speak(revision)
        original_handler = worker.handlers["audio"]

        def refusing(context, destination):
            context.fixture_dispatch()
            return original_handler(context, destination)

        self.take.side_effect = lambda utterance, directory, *_args, **_kwargs: (directory / "none.wav", "refused")
        interrupted = self.worker(audio=refusing)
        interrupted.run_until_idle(run_id)
        original = self.attempts(run_id)
        self.assertEqual((len(original), original[0][1], original[0][-2]), (1, "uncertain", "synthetic_offline"))
        with self.assertRaisesRegex(Conflict, "cannot be resubmitted"):
            self.store.resume(run_id)
        self.assertFalse(interrupted.tick(run_id))
        self.assertEqual(self.attempts(run_id), original)
        self.take.assert_called_once()
        self.assert_no_exposure()

    def test_no_implicit_trim_gap_or_payload_truncation(self):
        trimmed = manifest()
        trimmed["audio"][0]["planned_duration_frames"] += 1
        trimmed["timeline"]["audio"][0]["source_in_frame"] = 1
        result = self.compilation(trimmed)
        self.assertIn("SPEECH_TRIM_UNVERIFIED", [issue.code for issue in result.issues])
        gapped = manifest()
        gapped["timeline"]["audio"][1]["start_frame"] += 1
        result = self.compilation(gapped)
        self.assertIn("TIMELINE_GAP", [issue.code for issue in result.issues])
        oversized = manifest()
        oversized["audio"][0]["text"] = "word " * 900
        result = self.compilation(oversized)
        self.assertIn("SPEECH_TEXT", [issue.code for issue in result.issues])
        self.take.assert_not_called()
        self.assert_no_exposure()
