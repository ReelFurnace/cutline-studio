"""#78 read-only synthetic receipt checks through authenticated WSGI."""
import json
import sqlite3
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.costing import BudgetLedger
from cutline.v3.execution import TrustedScope
from cutline.v3.plan_admission import COMPARISON_FIXTURE, PlanAdmission
from cutline.v3.spending_preview import fixture_holds
from cutline.v3.store import V3Store
from cutline.v3.worker import OperationAccepted, Worker
import test_v3_routes as routes
from test_v3_plan_admission import example


def synthetic_plan(store, run_id):
    service = PlanAdmission(V3Store(store, TrustedScope("owner", "default")), COMPARISON_FIXTURE)
    offer = service.preview(run_id, run_cap_cents=454)
    service.reserve(offer, approved_digest=offer.fingerprint, approved_cents=offer.maximum_cents)
    return service, offer


def snapshot(store):
    with store.tx(False) as cx:
        tables = [r[0] for r in cx.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                          "AND name GLOB 'v3_*'")]
        return {name: [tuple(row) for row in cx.execute('SELECT * FROM "' + name + '" ORDER BY 1,2')]
                for name in tables + ["all_exposure"]}


def accepted(*_):
    raise OperationAccepted("private_synthetic_receipt")


class SpendingPreview(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("No network in fixture")))
        self.h = routes.V3Routes()
        self.addCleanup(self.h.doCleanups)
        self.h.setUp()
        self.run_id = self.h.admit(self.h.plan(manifest=example()))[2]["id"]
        self.path = "/api/v3/runs/" + self.run_id + "/cost-projection"
        self.assertNotIn("fixture_holds", self.h.call(self.path)[2])
        self.service, self.offer = synthetic_plan(self.h.root, self.run_id)
        self.speech = self.offer.purchases[-1].attempt

    def submit(self, handler=accepted):
        worker = self.service.fixture_worker(self.offer, handlers={"audio": handler})
        self.assertTrue(worker.tick(self.run_id))

    def read(self):
        before = snapshot(self.h.root)
        with patch.object(BudgetLedger, "reconcile", side_effect=AssertionError("No reconciliation")), \
                patch.object(BudgetLedger, "_commit_intent", side_effect=AssertionError("No purchase")), \
                patch.object(Worker, "tick", side_effect=AssertionError("No worker")):
            status, headers, body = self.h.call(self.path)
        self.assertEqual(status, 200, body)
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        self.assertEqual(headers["X-Cutline-Review-Scope"], "owner/default")
        self.assertFalse(body["provider_dispatch_authorized"])
        self.assertEqual(snapshot(self.h.root), before)
        for secret in ("private_synthetic_receipt", "synthetic-pin-1", "synthetic-project",
                       "cohort:", "fixture:", "approval", "authorized_by"):
            self.assertNotIn(secret, json.dumps(body))
        return body

    def test_operation_receipt_survives_restart_and_expiry_without_latching_or_rebuy(self):
        self.submit()
        first = self.read()
        self.assertEqual((first["settled_cents"], first["unresolved_cents"]), (0, 454))
        self.assertEqual(first["fixture_holds"], {
            "schema_version": "cutline.fixture-holds.v1", "read_only": True,
            "basis": "synthetic_fixture_only", "groups": [
                {"kind": "motion", "reason": "prepared", "each_cents": 64, "count": 6,
                 "run_held_after_one_resolved_cents": 390},
                {"kind": "narration", "reason": "operation_receipt", "each_cents": 70, "count": 1,
                 "run_held_after_one_resolved_cents": 384}]})
        h = self.h
        h.root = Store(h.root.root, require_existing=True)
        h.studio = Studio(h.root, "local-fixture-password")
        with patch("cutline.v3.store.time.time", return_value=self.offer.created_at + 32 * 86400):
            refreshed = self.read()
            self.assertTrue(refreshed["requote_required"])
            self.assertEqual(first["fixture_holds"], refreshed["fixture_holds"])

    def test_unknown_outcome_and_late_acceptance_are_not_a_charge_or_release(self):
        def timeout(*_):
            raise TimeoutError()

        self.submit(timeout)
        unknown = self.read()
        self.assertEqual(unknown["fixture_holds"]["groups"][-1]["reason"], "uncertain")
        self.assertEqual(unknown["unresolved_cents"], 454)
        # A ledger-only update is not a verified graph receipt. Reading the
        # projection cannot repair, poll or settle it.
        self.service.ledger.record_outcome(self.speech, state="accepted", receipt_ref="late_receipt")
        self.assertIsNone(self.read()["fixture_holds"])

    def test_intent_only_and_synchronous_bookkeeping_do_not_imply_an_operation_receipt(self):
        def local(ctx, path):
            path.write_bytes(b"synthetic")
            return {"sample_count": 640000, "sample_rate": 16000, "channels": 1, "sample_width": 2}

        self.submit(local)
        self.assertEqual(self.read()["fixture_holds"]["groups"][-1]["reason"], "local_marker")
        claim = V3Store(self.h.root, self.service.graph.scope,
                        fixture_plan_digest=self.offer.fingerprint).claim_next(self.run_id)
        self.assertTrue(self.service.begin_fixture(self.offer, claim))
        info = self.read()
        self.assertIn("dispatching", {g["reason"] for g in info["fixture_holds"]["groups"]})
        self.assertEqual((info["settled_cents"], info["unresolved_cents"]), (0, 454))

    def test_no_repeated_relief_on_previously_resolved_attempt(self):
        self.submit()
        # Disposable fixture setup, not an operation available to the reader.
        self.service.ledger.reconcile(self.speech, kind="confirmed_no_charge", amount_cents=0,
            expected_version=0, actor="private_reviewer", evidence_ref="fixture:invoice",
            evidence_id="private_invoice", reason="Offline invoice fixture")
        info = self.read()
        self.assertEqual(info["unresolved_cents"], 384)
        self.assertEqual(info["fixture_holds"]["groups"], [
            {"kind": "motion", "reason": "prepared", "each_cents": 64, "count": 6,
             "run_held_after_one_resolved_cents": 320}])
        self.assertNotIn("private_", json.dumps(info))

    def test_changed_pin_receipt_or_audit_snapshot_withheld(self):
        self.submit()
        for name, replacement in (("receipt_ref", "substituted"), ("credential_version", "other_pin"),
                                  ("created", 1), ("state", "uncertain"), ("quote_digest", "a" * 64)):
            with self.subTest(name=name):
                with self.h.root.tx() as cx:
                    original = cx.execute("SELECT " + name + " FROM v3_spend_reservations WHERE attempt_id=?",
                                          (self.speech,)).fetchone()[0]
                    update = "UPDATE v3_spend_reservations SET " + name + "=? WHERE attempt_id=?"
                    cx.execute(update, (replacement, self.speech))
                self.assertIsNone(self.read()["fixture_holds"])
                with self.h.root.tx() as cx:
                    cx.execute(update, (original, self.speech))

    def test_disagreeing_worker_claim_or_unapplied_evidence_withholds_forecast(self):
        self.submit()
        with self.h.root.tx() as cx:
            node = self.offer.purchases[-1].node_id
            where = " WHERE run_id=? AND node_id=?"
            ids = (self.run_id, node)
            token = cx.execute("SELECT claim_token FROM v3_nodes" + where, ids).fetchone()[0]
            cx.execute("UPDATE v3_nodes SET claim_token='stale'" + where, ids)
        self.assertIsNone(self.read()["fixture_holds"])
        with self.h.root.tx() as cx:
            cx.execute("UPDATE v3_nodes SET claim_token=?" + where, (token, *ids))
        self.assertIsNotNone(self.read()["fixture_holds"])
        with self.h.root.tx() as cx:
            cx.execute("INSERT INTO v3_spend_evidence VALUES ('orphan', ?, 'no-digest', '{}')", (self.speech,))
        self.assertIsNone(self.read()["fixture_holds"])

    def test_denied_reads_and_no_new_write_route(self):
        self.submit()
        other = self.h.studio.workspaces.create("Other")
        member = "a" * 32
        self.h.studio.accounts.member = lambda cookie: member if cookie == member else None
        self.h.studio.accounts.members = lambda: (member,)
        self.h.studio.tenants.members = self.h.studio.accounts.members
        self.h.studio.tenants.workspaces(member).store("default").save_workspace({
            "name": "Test", "brief": "Explain motion", "voice": "Kore", "cap": 550})
        before = snapshot(self.h.root)
        for expected, opts in (
            (401, {"headers": {"HTTP_AUTHORIZATION": ""}}),
            (409, {"headers": {"HTTP_X_CUTLINE_REVIEW_SCOPE": "different/default"}}),
            (404, {"scope": other, "cookie": self.h.studio.workspaces.cookie(other).split(";", 1)[0]}),
            (404, {"cookie": member, "headers": {"HTTP_AUTHORIZATION": "",
                                                "HTTP_X_CUTLINE_REVIEW_SCOPE": member + "/default"}}),
            (404, {"data": {"kind": "confirmed_no_charge", "amount_cents": 0}})):
            with self.subTest(expected=expected, opts=opts):
                code, _, body = self.h.call(self.path, **opts)
                self.assertEqual(code, expected, body)
                self.assertNotIn("fixture_holds", body)
                self.assertNotIn(self.run_id, json.dumps(body))
        self.assertEqual(snapshot(self.h.root), before)

    def test_receipt_lookup_is_in_the_aggregate_snapshot_and_sqlite_forbids_writes(self):
        self.submit()
        def probe(graph, cx, *args):
            self.assertTrue(cx.in_transaction)
            self.assertEqual(cx.execute("PRAGMA query_only").fetchone()[0], 1)
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                cx.execute("UPDATE v3_spend_reservations SET updated=updated WHERE 0")
            return fixture_holds(graph, cx, *args)
        with patch("cutline.v3.spending_preview.fixture_holds", side_effect=probe) as checked:
            self.assertTrue(self.read()["fixture_holds"]["read_only"])
        checked.assert_called_once()
