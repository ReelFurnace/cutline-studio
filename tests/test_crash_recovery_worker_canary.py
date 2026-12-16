"""Offline re-entry canary. No crash, native authority, or full export is claimed."""
from hashlib import sha256
import shutil
import time
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.costing import BudgetLedger
from cutline.v3.integration import worker_factory
from cutline.v3.media_probe import probe_video
from cutline.worker_supervisor import Supervisor
from tools.v3_render_fixture import fixture_manifest
import test_v3_costing as costing
import test_v3_routes as routes


def snapshot(store):
    """Logical rows, including admission, original scope and spending, not SQLite bytes."""
    with store.tx(False) as cx:
        names = [r[0] for r in cx.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {name: [dict(row) for row in cx.execute('SELECT * FROM "' + name.replace('"', '""') + '" ORDER BY rowid')]
                for name in names}


class StopOnFirstOutput:
    """Cooperative stop at the outer cycle boundary, never replace the worker."""
    def __init__(self, store):
        self.store = store
        self.stopped = False
        self.remaining_checks = 64

    def is_set(self):
        self.remaining_checks -= 1
        if self.remaining_checks <= 0:
            raise AssertionError("Canary exceeded its worker loop bound")
        with self.store.tx(False) as cx:
            return self.stopped or bool(cx.execute("SELECT 1 FROM v3_assets LIMIT 1").fetchone())

    def wait(self, _seconds):
        self.stopped = True  # No useful work; assertions below must fail.


class WorkerCycleCanary(unittest.TestCase):
    setUp = routes.V3Routes.setUp
    call = routes.V3Routes.call
    plan = routes.V3Routes.plan
    admit = routes.V3Routes.admit

    @unittest.skipUnless(all(shutil.which(t) for t in ("ffmpeg", "ffprobe", "prlimit")), "requires local media tools")
    def test_reopened_worker_completes_one_local_node_without_changing_settled_history(self):
        with patch("socket.socket", side_effect=AssertionError("offline only")) as socket:
            ledger = BudgetLedger(self.root, "owner/default")
            entry = "settled-canary-history"
            costing.reserve(ledger, costing.quote(run="historical-canary", amount=10000), entry)
            self.assertTrue(ledger.mark_dispatching(entry))
            receipt = ledger.record_outcome(entry, state="accepted", receipt_ref="synthetic-retained-receipt")
            ledger.reconcile(entry, evidence_id="settled-fixture", kind="confirmed_charge",
                             amount_cents=1, actor="fixture", reason="Synthetic historical settlement",
                             evidence_ref="synthetic-retained-receipt", billing_at=int(time.time()),
                             expected_version=receipt["version"])
            plan = self.plan(manifest=fixture_manifest(7))
            # Warm durable legacy/V3 storage through the normal idle worker before restart.
            prior = Supervisor(self.studio, engine_factory=worker_factory(self.studio))
            prior.serve(StopOnFirstOutput(self.root))
            self.assertIsNone(prior.fatal_reason)
            status, _, admitted = self.admit(plan)
            self.assertEqual(status, 201)
            rid = admitted["id"]
            original = self.root.root
            before = snapshot(self.root)
            self.root = Store(original, require_existing=True)
            self.studio = Studio(self.root, "local-fixture-password")
            supervisor = Supervisor(self.studio, engine_factory=worker_factory(self.studio))
            first, *rest = sorted(before["v3_nodes"], key=lambda row: row["ordinal"])
            self.assertEqual((first["run_id"], first["kind"], first["state"]), (rid, "video", "pending"))
            self.assertEqual(before["v3_assets"], [])
            self.assertEqual(before["v3_attempts"], [])
            self.assertEqual(before["v3_runs"][0]["state"], "queued")
            settled, = before["v3_spend_reservations"]
            self.assertEqual((settled["scope"], settled["state"], settled["ceiling"],
                              settled["receipt_ref"], settled["credential_version"]),
                             ("owner/default", "settled", 1, "synthetic-retained-receipt", "fixture-pin-1"))
            supervisor.serve(StopOnFirstOutput(self.root))
            self.assertIsNone(supervisor.fatal_reason)
            after = snapshot(self.root)
            socket.assert_not_called()

        self.assertEqual({t for t in before.keys() | after.keys() if before.get(t) != after.get(t)},
                         {"v3_nodes", "v3_runs", "v3_attempts", "v3_assets", "v3_events"})
        attempt, = after["v3_attempts"]
        asset, = after["v3_assets"]
        run, = after["v3_runs"]
        changed, *unchanged = sorted(after["v3_nodes"], key=lambda row: row["ordinal"])
        self.assertEqual(unchanged, rest)
        self.assertEqual(attempt["transport"], "local")
        self.assertIsNone(attempt["receipt"])
        self.assertEqual((attempt["state"], attempt["run_id"], attempt["node_id"], attempt["revision_id"]),
                         ("completed", rid, first["node_id"], plan["revision_id"]))
        self.assertEqual(changed, {**first, "state": "done", "claim_token": attempt["claim_token"],
                         "generation": first["generation"] + 1, "asset_revision_id": asset["revision_id"]})
        self.assertEqual(run, {**before["v3_runs"][0], "state": "running", "updated": run["updated"]})
        self.assertEqual(after["v3_events"][:len(before["v3_events"])], before["v3_events"])
        self.assertEqual([(r["run_id"], r["node_id"], r["kind"]) for r in after["v3_events"][len(before["v3_events"]):]],
                         [(rid, first["node_id"], "local_claim"), (rid, first["node_id"], "completed")])
        self.assertEqual((asset["producer_node_id"], asset["producer_attempt_id"], asset["revision_id"], asset["provenance"]),
                         (first["node_id"], attempt["id"], attempt["asset_revision_id"], "synthetic_offline"))
        path = original / asset["relative_path"]
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), asset["sha256"])
        measured = probe_video(path)
        self.assertEqual((measured["width"], measured["height"], measured["frame_count"]), (720, 1280, 72))
