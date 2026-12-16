"""Account-local graph cancellation versus the final financial intent (offline only)."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.v3.costing import BudgetLedger, CATEGORIES, Charge, Quote, Tariff
from cutline.v3.execution import TrustedScope, canonical, compile_execution
from cutline.v3.provider_adapters import OmniAdapter, ProviderJournal, prepare_omni_request
from cutline.v3.registry import offline_profiles
from cutline.v3.store import V3Store
from cutline.workspaces import Workspaces
from test_v3_provider_adapters import FixtureTransport, SPEC, document, identity, response
from tools.v3_render_fixture import fixture_manifest


class GraphSpendCancellationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.legacy = Store(Path(temp.name) / "workspace")
        Workspaces(self.legacy)
        self.graph = V3Store(self.legacy, TrustedScope("owner", "default"))
        self.revision = compile_execution(canonical(fixture_manifest(2)),
            capabilities=offline_profiles(), scope=self.graph.scope).revision
        self.run = self.graph.create(self.revision, request_id="first")
        self.ledger = BudgetLedger(self.legacy, "owner/default")
        self.journal = ProviderJournal(self.graph, self.ledger)

    def prepare(self, attempt="first-line", *, run=None, revision=None):
        request = prepare_omni_request(SPEC, identity=identity(scope=self.graph.scope,
            run_id=run or self.run, execution_revision_id=revision or self.revision.revision_id,
            node_id=next(n.node_id for n in self.revision.nodes if n.kind == "video"),
            attempt_id=attempt))
        tariff = Tariff("synthetic", "v1", "operation", 100000, evidence_ref="fixture:not-a-price")
        now = int(time.time())
        quote = Quote("owner/default", request.identity.run_id, request.identity.execution_revision_id,
            request.digest, "synthetic", (Charge("one", "video", tariff, 1, 1, 1),),
            tuple((c, "No other purchase in this fixture.") for c in sorted(CATEGORIES - {"video"})),
            now, now + 600)
        self.ledger.reserve(quote, attempt_id=attempt, approved_cents=10,
            run_cap_cents=100, credential_version=request.identity.credential_version,
            provider_model=request.identity.model)
        self.journal.prepare(request)

    def adapter(self, *responses):
        transport = FixtureTransport(*responses)
        return OmniAdapter(self.journal, transport=transport, credential_version="pin-original",
                           provider_account_id="project-original"), transport

    def test_cancel_before_submit_preserves_exact_hold_and_zero_transport_calls(self):
        self.prepare()
        before = self.ledger.inspect("first-line")
        self.graph.cancel(self.run)
        adapter, transport = self.adapter(response(document()))
        result = adapter.submit("first-line")
        self.assertEqual(transport.calls, [])
        self.assertEqual((result["phase"], result["error_code"], result["dispatch_count"]),
                         ("hold", "GRAPH_DISPATCH_BLOCKED", 0))
        self.assertEqual(self.ledger.inspect("first-line"), before)

    def test_local_resume_and_reopen_cannot_revive_old_paid_permission(self):
        self.prepare()
        self.graph.cancel(self.run)
        self.graph.resume(self.run)
        reopened = BudgetLedger(self.legacy, self.ledger.scope)
        with self.assertRaises(Conflict):
            reopened.mark_dispatching("first-line")
        self.assertEqual(reopened.inspect("first-line")["state"], "prepared")
        # The immutable cancellation belongs to this run, not the workspace.
        other = self.graph.create(self.revision, request_id="other")
        self.prepare("other-line", run=other)
        self.assertTrue(reopened.mark_dispatching("other-line"))

    def test_dispatch_winner_before_cancel_keeps_original_receipt_without_second_post(self):
        self.prepare()
        adapter, transport = self.adapter(response(document()))
        first = adapter.submit("first-line")
        self.assertTrue(first["has_receipt"])
        self.graph.cancel(self.run)
        self.assertEqual(adapter.submit("first-line")["dispatch_count"], 1)
        self.assertEqual(len(transport.calls), 1)
        self.assertFalse(self.ledger.mark_dispatching("first-line"))
        self.assertEqual(self.journal._row("first-line")["receipt"], "job-original")
        self.assertEqual(self.ledger.inspect("first-line")["audit"][-1]["evidence_ref"], "job-original")

    def test_mismatched_graph_revision_cannot_dispatch_under_an_existing_run(self):
        self.prepare(revision="wrong-execution")
        adapter, transport = self.adapter(response(document()))
        result = adapter.submit("first-line")
        self.assertEqual((result["error_code"], transport.calls), ("GRAPH_DISPATCH_BLOCKED", []))

    def test_cancel_and_resume_after_scan_force_fresh_snapshot(self):
        self.prepare()
        original = self.legacy._budget_guard
        changed = []
        @contextmanager
        def intervene():
            if not changed:
                self.graph.cancel(self.run)
                self.graph.resume(self.run)
                changed.append(True)
            with original():
                yield
        adapter, transport = self.adapter(response(document()))
        with patch.object(self.legacy, "_budget_guard", intervene):
            result = adapter.submit("first-line")
        self.assertTrue(changed)
        self.assertEqual((result["error_code"], result["dispatch_count"], transport.calls),
                         ("GRAPH_DISPATCH_BLOCKED", 0, []))
        self.assertEqual(self.ledger.inspect("first-line")["state"], "prepared")

    def test_unrelated_writes_retry_locally_then_commit_once_without_history_scan_under_lock(self):
        self.prepare()
        other = self.graph.create(self.revision, request_id="other")
        guard, check = self.legacy._budget_guard, self.ledger._check_graph_dispatch
        scans, commits_visible_on_release, changes = [], [], [True]
        held = False
        def scanned(*args):
            scans.append(held)
            return check(*args)
        @contextmanager
        def intervene():
            nonlocal held
            if changes:
                changes.pop()
                with self.graph.tx() as other_cx:
                    self.graph._event(other_cx, other, "local_progress", "Another run advanced.")
            with guard():
                held = True
                try:
                    yield
                finally:
                    with self.legacy.tx(False) as observer:
                        commits_visible_on_release.append(observer.execute(
                            "SELECT state FROM v3_spend_reservations WHERE attempt_id='first-line'").fetchone()[0])
                    held = False
        with patch.object(self.ledger, "_check_graph_dispatch", scanned), patch.object(
                self.legacy, "_budget_guard", intervene):
            self.assertTrue(self.ledger.mark_dispatching("first-line"))
        self.assertEqual(scans, [False, False])
        self.assertEqual(commits_visible_on_release, ["prepared", "dispatching"])

    def test_persistent_churn_is_unsent_and_same_attempt_can_be_rechecked(self):
        self.prepare()
        other = self.graph.create(self.revision, request_id="other")
        original = self.legacy._budget_guard
        @contextmanager
        def churn():
            with self.graph.tx() as cx:
                self.graph._event(cx, other, "local_progress", "Another run advanced.")
            with original():
                yield
        adapter, transport = self.adapter(response(document()))
        before = self.ledger.inspect("first-line")
        with patch.object(self.legacy, "_budget_guard", churn):
            held = adapter.submit("first-line")
        self.assertEqual((held["error_code"], held["dispatch_count"], transport.calls),
                         ("PREPARED_DISPATCH_BUSY", 0, []))
        self.assertEqual(self.ledger.inspect("first-line"), before)
        completed = adapter.submit("first-line")
        self.assertEqual((completed["phase"], completed["dispatch_count"], len(transport.calls)),
                         ("accepted", 1, 1))
        self.assertEqual(len(self.ledger.inspect()), 1)

    def test_non_wal_graph_declines_without_upgrading_or_waiting_on_account(self):
        self.prepare()
        with closing(sqlite3.connect(self.legacy.db)) as cx:
            self.assertEqual(cx.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        before = self.ledger.inspect("first-line")
        with patch.object(self.legacy, "_budget_guard", side_effect=AssertionError("Unsafe lock order")):
            with self.assertRaisesRegex(Conflict, "WAL"):
                self.ledger.mark_dispatching("first-line")
        self.assertEqual(self.ledger.inspect("first-line"), before)

    def test_non_wal_standalone_preserves_ordinary_ledger_dispatch(self):
        self.prepare(run="standalone-provider-run")
        with closing(sqlite3.connect(self.legacy.db)) as cx:
            self.assertEqual(cx.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        self.assertTrue(self.ledger.mark_dispatching("first-line"))
        self.assertFalse(self.ledger.mark_dispatching("first-line"))

    def test_last_snapshot_lost_to_same_attempt_never_reports_global_non_dispatch(self):
        self.prepare()
        other_run = self.graph.create(self.revision, request_id="other")
        other_store = Workspaces(Store(self.legacy.root, require_existing=True)).store("default")
        rival, guard, arrivals = BudgetLedger(other_store, "owner/default"), self.legacy._budget_guard, []
        @contextmanager
        def intervene():
            arrivals.append(True)
            if len(arrivals) < 3:
                with self.graph.tx() as cx:
                    self.graph._event(cx, other_run, "local_progress", "Another run advanced.")
            else:
                self.assertTrue(rival.mark_dispatching("first-line"))
                rival.record_outcome("first-line", state="accepted", receipt_ref="original-winner")
            with guard():
                yield
        with patch.object(self.legacy, "_budget_guard", intervene):
            self.assertFalse(self.ledger.mark_dispatching("first-line"))
        self.assertEqual(len(arrivals), 3)
        saved = self.ledger.inspect("first-line")
        self.assertEqual((saved["state"], saved["audit"][-1]["evidence_ref"]),
                         ("accepted", "original-winner"))
        self.assertEqual(len([e for e in saved["audit"] if e["action"] == "dispatch"]), 1)
