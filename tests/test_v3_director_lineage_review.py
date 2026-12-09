"""Independent lineage boundary regressions, using disposable local data only."""
from pathlib import Path
import unittest
from unittest.mock import patch

from cutline.admission import Ticket
from cutline.db import Conflict, Store
from cutline.v3.api import API_VERSION
from cutline.v3.director_execution import DirectorExecution, LineageError
from cutline.v3.store import V3Store
from test_v3_director_execution import BridgeFixture
import test_v3_director_journal as journal_fixtures


class IndependentLineageReviewTests(BridgeFixture, unittest.TestCase):
    def setUp(self):
        journal_fixtures.DirectorJournalTests.setUp(self)
        self.setup_bridge()

    def test_case_variant_orphan_is_a_hold_and_is_not_bootstrapped(self):
        separate = V3Store(Store(Path(self.temp.name) / "review-orphan"), self.store.scope)
        with separate.tx() as cx:
            cx.execute("CREATE TABLE V3_PLAN_LINEAGE_FUTURE (evidence TEXT)")
            cx.execute("INSERT INTO V3_PLAN_LINEAGE_FUTURE VALUES ('retained')")
        with self.assertRaises(LineageError) as caught:
            DirectorExecution(separate)
        self.assertEqual(caught.exception.code, "LINEAGE_SCHEMA_HOLD")
        with separate.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT evidence FROM V3_PLAN_LINEAGE_FUTURE").fetchone()[0], "retained")
            self.assertIsNone(cx.execute("SELECT 1 FROM sqlite_master WHERE name='v3_plan_lineage_schema'").fetchone())

    def test_postcommit_conflict_never_reports_safe_new_admission(self):
        plan = self.prepare()
        path = f"/api/v3/director/execution-plans/{plan['plan_id']}/admit"
        body = {"api_version": API_VERSION, **self.confirmation("review-lost-commit")}
        original = Ticket.confirm
        def lost(ticket, **kwargs):
            original(ticket, **kwargs)
            raise Conflict("Fixture acknowledgement failed after committed confirmation")
        with patch.object(Ticket, "confirm", lost):
            response = self.call(path, method="POST", body=body)
        self.assertEqual(response["status"], 409)
        self.assertNotIn("ADMISSION_NOT_COMMITTED", response["body"])
        self.assertNotIn("safe_to_start_new", response["body"])
        self.assertEqual(self.lineage_counts()["v3_runs"], 1)
        self.assertEqual(self.lineage_counts()["v3_plan_lineage_admissions"], 1)
        result = self.post(path, self.confirmation("review-lost-commit"))
        self.assertTrue(result["replayed"])
        self.assertEqual(self.lineage_counts()["v3_runs"], 1)
        lineage = self.bridge.lineage(result["id"])
        self.assertEqual(lineage["plan_id"], plan["plan_id"])
        self.assertFalse(lineage["source_reviewed"])

    def test_expiration_between_check_and_transaction_keeps_no_link_or_run(self):
        clock = [1000]
        self.bridge.clock = lambda: clock[0]
        plan = self.prepare()
        before = self.lineage_counts()
        original = self.bridge.store.create
        def expire(revision, **kwargs):
            clock[0] = plan["expires_at"]
            return original(revision, **kwargs)
        with patch.object(self.bridge.store, "create", expire), self.assertRaises(LineageError) as caught:
            self.admit(plan, request="review-expiring")
        self.assertEqual(caught.exception.code, "LINEAGE_PLAN_EXPIRED")
        self.assertEqual(self.lineage_counts(), before)
        self.assertFalse(self.bridge.plan(plan["plan_id"])["current_binding"])

