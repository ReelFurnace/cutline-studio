"""Hosted exact active Render handoff with real Flite and Captions producers."""
from fractions import Fraction
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from cutline.db import Conflict, Store
from cutline.v3.api import APIError, V3API
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical, digest_json
from cutline.v3.media_probe import MediaError, ToolRunner, probe_video
from cutline.v3.private_claimed_export import (_load, _read_verified, _require_narrated_render_output,
                                                 private_narrated_native_handlers,
                                                 reopen_private_claimed_export)
from cutline.v3.private_narrated_handoff import (observe_current_narrated_handoff,
                                                  private_narrated_handoff_handlers)
from cutline.v3.private_narrated_revision import compile_private_narrated_export
from cutline.v3.registry import offline_profiles
from cutline.v3.render import offline_handlers
from cutline.v3.speech import compile_speech
from cutline.v3.speech_execution import compile_pinned_speech
from cutline.v3.speech_media import synthesize_pinned_fixture
from cutline.v3.store import UnsupportedSavedRevision, V3Store
from cutline.v3.worker import Worker
from tools.v3_caption_phrase_packet import PHRASES
from tools.v3_render_fixture import fixture_manifest


class NarratedRenderCommitFenceTest(unittest.TestCase):
    def test_completion_requires_exact_current_local_attempt_and_unset_cancel_flag(self):
        claim = SimpleNamespace(run_id="run", node_id="render:video", attempt_id="current",
            revision_id="execution", request_digest="request", state="running", token="current-token")
        stage = {"stage": "render_pair", "run_id": claim.run_id, "node_id": claim.node_id,
                 "attempt_id": claim.attempt_id, "request_sha256": claim.request_digest,
                 "execution_revision_id": claim.revision_id, "waveform": "pinned_waveform_verified",
                 "candidate_sha256": "a" * 64, "candidate_bytes": 130,
                 "narration_handoff": {"render_attempt_id": claim.attempt_id}}
        asset = SimpleNamespace(revision_id="asset", asset_id="_render", sha256="a" * 64, size_bytes=130,
                                metadata={"native_pair_receipt_sha256": digest_json(stage)})
        cx = Mock()
        actual = ("current", "running", "local", "current-token", 0)
        with patch("cutline.v3.private_claimed_export._load", return_value=stage):
            cx.execute.return_value.fetchone.return_value = actual
            _require_narrated_render_output(cx, claim, asset)
            self.assertEqual(cx.execute.call_args.args[1], ("asset", "run", "render:video", "execution", "request"))
            for column, value in ((0, "earlier-identical"), (1, "completed"), (2, "synthetic_offline"),
                                  (3, "retired-token"), (4, 1)):
                with self.subTest(column=column):
                    observed = list(actual)
                    observed[column] = value
                    cx.execute.return_value.fetchone.return_value = tuple(observed)
                    with self.assertRaises(Conflict):
                        _require_narrated_render_output(cx, claim, asset)


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires native media tools in hosted CI")
class PrivateNarratedActiveHandoffTest(unittest.TestCase):
    def test_active_render_authenticates_completed_captions_and_original_raw_take_without_rendering(self):
        self._exercise(native=False)

    def test_actual_narrated_mux_and_verify_reopen_exact_native_media(self):
        self._exercise(native=True)

    def test_actual_verify_interrupted_during_edit_validation_never_releases_a_receipt(self):
        self._exercise(native=True, interrupt_verify=True)

    def _check_interrupted_verify(self, store, run, worker):
        # Drive the real native worker only through Render. Unlike the
        # completed Verify and cancellation controls, the next tick will
        # already hold a live Verify claim when validation is interrupted.
        for _ in range(32):
            if store.artifact_for_run(run, "_render") is not None:
                break
            self.assertTrue(worker.tick(run))
        self.assertIsNotNone(store.artifact_for_run(run, "_render"))
        self.assertIsNone(store.artifact_for_run(run, "_verification"))
        revision = store.load_revision(run)
        verify_node, = (node for node in revision.nodes if node.kind == "verify")
        required = {"_timeline", "voice", "_captions", "_render"}

        def retained_pins(current):
            self.assertEqual(current.load_revision(run), revision)
            completed = current.completed_assets(run)
            self.assertTrue(required <= completed.keys())
            assets = AssetStore(current)
            result = {}
            with current.tx(False, share_reads=True) as cx:
                for name, revision_id in completed.items():
                    asset = assets.get(revision_id)
                    assets.path(asset, verify=True)
                    producer, = cx.execute("SELECT producer_attempt_id FROM v3_assets WHERE revision_id=?",
                                           (revision_id,)).fetchone()
                    producer_digest = None
                    if name in required:
                        row = cx.execute("SELECT state,transport,request_digest,asset_revision_id FROM v3_attempts "
                                         "WHERE id=? AND run_id=?", (producer, run)).fetchone()
                        self.assertIsNotNone(row)
                        self.assertEqual((row[0], row[1], row[3]), ("completed", "local", revision_id))
                        producer_digest = row[2]
                    result[name] = (revision_id, asset.sha256, asset.size_bytes, producer, producer_digest)
                render_pair = _load(cx, result["_render"][3])
            self.assertIsNotNone(render_pair)
            self.assertEqual(render_pair["waveform"], "pinned_waveform_verified")
            edit = assets.get(render_pair["edit_revision_id"])
            assets.path(edit, verify=True)
            self.assertEqual(edit.sha256, render_pair["edit_sha256"])
            return result, render_pair

        def verify_rows(current):
            with current.tx(False) as cx:
                return [tuple(row) for row in cx.execute("SELECT id,state,transport,revision_id,request_digest,"
                    "asset_revision_id FROM v3_attempts WHERE run_id=? AND node_id=? ORDER BY rowid",
                    (run, verify_node.node_id))]

        before = retained_pins(store)
        self.assertEqual(verify_rows(store), [])
        old_attempts = []

        class VerifyInterrupted(BaseException):
            """Unwind locks like a lost worker rather than a handled media error."""

        actual_verify = worker.handlers["verify"]

        def interrupt_during_read(assets, asset, *, limit):
            data = _read_verified(assets, asset, limit=limit)
            if asset.asset_id != "_measured_edit":
                return data
            # Leave the real transaction *during* Verify revalidation,
            # after an exact measured-edit read but before evidence staging.
            self.assertEqual(asset.revision_id, before[1]["edit_revision_id"])
            self.assertEqual(asset.sha256, before[1]["edit_sha256"])
            raise VerifyInterrupted

        def interrupted_handler(context, destination):
            old_attempts.append(context.claim)
            self.assertEqual(context.node, verify_node)
            for name in ("_timeline", "_captions", "_render"):
                self.assertEqual(context.inputs[name].revision_id, before[0][name][0])
            with patch("cutline.v3.private_claimed_export._read_verified", side_effect=interrupt_during_read):
                return actual_verify(context, destination)

        worker.handlers["verify"] = interrupted_handler
        with self.assertRaises(VerifyInterrupted):
            worker.tick(run)
        old, = old_attempts
        active_row = (old.attempt_id, "running", "local", revision.revision_id, old.request_digest, None)
        self.assertEqual(verify_rows(store), [active_row])
        with store.tx(False) as cx:
            self.assertIsNone(_load(cx, old.attempt_id))
        self.assertIsNone(reopen_private_claimed_export(store, run, old.attempt_id))
        self.assertEqual(retained_pins(store), before)

        legacy = Store(store.root, allow_legacy_key=False, require_existing=True)
        default = V3Store(legacy, store.scope, initialize=False)
        self.assertFalse(Worker(default, handlers=offline_handlers()).tick(run))
        self.assertEqual(verify_rows(store), [active_row])
        self.assertIsNone(default.get_run(run))

        restarted = V3Store(legacy, store.scope, initialize=False, private_narrated_worker=True)
        recovery_worker = Worker(restarted, handlers=private_narrated_native_handlers())
        self.assertFalse(recovery_worker.tick(run))
        held = restarted.get_run(run)
        self.assertEqual(held["state"], "hold")
        self.assertIn("PRIVATE_NATIVE_INTERRUPTED", held["public_error"])
        self.assertEqual(next(row["state"] for row in held["nodes"] if row["node_id"] == verify_node.node_id),
                         "failed")
        interrupted_row = (old.attempt_id, "interrupted", *active_row[2:])
        self.assertEqual(verify_rows(restarted), [interrupted_row])
        for current in (default, restarted):
            with self.assertRaises(Conflict):
                current.resume(run)
        with self.assertRaises(Conflict):
            restarted.fail(old)
        self.assertFalse(recovery_worker.tick(run))
        self.assertEqual(verify_rows(restarted), [interrupted_row])
        self.assertEqual(retained_pins(restarted), before)
        self.assertIsNone(restarted.artifact_for_run(run, "_verification"))
        self.assertIsNone(reopen_private_claimed_export(restarted, run, old.attempt_id))
        with restarted.tx(False) as cx:
            self.assertIsNone(_load(cx, old.attempt_id))
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        with self.assertRaises(APIError) as not_public:
            V3API(legacy, store.scope, enabled=True).artifact(run, before[0]["_render"][0])
        self.assertEqual(not_public.exception.code, "RUN_UNAVAILABLE")

    def _exercise(self, *, native, interrupt_verify=False):
        network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        root = Path(self.enterContext(TemporaryDirectory()))
        legacy = Store(root / "workspace", allow_legacy_key=False)
        scope = TrustedScope("owner", "default")
        store = V3Store(legacy, scope, private_narrated_worker=True)
        assets = AssetStore(store)

        _, phrase = PHRASES[0]
        metadata = synthesize_pinned_fixture(compile_speech("voice", phrase), root / "window-probe.wav",
                                            audio_id="voice", text=phrase)
        speech_frames = -(-metadata["sample_count"] * 30 // metadata["sample_rate"])
        self.assertTrue(24 < speech_frames < 250)
        fractional_tail = Fraction(speech_frames, 30) - Fraction(metadata["sample_count"], metadata["sample_rate"])
        self.assertTrue(0 < fractional_tail < Fraction(1, 30), "Fixture must exercise real fractional rounding.")
        # Only length from the seed probe is used. The real Worker must
        # generate its own raw asset under this revision's audio claim.
        (root / "window-probe.wav").unlink()
        request = fixture_manifest(2)
        request["duration_policy"].update(target_frames=450, minimum_frames=450)
        request["timeline"].update(duration_frames=450)
        request["timeline"]["video"][0].update(start_frame=0, duration_frames=224)
        request["timeline"]["video"][1].update(start_frame=224, duration_frames=226)
        request["audio"] = []
        request["timeline"]["audio"] = []
        cursor = 0
        for name, kind, text, frames in (("before", "silence", "", 200),
                                          ("voice", "narration", phrase, speech_frames),
                                          ("after", "silence", "", 250 - speech_frames)):
            request["audio"].append({"id": name, "kind": kind, "text": text,
                "planned_duration_frames": frames, "measured_duration_frames": None, "depends_on": []})
            request["timeline"]["audio"].append({"id": name + "_placement", "audio_id": name,
                "start_frame": cursor, "duration_frames": frames, "source_in_frame": 0})
            cursor += frames
        bindings = {}
        runner = ToolRunner()
        for logical, code in (("shot_0", 4), ("shot_1", 1)):
            path = root / (logical + ".mp4")
            bright = {0, 2, 3, 6 + code, *(11 + n for n in range(5) if n != code)}
            boxes = [f"drawbox=x={352 + (i % 4) * 4}:y={632 + (i // 4) * 4}:"
                     f"w=4:h=4:color={'white' if i in bright else 'black'}:t=fill" for i in range(16)]
            boxes.append("drawbox=x=80:y=360:w=110:h=110:color=white:t=fill:enable='lt(mod(t,1),0.5)'")
            runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
                "color=c=gray:size=720x1280:rate=30:duration=8", "-an", "-vf", ",".join(boxes),
                "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-crf", "18", "-bf", "0",
                "-pix_fmt", "yuv420p", "-video_track_timescale", "15360", path.name], cwd=root)
            bindings[logical] = assets.ingest(path, asset_id=logical, kind="video", metadata=probe_video(path),
                                               provenance="synthetic_offline").revision_id
        inputs = {"capabilities": offline_profiles(), "scope": scope, "asset_bindings": bindings}
        ordinary_plan = compile_pinned_speech(canonical(request), caption_evidence=True, **inputs)
        self.assertTrue(ordinary_plan.valid, ordinary_plan.issues)
        private_plan = compile_private_narrated_export(canonical(request), **inputs)
        self.assertTrue(private_plan.valid, private_plan.issues)
        normal_graph, private_graph = ({n.asset_id: n for n in compilation.revision.nodes}
                                       for compilation in (ordinary_plan, private_plan))
        self.assertNotIn(normal_graph["_captions"].node_id, normal_graph["_render"].dependencies)
        self.assertIn(private_graph["_captions"].node_id, private_graph["_render"].dependencies)
        self.assertNotIn("source_revision_id", private_graph["voice"].request)
        run = store.create(private_plan.revision, request_id="actual-private-narrated-handoff")
        default = V3Store(legacy, scope)
        silent = V3Store(legacy, scope, private_claimed_worker=True)
        for ordinary in (default, silent):
            self.assertFalse(Worker(ordinary, handlers=offline_handlers()).tick(run))
            self.assertEqual(ordinary.list_runs(), [])
            with self.assertRaises(UnsupportedSavedRevision):
                ordinary.load_revision(run)

        observed, current_claims = [], []
        handlers = private_narrated_native_handlers() if native else private_narrated_handoff_handlers()
        gate = handlers["render"]
        verify_attempts = []
        if native:
            verify = handlers["verify"]

            def record_verify(context, destination):
                result = verify(context, destination)
                verify_attempts.append(context.claim.attempt_id)
                self.assertIsNone(reopen_private_claimed_export(store, run, context.claim.attempt_id))
                return result

            handlers["verify"] = record_verify

        def capture(context, destination):
            current_claims.append(context)
            proof = observe_current_narrated_handoff(context)
            observed.append(proof)
            self.assertEqual(context.claim.attempt_id, proof.pin.render_attempt_id)
            self.assertEqual(len({proof.pin.timeline.producer_attempt_id, proof.pin.narration.producer_attempt_id,
                                  proof.pin.captions.producer_attempt_id, proof.pin.render_attempt_id}), 4)
            self.assertEqual(proof.speech_placement_id, "voice_placement")
            timeline = json.loads(assets.path(proof.pin.timeline.asset, verify=True).read_bytes())
            cue, = timeline["captions"]
            self.assertEqual(timeline["diagnostics"], [{"code": "AUDIO_FRAME_ROUNDING", "asset_id": "voice",
                          "silence_num": fractional_tail.numerator, "silence_den": fractional_tail.denominator}])
            cut = Fraction(224_000, 30)
            self.assertLess(cue["start_ms"], cut)
            self.assertLess(cut, cue["end_ms"])
            self.assertEqual((proof.cue_count, proof.last_cue_end_ms), (1, cue["end_ms"]))
            for pin in (proof.pin.narration, proof.pin.captions):
                file = assets.path(pin.asset, verify=True)
                original = file.read_bytes()
                try:
                    file.write_bytes(bytes([original[0] ^ 1]) + original[1:])
                    with self.assertRaises(MediaError) as changed:
                        observe_current_narrated_handoff(context)
                    self.assertEqual(changed.exception.code, "PRIVATE_NARRATION_CUSTODY")
                finally:
                    file.write_bytes(original)
            self.assertEqual(observe_current_narrated_handoff(context), proof)
            return gate(context, destination)

        handlers["render"] = capture
        if interrupt_verify:
            # This case captures the genuine interruption before Verify's
            # normal postvalidation marker, without duplicating fixtures.
            with patch("cutline.v3.hard_cut_native_mux._origin",
                       side_effect=AssertionError("The current claim cannot use historical origin")):
                self._check_interrupted_verify(store, run, Worker(store, handlers=handlers))
            self.assertEqual(len(observed), 1)
            self.assertEqual(verify_attempts, [])
            network.assert_not_called()
            return
        with patch("cutline.v3.hard_cut_native_mux._origin",
                   side_effect=AssertionError("The current claim cannot use historical origin")):
            Worker(store, handlers=handlers).run_until_idle(run)
        state = store.get_run(run)
        self.assertEqual(len(observed), 1, state["public_error"])
        with self.assertRaises(MediaError):
            observe_current_narrated_handoff(current_claims[0])
        if not native:
            self.assertEqual(state["state"], "hold", state["public_error"])
            self.assertIn("PRIVATE_NARRATION_HANDOFF_ONLY", state["public_error"])
            self.assertIsNone(store.artifact_for_run(run, "_render"))
            self.assertIsNone(store.artifact_for_run(run, "_verification"))
        else:
            self.assertEqual(state["state"], "review", state["public_error"])
            self.assertEqual(len(verify_attempts), 1)
            exact_attempt = verify_attempts[0]
            restarted = V3Store(Store(legacy.root, allow_legacy_key=False, require_existing=True), scope,
                                initialize=False, private_narrated_worker=True)
            receipt = reopen_private_claimed_export(restarted, run, exact_attempt)
            self.assertEqual(receipt["technical_scope"], "fixed_synthetic_narrated_native_profile")
            self.assertEqual(receipt["technical_verdict"], "pass")
            self.assertFalse(receipt["publication_authorized"])
            self.assertEqual(receipt["narration_handoff"], observed[0].receipt_pins())
            self.assertEqual(receipt["assets"]["_timeline"]["sha256"], observed[0].pin.timeline.asset.sha256)
            self.assertEqual(receipt["assets"]["_captions"]["sha256"], observed[0].pin.captions.asset.sha256)
            self.assertNotEqual(receipt["assets"]["_render"]["producer_attempt_id"], exact_attempt)
            native_facts = receipt["measurements"]
            self.assertEqual((native_facts["video_frames"], native_facts["video_end_ticks"],
                              native_facts["waveform"]), (450, 230400, "pinned_waveform_verified"))
            self.assertEqual(native_facts["cut_markers"], [[0, 0], [114176, 0], [114688, 1], [229888, 1]])
            self.assertTrue(720000 <= native_facts["decoded_samples"] <= 721024)
            self.assertEqual(native_facts["caption_clock"]["cue_count"], 1)
            self.assertIsNotNone(restarted.artifact_for_run(run, "_verification"))
            # The replay cannot borrow from a different/tampered original raw
            # speech node after private Render and Verify both completed.
            raw_path = assets.path(observed[0].pin.narration.asset, verify=True)
            raw_bytes = raw_path.read_bytes()
            try:
                raw_path.write_bytes(raw_bytes[:-1])
                with self.assertRaises((Conflict, MediaError)):
                    reopen_private_claimed_export(restarted, run, exact_attempt)
            finally:
                raw_path.write_bytes(raw_bytes)
            self.assertEqual(reopen_private_claimed_export(restarted, run, exact_attempt), receipt)
            from private_native_readback_cases import exercise_private_readback
            exercise_private_readback(self, root / "readback-app", legacy, receipt,
                                      profile="narrated", probe_custody=False, original_narration=raw_path)
        api = V3API(legacy, scope, enabled=True)
        with self.assertRaises(APIError):
            api.run(run)
        if native:
            with self.assertRaises(APIError):
                api.artifact(run, receipt["assets"]["_render"]["asset_revision_id"])
        with self.assertRaises(Conflict):
            default.resume(run)
        with store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        network.assert_not_called()
