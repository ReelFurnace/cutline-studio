"""Hosted-only app admission and worker/Review evidence for the private 61s profile."""
from contextlib import ExitStack
import copy
import fcntl
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.execution import ExecutionRevision, TrustedScope, canonical, digest_json
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.long_silent_execution import LONG_SILENT_COMPILER
from cutline.v3.long_silent_review import LongSilentReviewContext, assess_long_silent
from cutline.v3.quality_report import DIMENSIONS, RUBRIC, SCHEMA, Evidence, ReviewContext, assess
from cutline.v3.review_service import PLAYBACK_ATTESTATION, RATING_ATTESTATION, ReviewError, ReviewService
from cutline.v3.store import V3Store
from historical_long_silent_b1373c3 import predecessor_long_silent
from tools.v3_render_fixture import fixture_manifest
import test_v3_routes as routes


def draft(lengths=(315, 390, 333, 372, 420), minimum=1801):
    doc = fixture_manifest(7)
    entries = doc["timeline"]["video"][:5]
    doc["shots"] = doc["shots"][:5]
    doc["events"] = doc["events"][:5]
    doc["scenes"][0]["event_ids"] = [e["id"] for e in doc["events"]]
    position = 0
    for frames, shot, entry in zip(lengths, doc["shots"], entries, strict=True):
        entry.update(start_frame=position, duration_frames=frames)
        shot["generation"]["duration_frames"] = ((frames + 29) // 30) * 30
        position += frames
    doc["duration_policy"] = {"minimum_frames": minimum, "target_frames": None, "maximum_frames": None}
    doc["timeline"].update(video=entries, duration_frames=position)
    doc["timeline"]["audio"][0]["duration_frames"] = position
    doc["audio"][0]["planned_duration_frames"] = position
    return doc


class LongSilentAppTests(unittest.TestCase):
    call = routes.V3Routes.call

    def setUp(self):
        stack = self.enterContext(ExitStack())
        root = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.dict("os.environ", {"CUTLINE_V3_OFFLINE": "1",
            "CUTLINE_V3_LONG_SILENT_RENDER": "1", "CUTLINE_V3_REVIEW_UI": "1"}, clear=True))
        self.no_socket = stack.enter_context(patch("socket.socket", side_effect=AssertionError("Offline only")))
        self.legacy = Store(root / "studio")
        self.studio = Studio(self.legacy, "offline-long-app-fixture")
        self.auth = self.studio.credential
        self.scope = TrustedScope("owner", "default")
        self.graph = V3Store(self.legacy, self.scope)
        self.assets = AssetStore(self.graph)

    def offer(self, manifest):
        return self.call("/api/v3/plans", data={"api_version": API_VERSION, "mode": "offline", "manifest": manifest})

    def admission(self, offered, *, confirmed=True, request="long-offline-hosted"):
        return self.call("/api/v3/runs", data={"api_version": API_VERSION, "plan_id": offered["plan_id"],
                         "request_id": request, "confirmed_offline": confirmed})

    def test_rejects_unsupported_programs_without_widening_legacy(self):
        nominal = draft()
        cases = [draft((315, 390, 333, 372, 421)), {**nominal, "duration_policy": {
            "minimum_frames": 1801, "target_frames": 1830, "maximum_frames": None}}]
        voice = copy.deepcopy(nominal)
        voice["audio"][0].update(kind="narration", text="Do not quietly turn off the author's recorded speech.")
        cases.append(voice)
        for invalid in cases:
            with self.subTest(policy=invalid["duration_policy"]):
                self.assertEqual(self.offer(invalid)[0], 422)
        old_plan = self.offer(fixture_manifest(2))
        self.assertEqual(old_plan[0], 200)
        self.assertNotIn("long_silent_render", old_plan[2])
        self.studio.v3_long_silent_enabled = False
        self.assertEqual(self.offer(nominal)[0], 409)
        self.assertNotIn("long_silent_render", self.call("/api/v3/capabilities")[2])
        self.assertEqual(self.graph.list_runs(), [])
        self.no_socket.assert_not_called()

    def test_active_long_claim_is_not_mutated_by_disabled_or_immediate_predecessor(self):
        offered = self.offer(draft())
        self.assertEqual(offered[0], 200, offered[2])
        admitted = self.admission(offered[2])
        self.assertEqual(admitted[0], 201, admitted[2])
        run = admitted[2]["id"]
        end = f"/api/v3/runs/{run}/resume"
        body = {"api_version": API_VERSION}
        enabled = WorkspaceWorker(self.studio, None, "default", self.legacy)
        # Stop the actual pinned worker after it gets its native claim but
        # before a media command. BaseException leaves its durable claim open
        # as a process exit would; the worker's finally releases its lock.
        def interrupt(*_):
            raise KeyboardInterrupt()

        with patch.dict(enabled.v3.handlers, {"video": interrupt}):
            with self.assertRaises(KeyboardInterrupt):
                enabled.v3.tick(run)
        tables = ("v3_runs", "v3_execution_revisions", "v3_nodes", "v3_attempts", "v3_events", "v3_assets",
                  "v3_spend_reservations", "budget_records")
        writer_authority = self.studio.tenants.admission.root

        def snapshot():
            with self.graph.tx(False) as cx:
                queue = {table: [tuple(row) for row in cx.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                         for table in tables}
            with writer_authority.tx(False) as cx:
                writer = {table: [tuple(row) for row in cx.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                          for table in ("admission_authority", "admission_slots", "admission_requests", "admission_events")}
            return queue, writer

        before = snapshot()
        with self.graph.tx(False) as cx:
            active = cx.execute("SELECT id,node_id,claim_token,state FROM v3_attempts WHERE run_id=?", (run,)).fetchall()
            self.assertEqual(len(active), 1)
            attempt, node, token, state = active[0]
            self.assertEqual((node, state), ("video:shot_0", "running"))
            self.assertTrue(token)
        self.assertEqual(self.graph.get_run(run)["state"], "running")
        self.assertTrue(before[1]["admission_slots"])

        self.studio.v3_long_silent_enabled = False
        disabled = WorkspaceWorker(self.studio, None, "default", self.legacy)
        self.assertFalse(disabled.v3.tick(run))  # Locked recovery and claim, not a mocked store.
        self.assertEqual(snapshot(), before)
        denied = self.call(end, data=body)
        self.assertEqual((denied[0], denied[2]["code"]), (409, "LONG_SILENT_WORKER_UNAVAILABLE"))
        self.assertEqual(snapshot(), before)

        with predecessor_long_silent(self) as previous:
            old = previous.WorkspaceWorker(self.studio, None, "default", self.legacy)
            self.assertFalse(old.v3.tick(run))  # Exact existing queue/worker with b1373c3 reader.
            self.assertEqual(snapshot(), before)
            denied = self.call(end, data=body)
            self.assertEqual((denied[0], denied[2]["code"]), (409, "SAVED_REVISION_UNSUPPORTED"))
            self.assertEqual(snapshot(), before)
        # Only the compatible worker can retire the interrupted claim.
        self.studio.v3_long_silent_enabled = True
        recovered = WorkspaceWorker(self.studio, None, "default", self.legacy)
        with (self.legacy.root / "v3-worker.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            recovered.v3.store.recover_interrupted()
        with self.graph.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT state FROM v3_attempts WHERE id=?", (attempt,)).fetchone()[0],
                             "interrupted")
            self.assertEqual(tuple(cx.execute("SELECT state,claim_token FROM v3_nodes WHERE run_id=? AND node_id=?",
                                             (run, node)).fetchone()), ("pending", None))
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_attempts WHERE run_id=?", (run,)).fetchone()[0], 1)
        self.assertEqual(self.graph.get_run(run)["state"], "queued")
        self.assertEqual(snapshot()[1], before[1])
        self.no_socket.assert_not_called()

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")), "hosted media tools")
    def test_normal_app_worker_restart_and_review_actual_long_silent_export(self):
        offered = self.offer(draft())
        self.assertEqual(offered[0], 200, offered[2])
        self.assertEqual(offered[2]["summary"]["duration_frames"], 1830)
        self.assertEqual(self.admission(offered[2], confirmed=False)[0], 409)
        admitted = self.admission(offered[2])
        self.assertEqual(admitted[0], 201, admitted[2])
        run = admitted[2]["id"]
        revision = self.graph.load_revision(run)
        self.assertEqual(revision.compiler_version, LONG_SILENT_COMPILER)
        self.assertEqual(revision.manifest["duration_policy"], {"minimum_frames": 1801,
                                                               "target_frames": None, "maximum_frames": None})
        with self.assertRaises(ValueError):
            ExecutionRevision.from_dict(revision.to_dict())  # Former compiler/reader does not accept the pin.
        self.assertIsNone(self.graph.claim_next(run))  # Latest but incompatible worker handles no node.
        self.assertEqual(self.graph.get_run(run)["attempt_count"], 0)
        self.assertEqual(self.call(f"/api/v3/runs/{run}")[2]["exports"], [])
        cancel = self.call(f"/api/v3/runs/{run}/cancel", data={"api_version": API_VERSION})
        self.assertEqual(cancel[0], 200, cancel[2])
        self.studio.v3_long_silent_enabled = False
        refused = self.call(f"/api/v3/runs/{run}/resume", data={"api_version": API_VERSION})
        self.assertEqual(refused[0], 409, refused[2])
        self.assertEqual(refused[2]["code"], "LONG_SILENT_WORKER_UNAVAILABLE")
        self.assertEqual(self.graph.get_run(run)["state"], "cancelled")
        self.studio.v3_long_silent_enabled = True
        resumed = self.call(f"/api/v3/runs/{run}/resume", data={"api_version": API_VERSION})
        self.assertEqual(resumed[0], 200, resumed[2])
        self.assertTrue(WorkspaceWorker(self.studio, None, "default", self.legacy).tick())
        first = self.graph.artifact_for_run(run, "shot_0")
        self.assertIsNotNone(first)
        first_asset = self.assets.get(first)
        first_bytes = self.assets.path(first_asset, verify=True).read_bytes()

        # Use the same saved run, with an actual completed source, for the
        # availability drift and no-mutation check. No second native render.
        endpoint = f"/api/v3/runs/{run}"
        self.assertEqual(self.call(endpoint + "/cancel", data={"api_version": API_VERSION})[2]["state"], "cancelled")
        tables = ("v3_runs", "v3_nodes", "v3_attempts", "v3_execution_revisions",
                  "v3_assets", "v3_events", "v3_spend_reservations", "budget_records")

        authority = self.studio.tenants.admission.root

        def durable():
            with self.graph.tx(False) as cx:
                graph = {table: cx.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in tables}
            with authority.tx(False) as cx:
                admission = {table: cx.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                             for table in ("admission_slots", "admission_requests", "admission_events")}
            return graph, admission

        before = durable()
        self.studio.v3_long_silent_enabled = False
        status, headers, held = self.call(endpoint)
        self.assertEqual(status, 200, held)
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        self.assertFalse(held["actions"]["resume"])
        self.assertNotIn("recovery", held)
        recovery_endpoint = endpoint + "/offline-recovery"
        status, headers, checked = self.call(recovery_endpoint)
        self.assertEqual(status, 200, checked)
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        self.assertEqual((checked["run_id"], checked["revision_id"], checked["execution_digest"], checked["state"]),
                         (run, revision.revision_id, revision.digest, held["state"]))
        self.assertEqual(checked["recovery"]["schema_version"], "cutline.offline-run-recovery.v1")
        action = checked["recovery"]["local_resume"]
        self.assertEqual((action["eligible"], action["reason_code"], action["may_start_paid_work"]),
                         (False, "LONG_SILENT_WORKER_UNAVAILABLE", False))
        rejected = self.call(endpoint + "/resume", data={"api_version": API_VERSION})
        self.assertEqual((rejected[0], rejected[2]["code"]), (409, action["reason_code"]))
        self.assertEqual(durable(), before)
        self.assertEqual(self.call(recovery_endpoint, headers={"HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/other"})[0], 409)

        self.studio.v3_long_silent_enabled = True
        valid = self.call(endpoint)[2]
        self.assertTrue(valid["actions"]["resume"])
        self.assertNotIn("recovery", valid)
        local = self.call(recovery_endpoint)[2]["recovery"]["local_resume"]
        self.assertEqual((local["eligible"], local["reason_code"], local["may_start_paid_work"]),
                         (True, "READY_LOCAL_RESUME", False))
        self.assertEqual(valid["execution_digest"], revision.digest)
        self.assertEqual(durable(), before)
        self.assertEqual(self.assets.path(first_asset, verify=True).read_bytes(), first_bytes)
        self.assertEqual(self.call(endpoint + "/resume", data={"api_version": API_VERSION})[0], 200)

        restarted = Store(self.legacy.root, require_existing=True)
        self.studio = Studio(restarted, "offline-long-app-fixture")
        worker = WorkspaceWorker(self.studio, None, "default", restarted)
        for _ in range(12):
            if not worker.tick():
                break
        status, _, result = self.call(f"/api/v3/runs/{run}")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["state"], "review", result)
        self.assertEqual(self.graph.artifact_for_run(run, "shot_0"), first)
        self.assertEqual(self.assets.path(first_asset, verify=True).read_bytes(), first_bytes)
        self.assertEqual(result["execution_digest"], revision.digest)
        self.assertNotIn("recovery", result)
        self.assertFalse(self.call(recovery_endpoint)[2]["recovery"]["local_resume"]["eligible"])
        outputs = {value["label"]: value for value in result["exports"]}
        assert "Clean video" in outputs
        report = self.assets.get(outputs["Technical evidence"]["revision_id"])
        evidence = json.loads(self.assets.path(report, verify=True).read_bytes())
        self.assertEqual(evidence["long_silent_native"]["video_frames"], 1830)
        self.assertEqual(evidence["long_silent_native"]["exclusive_video_end_ticks"], 936_960)
        self.assertEqual(evidence["long_silent_native"]["program_samples_per_channel"], 2_928_000)
        self.assertEqual(len(evidence["motion_samples"]), 5)
        reviewed = self.call(f"/api/v3/runs/{run}/review-sessions",
                             data={"api_version": API_VERSION, "request_id": "long-native-review"})
        self.assertEqual(reviewed[0], 201, reviewed[2])
        self.assertEqual(reviewed[2]["binding"]["context"]["frames"], 1830)
        self.assertFalse(reviewed[2]["quality_accepted"])
        self.assertFalse(reviewed[2]["provider_dispatch_authorized"])
        endpoint = f'/api/v3/runs/{run}/review-sessions/{reviewed[2]["session_id"]}'
        data = {"api_version": API_VERSION, "request_id": "last-frames-attestation",
                "kind": "full_playback", "start_frame": 0, "end_frame": 1800,
                "attestation": PLAYBACK_ATTESTATION, "note": "This is synthetic QA, not human viewing."}
        partial = self.call(f"{endpoint}/evidence", data=data)
        self.assertEqual(partial[0], 400, partial[2])
        recorded = self.call(f"{endpoint}/evidence", data={**data, "end_frame": 1830})
        self.assertEqual(recorded[0], 201, recorded[2])
        self.assertEqual(recorded[2]["evidence"][0]["end_frame"], 1830)
        submitted = self.call(f"{endpoint}/submit", data={"api_version": API_VERSION,
            "request_id": "long-synthetic-assessment", "dimensions": None, "attestation": RATING_ATTESTATION})
        self.assertEqual(submitted[0], 201, submitted[2])
        self.assertFalse(submitted[2]["quality_accepted"])
        self.assertEqual(submitted[2]["review"]["decision"]["creative_status"], "inconclusive")
        service = ReviewService(self.graph)
        with service._tx() as cx:
            stored = dict(service._session(cx, run, reviewed[2]["session_id"]))
            tampered = copy.deepcopy(reviewed[2]["binding"])
            tampered["long_silent_proof"]["verification_sha256"] = "0" * 64
            # Even a self-consistent serialized digest is not a substitute for
            # the original journal's matching technical output.
            with self.assertRaises(ReviewError) as held:
                service._saved_binding(cx, {**stored, "binding_json": canonical(tampered),
                                            "binding_sha256": digest_json(tampered)})
            self.assertEqual(held.exception.code, "REVIEW_HISTORY_HOLD")
        with self.graph.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
        self.no_socket.assert_not_called()


class LongSilentRubricTests(unittest.TestCase):
    def test_actual_endpoint_and_rubric_parity_without_relaxing_legacy(self):
        fields = {"artifact_sha256": "a" * 64, "manifest_sha256": "b" * 64,
                  "reviewer_kind": "human", "reviewer_id": "synthetic-reviewer", "assessor_version": "qa",
                  "technical_status": "pass", "narrated": False, "captions": False,
                  "object_quality_required": True, "continuity_required": True, "nonfiction": True,
                  "source_map_complete": False}
        with self.assertRaises(ValueError):
            ReviewContext(frames=1801, **fields)
        with self.assertRaises(ValueError):
            LongSilentReviewContext(frames=1831, **fields)
        with self.assertRaises(ValueError):
            LongSilentReviewContext(frames=1830, **fields,
                evidence=(Evidence("play", fields["artifact_sha256"], "full_playback", 0, 1800),))

        def evidence(frames, audio_end):
            return (Evidence("play", fields["artifact_sha256"], "full_playback", 0, frames),
                    Evidence("audio", fields["artifact_sha256"], "audio_playback", 0, audio_end))

        long = LongSilentReviewContext(frames=1830, **fields, evidence=evidence(1830, 1829))
        historical = ReviewContext(frames=1800, **fields, evidence=evidence(1800, 1799))
        payload = {"schema": SCHEMA, "rubric": RUBRIC, "artifact_sha256": fields["artifact_sha256"],
                   "manifest_sha256": fields["manifest_sha256"], "dimensions": [
                       {"dimension": d, "status": "pass" if d in long.applicable else "not_applicable",
                        "score": 5 if d in long.applicable else None, "critical": False,
                        "reason": "Synthetic parity fixture, not an attestation.",
                        "evidence": ["play", "audio"] if d in long.applicable else []} for d in DIMENSIONS]}
        raw = canonical(payload)
        self.assertEqual(assess_long_silent(raw, long), assess(raw, historical))
        findings = {d.dimension: d for d in assess_long_silent(raw, long).dimensions}
        self.assertEqual(findings["sound_intent"].gate_reason, "AUDIO_PLAYBACK_REQUIRED")
        complete = LongSilentReviewContext(frames=1830, **fields, evidence=evidence(1830, 1830))
        findings = {d.dimension: d for d in assess_long_silent(raw, complete).dimensions}
        self.assertEqual(findings["sound_intent"].status, "pass")
        self.assertFalse(assess_long_silent(raw, complete).quality_accepted)
        self.assertEqual(assess_long_silent(raw.replace('"rubric":', '"rubric":"","rubric":'), complete).error,
                         "INVALID_ASSESSMENT")
