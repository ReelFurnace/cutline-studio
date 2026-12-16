"""Graph/asset crash tests; synthetic byte handlers are not media qualification.

The real FFmpeg end-to-end suite is owned by the media integration tests. These
handlers expose persistence boundaries without invoking any paid transport.
"""
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from cutline.db import Conflict, Store
from cutline.workspaces import Workspaces
from cutline.v3.assets import AssetStore
from cutline.v3.execution import ExecutionRevision, TrustedScope, compile_execution
from cutline.v3.manifest import CapabilityProfile, ModeCapability
from cutline.v3.store import V3Store
from cutline.v3.worker import OperationAccepted, OperationPending, Worker


CAPABILITIES = {"fixture-video": CapabilityProfile("fixture-video", "runtime-fixture-1", "offline", "synthetic-motion",
                    (ModeCapability("text_to_video", 90, 450, 30),), output_usd_per_second=Decimal("0"))}
FIXTURES = Path(__file__).parent / "fixtures" / "v3_manifest"


def draft(count=2):
    return (FIXTURES / f"{count}_shots.json").read_text()


class SimulatedCrash(BaseException):
    pass


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.legacy = Store(self.root / "studio")
        self.scope = TrustedScope("owner", "default")
        self.store = V3Store(self.legacy, self.scope)
        self.assets = AssetStore(self.store)
        self.calls = []

    def compile(self, payload=None, **kwargs):
        result = compile_execution(payload or draft(), capabilities=CAPABILITIES, scope=self.scope, **kwargs)
        self.assertTrue(result.valid, [i.to_dict() for i in result.issues])
        return result.revision

    def create(self, count=2, request="request", **kwargs):
        return self.store.create(self.compile(draft(count), **kwargs), request_id=request)

    def metadata(self, kind):
        if kind == "video":
            return {"width": 720, "height": 1280, "fps_num": 30, "fps_den": 1,
                    "frame_count": 450, "duration_num": 15, "duration_den": 1}
        if kind == "audio":
            return {"sample_rate": 24000, "sample_count": 48000, "channels": 1, "sample_width": 2}
        return {"schema_version": "synthetic.persistence-test.v1"}

    def handler(self, context, destination):
        self.calls.append(context.node.node_id)
        destination.write_bytes(("synthetic persistence fixture " + context.node.node_id).encode())
        return self.metadata(context.node.artifact_kind)

    def worker(self, **kwargs):
        handlers = {k: self.handler for k in ("video", "audio", "timeline", "render", "captions", "verify")}
        handlers.update(kwargs.pop("handlers", {}))
        return Worker(self.store, handlers=handlers, **kwargs)

    def input_asset(self, asset_id="shot_0", kind="video", **kwargs):
        path = self.root / "owned-input"
        path.write_bytes(b"owned input for persistence test")
        return self.assets.ingest(path, asset_id=asset_id, kind=kind, metadata=self.metadata(kind),
                                  provenance="owned_import", **kwargs)

    def test_variable_graph_executes_and_preserves_legacy_queue(self):
        for count in (2, 7):
            rid = self.create(count, request=f"run-{count}")
            self.worker().run_until_idle(rid)
            run = self.store.get_run(rid)
            self.assertEqual(run["state"], "review")
            self.assertEqual(sum(n["kind"] == "video" for n in run["nodes"]), count)
            self.assertEqual(sum(n["kind"] == "audio" for n in run["nodes"]), 1)
            self.assertFalse(run["production_qualified"])
            self.assertFalse(run["provider_dispatch_authorized"])
            self.assertEqual(run["creative_quality"], "inconclusive")
            self.assertTrue(self.store.artifact_for_run(rid, "_render"))
        with self.legacy.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM runs").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

    def test_strict_scope_and_live_gate(self):
        result = compile_execution(draft(), capabilities=CAPABILITIES, scope=self.scope, mode="live")
        self.assertFalse(result.valid)
        self.assertIn("LIVE_EXECUTION_DISABLED", [i.code for i in result.issues])
        wrong = compile_execution(draft(), capabilities=CAPABILITIES, scope=TrustedScope("other", "default")).revision
        with self.assertRaises(Conflict):
            self.store.create(wrong, request_id="bad")
        with self.assertRaises(Conflict):
            V3Store(self.legacy, TrustedScope("other", "default"))

    def test_revision_defensive_copies_digest_and_database_immutability(self):
        revision = self.compile()
        manifest = revision.manifest
        manifest["shots"][0]["prompt"] = "changed"
        node = revision.nodes[0]
        node.request["shot"]["prompt"] = "changed"
        self.assertNotEqual(revision.manifest["shots"][0]["prompt"], "changed")
        self.assertEqual(ExecutionRevision.from_dict(revision.to_dict()), revision)
        changed = revision.to_dict()
        changed["nodes"][0]["request"]["shot"]["prompt"] = "changed"
        with self.assertRaises(ValueError):
            ExecutionRevision.from_dict(changed)
        self.store.create(revision, request_id="immutable")
        for statement in ("UPDATE v3_execution_revisions SET digest='changed'", "DELETE FROM v3_execution_revisions"):
            with self.assertRaises(sqlite3.IntegrityError):
                with self.store.tx() as cx:
                    cx.execute(statement)

    def test_idempotent_admission_and_changed_request_conflict(self):
        revision = self.compile()
        rid = self.store.create(revision, request_id="same")
        self.assertEqual(self.store.create(revision, request_id="same"), rid)
        self.assertEqual(self.store.lookup_request("same")["request_digest"], revision.digest)
        with self.assertRaises(Conflict):
            self.store.create(self.compile(draft(7)), request_id="same")

    def test_completed_ancestors_are_reused_after_restart(self):
        rid = self.create()
        self.assertTrue(self.worker().tick(rid))
        first = self.store.artifact_for_run(rid, "shot_0")
        checksum = self.assets.get(first).sha256
        self.worker().run_until_idle(rid)
        self.assertEqual(self.calls.count("video:shot_0"), 1)
        self.assertEqual(self.store.artifact_for_run(rid, "shot_0"), first)
        self.assertEqual(self.assets.get(first).sha256, checksum)
        self.assertEqual(self.store.get_run(rid)["state"], "review")

    def test_recover_persisted_output_before_completion_without_regeneration(self):
        rid = self.create()
        claim = self.store.claim_next(rid)
        source = self.root / "interrupted-output"
        source.write_bytes(b"output persisted just before process death")
        asset = self.assets.ingest(source, asset_id="shot_0", kind="video", metadata=self.metadata("video"),
                                  provenance="synthetic_offline", producer_node_id=claim.node_id,
                                  producer_attempt_id=claim.attempt_id)
        self.worker().run_until_idle(rid)
        self.assertNotIn("video:shot_0", self.calls)
        self.assertEqual(self.store.artifact_for_run(rid, "shot_0"), asset.revision_id)

    def test_uncertain_dispatch_is_not_replayed_after_crash(self):
        rid = self.create()
        submits = []
        def crash(context, destination):
            context.fixture_dispatch()
            submits.append(context.claim.attempt_id)
            raise SimulatedCrash()
        with self.assertRaises(SimulatedCrash):
            self.worker(handlers={"video": crash}).tick(rid)
        self.worker(handlers={"video": crash}).run_until_idle(rid)
        self.assertEqual(len(submits), 1)
        run = self.store.get_run(rid)
        self.assertEqual(run["nodes"][0]["state"], "uncertain")
        self.assertFalse(run["actions"]["resume"])
        with self.assertRaises(Conflict):
            self.store.resume(rid)

    def test_accepted_operation_polls_original_receipt_without_new_attempt(self):
        rid = self.create()
        submits, polls = [], []
        def submit(context, destination):
            context.fixture_dispatch()
            submits.append(context.claim.attempt_id)
            raise OperationAccepted("synthetic_operation_1")
        def poll(context, destination):
            polls.append((context.claim.attempt_id, context.claim.receipt))
            return self.handler(context, destination)
        self.worker(handlers={"video": submit}).tick(rid)
        self.assertFalse(self.worker().tick(rid))
        self.worker(poll_handlers={"video": poll}).tick(rid)
        self.assertEqual(polls, [(submits[0], "synthetic_operation_1")])
        self.assertEqual(self.store.get_run(rid)["attempt_count"], 1)
        self.worker().run_until_idle(rid)
        self.assertEqual(self.store.get_run(rid)["state"], "review")

    def test_pending_poll_yields_and_keeps_receipt(self):
        rid = self.create()
        claim = self.store.claim_next(rid)
        self.store.record_fixture_dispatch(claim)
        self.store.accept_fixture(claim, "pending_receipt")
        calls = []
        def poll(context, destination):
            calls.append(context.claim.receipt)
            raise OperationPending()
        self.assertEqual(self.worker(poll_handlers={"video": poll}).run_until_idle(rid), 0)
        self.assertEqual(calls, ["pending_receipt"])
        self.assertEqual(self.store.get_run(rid)["nodes"][0]["state"], "accepted")

    def test_stale_claim_cannot_commit_after_recovery(self):
        rid = self.create()
        old = self.store.claim_next(rid)
        self.store.recover_interrupted()
        current = self.store.claim_next(rid)
        asset = self.input_asset(producer_node_id=current.node_id, producer_attempt_id=current.attempt_id)
        with self.assertRaises(Conflict):
            self.store.complete(old, asset.revision_id)
        self.store.complete(current, asset.revision_id)
        with self.assertRaises(Conflict):
            self.store.complete(current, asset.revision_id)

    def test_unbound_owned_asset_and_another_nodes_output_cannot_complete_claim(self):
        rid = self.create()
        claim = self.store.claim_next(rid)
        unrelated = self.input_asset("unrelated_asset")
        with self.assertRaisesRegex(Conflict, "not produced"):
            self.store.complete(claim, unrelated.revision_id)
        first = self.input_asset(producer_node_id=claim.node_id, producer_attempt_id=claim.attempt_id)
        self.store.complete(claim, first.revision_id)
        second = self.store.claim_next(rid)
        with self.assertRaisesRegex(Conflict, "not produced"):
            self.store.complete(second, first.revision_id)
        other_run = self.create(request="another-run")
        other_claim = self.store.claim_next(other_run)
        with self.assertRaisesRegex(Conflict, "not produced"):
            self.store.complete(other_claim, first.revision_id)
        self.assertIsNone(self.store.artifact_for_run(rid, "shot_1"))

    def test_cancel_retains_inflight_receipt_and_completed_assets(self):
        rid = self.create()
        self.worker().tick(rid)
        saved = self.store.artifact_for_run(rid, "shot_0")
        claim = self.store.claim_next(rid)
        self.store.record_fixture_dispatch(claim)
        self.store.accept_fixture(claim, "cancelled_but_accepted")
        self.store.cancel(rid)
        self.assertFalse(self.worker().tick(rid))
        self.assertEqual(self.store.artifact_for_run(rid, "shot_0"), saved)
        self.assertEqual(self.store.get_run(rid)["nodes"][1]["state"], "accepted")
        self.assertFalse(self.store.get_run(rid)["actions"]["resume"])
        self.worker(poll_handlers={"video": self.handler}).tick(rid)
        self.assertEqual(self.store.get_run(rid)["state"], "cancelled")

    def test_terminal_runs_remain_unchanged_across_idle_ticks_restart_and_sibling_work(self):
        review = self.create(request="finished")
        self.worker().run_until_idle(review)
        cancelled = self.create(request="cancelled")
        self.store.cancel(cancelled)
        self.assertEqual(self.store.get_run(review)["state"], "review")
        self.assertEqual(self.store.get_run(cancelled)["state"], "cancelled")
        # SQLite's clock has whole-second resolution. Use distinct past values
        # so a spurious rewrite can't look unchanged on a fast CI runner.
        with self.store.tx() as cx:
            cx.executemany("UPDATE v3_runs SET updated=? WHERE id=?", ((1, review), (2, cancelled)))

        def snapshot(rid):
            with self.store.tx(False) as cx:
                attempts = [tuple(r) for r in cx.execute(
                    "SELECT * FROM v3_attempts WHERE run_id=? ORDER BY rowid", (rid,))]
            return self.store.get_run(rid), attempts

        saved = {rid: snapshot(rid) for rid in (review, cancelled)}
        def check_unchanged(step):
            for name, rid in (("review", review), ("cancelled", cancelled)):
                with self.subTest(step=step, state=name):
                    self.assertEqual(snapshot(rid), saved[rid])

        self.assertFalse(self.worker().tick())
        check_unchanged("idle")
        self.store = V3Store(Store(self.legacy.root), self.scope)
        self.assertFalse(self.worker().tick())
        check_unchanged("reopened")
        sibling = self.create(request="new-work")
        self.assertTrue(self.worker().tick())
        self.assertEqual(self.store.get_run(sibling)["attempt_count"], 1)
        self.assertEqual(self.store.get_run(sibling)["nodes"][0]["state"], "done")
        check_unchanged("sibling")

    def test_terminal_scan_repairs_state_or_stale_error_and_preserves_cancel_reason(self):
        review = self.create(request="finished")
        self.worker().run_until_idle(review)
        for state, error in (("hold", None), ("review", "")):
            with self.subTest(previous_state=state, previous_error=error):
                with self.store.tx() as cx:
                    cx.execute("UPDATE v3_runs SET state=?,public_error=?,updated=1 WHERE id=?",
                               (state, error, review))
                self.assertFalse(self.worker().tick(review))
                repaired = self.store.get_run(review)
                self.assertEqual(repaired["state"], "review")
                self.assertIsNone(repaired["public_error"])
                self.assertGreater(repaired["updated"], 1)

        cancelled = self.create(request="cancelled")
        self.store.cancel(cancelled)
        with self.store.tx() as cx:
            cx.execute("UPDATE v3_runs SET state='hold',public_error='saved reason',updated=1 WHERE id=?",
                       (cancelled,))
        self.assertFalse(self.worker().tick(cancelled))
        repaired = self.store.get_run(cancelled)
        self.assertEqual((repaired["state"], repaired["public_error"]), ("cancelled", "saved reason"))
        self.assertGreater(repaired["updated"], 1)

    def test_cancelled_local_run_can_explicitly_resume_unchanged_assets(self):
        rid = self.create()
        self.worker().tick(rid)
        saved = self.store.artifact_for_run(rid, "shot_0")
        self.store.cancel(rid)
        self.assertEqual(self.store.get_run(rid)["state"], "cancelled")
        self.store.resume(rid)
        self.worker().run_until_idle(rid)
        self.assertEqual(self.store.artifact_for_run(rid, "shot_0"), saved)
        self.assertEqual(self.calls.count("video:shot_0"), 1)

    def test_tampered_asset_holds_descendants_without_rebuying_source(self):
        rid = self.create()
        self.worker().tick(rid)
        first = self.assets.get(self.store.artifact_for_run(rid, "shot_0"))
        self.assets.path(first).write_bytes(b"tampered bytes")
        self.worker().run_until_idle(rid)
        self.assertEqual(self.store.get_run(rid)["state"], "hold")
        self.assertEqual(self.calls.count("video:shot_0"), 1)
        self.assertNotIn("compile:timeline", self.calls)
        self.assertIsNone(self.store.artifact_for_run(rid, "_render"))

    def test_asset_binding_reuses_owned_bytes_and_cross_workspace_is_denied(self):
        asset = self.input_asset()
        rid = self.create(asset_bindings={"shot_0": asset.revision_id})
        self.worker().run_until_idle(rid)
        self.assertNotIn("video:shot_0", self.calls)
        self.assertEqual(self.store.artifact_for_run(rid, "shot_0"), asset.revision_id)
        catalog = Workspaces(self.legacy)
        other_id = catalog.create("Other")
        other_scope = TrustedScope("owner", other_id)
        other = V3Store(catalog.store(other_id), other_scope)
        revision = compile_execution(draft(), capabilities=CAPABILITIES, scope=other_scope,
                                     asset_bindings={"shot_0": asset.revision_id}).revision
        with self.assertRaises(Conflict):
            other.create(revision, request_id="cross-workspace")
        with self.assertRaises(Conflict):
            AssetStore(other).path(asset)

    def test_materialized_request_pins_resolved_ancestor_hashes(self):
        rid = self.create()
        worker = self.worker()
        while self.store.artifact_for_run(rid, "_timeline") is None:
            self.assertTrue(worker.tick(rid))
        with self.store.tx(False) as cx:
            attempt = cx.execute("SELECT request_json,request_digest FROM v3_attempts WHERE run_id=? AND node_id='compile:timeline'", (rid,)).fetchone()
        request = json.loads(attempt["request_json"])
        source = self.assets.get(self.store.artifact_for_run(rid, "shot_0"))
        self.assertIn(source.sha256, [a["sha256"] for a in request["input_assets"]])
        self.assertFalse(request["provider_dispatch_authorized"])
        self.assertEqual(len(request["input_assets"]), 4)

    def test_asset_paths_and_metadata_do_not_escape_public_serialization(self):
        asset = self.input_asset()
        public = json.dumps(asset.to_dict())
        self.assertNotIn(str(self.root), public)
        self.assertNotIn("relative_path", public)
        with self.assertRaises(Conflict):
            self.assets.path(replace(asset, relative_path="../../outside"))
        for revision_id in ("../outside", "/etc/passwd", "https://example.com/file"):
            with self.assertRaises(Conflict):
                self.assets.get(revision_id)
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.tx() as cx:
                cx.execute("UPDATE v3_assets SET metadata_json='{}'")

    def test_unhandled_handler_error_is_redacted_and_retry_keeps_sources(self):
        rid = self.create()
        def failure(context, destination):
            raise RuntimeError("private /secret/key and https://provider?token=sensitive")
        self.worker(handlers={"timeline": failure}).run_until_idle(rid)
        response = json.dumps(self.store.get_run(rid))
        self.assertNotIn("/secret", response)
        self.assertNotIn("sensitive", response)
        self.store.resume(rid)
        self.worker().run_until_idle(rid)
        self.assertEqual(self.calls.count("video:shot_0"), 1)
        self.assertEqual(self.store.get_run(rid)["state"], "review")

    def test_two_admissions_with_same_key_create_one_graph(self):
        revision = self.compile()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.store.create(revision, request_id="racing"), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(len(self.store.list_runs()), 1)

    def test_worker_file_lock_prevents_reclaim_during_active_handler(self):
        rid = self.create()
        entered, release = threading.Event(), threading.Event()
        def blocked(context, destination):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test handler timed out")
            return self.handler(context, destination)
        first = self.worker(handlers={"video": blocked})
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(first.tick, rid)
            self.assertTrue(entered.wait(2))
            try:
                self.assertFalse(self.worker().tick(rid))
                self.assertEqual(self.store.get_run(rid)["attempt_count"], 1)
            finally:
                release.set()
            self.assertTrue(running.result(timeout=5))
        self.assertEqual(self.calls.count("video:shot_0"), 1)

    def test_invalid_receipt_holds_without_crashing_worker_or_resubmitting(self):
        rid = self.create()
        def invalid(context, destination):
            context.fixture_dispatch()
            raise OperationAccepted("https://provider.invalid/?signed=secret")
        self.assertTrue(self.worker(handlers={"video": invalid}).tick(rid))
        self.assertEqual(self.store.get_run(rid)["nodes"][0]["state"], "uncertain")
        self.assertFalse(self.worker().tick(rid))
        self.assertNotIn("signed", json.dumps(self.store.get_run(rid)))

    def test_altered_node_contract_is_held_before_handler(self):
        rid = self.create()
        with self.store.tx() as cx:
            cx.execute("UPDATE v3_nodes SET request_digest='changed' WHERE run_id=? AND node_id='video:shot_0'", (rid,))
        self.assertFalse(self.worker().tick(rid))
        self.assertEqual(self.calls, [])
        self.assertIn("EXECUTION_RECORD_INVALID", self.store.get_run(rid)["public_error"])

    def test_crash_retries_stop_at_durable_local_attempt_limit(self):
        rid = self.create()
        def interrupted(context, destination):
            raise SimulatedCrash()
        for _ in range(3):
            with self.assertRaises(SimulatedCrash):
                self.worker(handlers={"video": interrupted}).tick(rid)
        self.assertFalse(self.worker().tick(rid))
        run = self.store.get_run(rid)
        self.assertEqual(run["attempt_count"], 3)
        self.assertFalse(run["actions"]["resume"])
        self.assertIn("ATTEMPT_LIMIT_REACHED", run["public_error"])

    def test_dependency_order_is_not_visual_array_order(self):
        manifest = json.loads(draft())
        manifest["shots"][0]["depends_on"] = ["shot_1"]
        rid = self.store.create(self.compile(json.dumps(manifest)), request_id="graph-order")
        self.worker().run_until_idle(rid)
        self.assertLess(self.calls.index("video:shot_1"), self.calls.index("video:shot_0"))
        self.assertEqual(self.store.get_run(rid)["state"], "review")


if __name__ == "__main__":
    unittest.main()
