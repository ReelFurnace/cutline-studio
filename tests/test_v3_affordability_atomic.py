"""Atomic hold reference for #77. Test-only, fake single-request prices, no I/O to providers."""
from contextlib import nullcontext
from dataclasses import replace
import multiprocessing
from pathlib import Path
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Conflict, DAILY_CAP, Store
from cutline.v3.costing import BudgetLedger, CATEGORIES, Charge, Quote, Tariff, digest
from cutline.v3.execution import TrustedScope, canonical, compile_execution
from cutline.v3.registry import offline_profiles
from cutline.v3.store import V3Store
from cutline.workspaces import Workspaces
from tools.v3_render_fixture import fixture_manifest


RATE = Tariff("synthetic-request", "fixture-v1", "one-request", 7_200_001,
              evidence_ref="fixture:never-provider-rates")
PIN, MODEL = "synthetic-key-version-1", "fixture-motion"


def open_graph(root, ws):
    catalog = Workspaces(Store(root, require_existing=True))
    return V3Store(catalog.store(ws), TrustedScope("offline_owner", ws))


def quote_for(graph, run, created):
    revision = graph.load_revision(run)  # verifies the saved graph digest and scope
    scope = revision.scope
    charges = []
    for node in revision.nodes:
        if node.kind in ("silence", "timeline", "render", "captions", "verify"):
            continue  # explicitly local in this synthetic graph
        if node.kind != "video" or node.request.get("source_revision_id"):
            raise Conflict("This fixture cannot price that node or infer asset reuse.")
        charges.append(Charge(node.node_id, "video", RATE, 1, 1, 1))
    return Quote(f"{scope.account_id}/{scope.workspace_id}", run, revision.revision_id,
                 revision.digest, "fixture-atomic-v1", tuple(charges),
                 tuple((category, "Not purchased in this saved offline graph.")
                       for category in sorted(CATEGORIES - {"video"})), created, created + 600)


def lines(plan):
    for charge in plan.charges:
        # Stable across re-quotes: changing the full quote cannot mint new attempts.
        attempt = "fixture:" + digest((plan.scope, plan.run_id, charge.item_id))
        line = replace(plan, charges=(charge,), request_digest=digest((plan.digest, charge.item_id)))
        yield attempt, line


class LockedFixtureTransaction:
    """Pass an already locked transaction to the unmodified ledger. Never use outside this test."""
    def __init__(self, cx, store):
        if not cx.in_transaction:
            raise AssertionError("Missing outer workspace transaction")
        self.cx = cx
        self.check_budget = store.check_budget

    def _budget_guard(self):
        return nullcontext()  # caller owns real account guard until real transaction commits

    def tx(self):
        return nullcontext(self.cx)


def prepare(graph, plan, *, approved, run_cap, pin=PIN):
    """Reference only: reserve every fresh node or none; NO dispatch permission returned."""
    if graph.legacy.account_budget is None:
        raise Conflict("Account catalog is required.")
    expected = quote_for(graph, plan.run_id, plan.created_at)
    if expected.digest != plan.digest:
        raise Conflict("Quote does not match the immutable execution scope, revision and pricing.")
    purchases = dict(lines(expected))
    holds = sum(q.ceiling_cents for q in purchases.values())
    if type(approved) is not int or approved != holds or approved > run_cap:
        raise Conflict("Approval must cover the exact sum of individual purchase ceilings.")
    with graph.legacy._budget_guard(), graph.tx() as cx:
        rows = cx.execute("SELECT scope,attempt_id FROM v3_spend_reservations WHERE run_id=?",
                          (plan.run_id,)).fetchall()
        if rows and ({r["attempt_id"] for r in rows} != purchases.keys() or
                     any(r["scope"] != plan.scope for r in rows)):
            raise Conflict("Partial or unrelated attempt history: no replacement or purchase.")
        if not rows:
            run = cx.execute("SELECT state,cancel_requested FROM v3_runs WHERE id=?",
                             (plan.run_id,)).fetchone()
            if (run is None or tuple(run) != ("queued", 0) or
                    cx.execute("SELECT 1 FROM v3_nodes WHERE run_id=? AND state!='pending' LIMIT 1",
                               (plan.run_id,)).fetchone() or
                    cx.execute("SELECT 1 FROM v3_attempts WHERE run_id=? LIMIT 1", (plan.run_id,)).fetchone() or
                    cx.execute("SELECT 1 FROM all_exposure WHERE run_id=? LIMIT 1", (plan.run_id,)).fetchone()):
                raise Conflict("Only new pristine offline runs qualify; existing evidence must be preserved.")
            graph.legacy.check_budget(cx, plan.run_id, run_cap, holds)
        ledger = BudgetLedger(LockedFixtureTransaction(cx, graph.legacy), plan.scope)
        for attempt, purchase in purchases.items():
            # No umbrella row: each prepared attempt is its own portion of the hold.
            # Matching rows are read-only replays, including uncertain/settled rows.
            ledger.reserve(purchase, attempt_id=attempt, approved_cents=purchase.ceiling_cents,
                           run_cap_cents=run_cap, credential_version=pin, provider_model=MODEL)


def wait_for(path):
    deadline = time.monotonic() + 20
    while not path.exists():
        if time.monotonic() > deadline:
            raise RuntimeError("Fixture contender did not reach its start barrier")
        time.sleep(.01)


def contender(root, ws, run, created, gate):
    graph = open_graph(root, ws)  # fresh catalog, account lock and SQLite connections per process
    plan = quote_for(graph, run, created)
    (gate / (ws + ".ready")).touch()
    wait_for(gate / "go")
    try:
        prepare(graph, plan, approved=1442, run_cap=1442)
    except Conflict as exc:
        result = str(exc)
    else:
        result = "prepared"
    (gate / (ws + ".result")).write_text(result)


class AtomicAffordabilityTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.gate = Path(tmp.name)
        self.root = self.gate / "account"
        self.catalog = Workspaces(Store(self.root))
        self.created = int(time.time())
        self.graph, self.plan = self.new_graph("default")
        self.scope = self.plan.scope
        self.ledger = BudgetLedger(self.graph.legacy, self.scope)

    def new_graph(self, ws):
        graph = open_graph(self.root, ws)
        result = compile_execution(canonical(fixture_manifest(2)), capabilities=offline_profiles(),
                                   scope=graph.scope)
        self.assertTrue(result.valid)
        run = graph.create(result.revision, request_id="fixture-plan")
        return graph, quote_for(graph, run, self.created)

    def hold(self, **overrides):
        prepare(self.graph, self.plan, **({"approved": 1442, "run_cap": 1442} | overrides))

    def history(self):
        with self.graph.tx(False) as cx:
            rows = [tuple(x) for x in cx.execute("SELECT attempt_id,state,ceiling,receipt_ref,"
                         "credential_version,provider_model,quote_digest FROM v3_spend_reservations ORDER BY attempt_id")]
            audit = [tuple(x) for x in cx.execute("SELECT * FROM v3_spend_events ORDER BY id")]
            exposure = cx.execute("SELECT coalesce(sum(ceiling),0) FROM all_exposure").fetchone()[0]
            return rows, audit, exposure

    def test_exact_integer_hold_then_consume_once_and_replay_after_restart(self):
        self.assertEqual(self.plan.ceiling_cents, 1441)  # aggregate micro-USD rounds less than two purchases
        with self.assertRaisesRegex(Conflict, "individual purchase"):
            self.hold(approved=1441)
        self.assertEqual(self.history(), ([], [], 0))
        self.hold()
        first, second = dict(lines(self.plan))
        self.assertEqual(self.history()[-1], 1442)
        # Existing ledger's one-winner CAS. No mock receipts replace saved values on re-open.
        for attempt, state, receipt in ((first, "accepted", "fixture:original"),
                                        (second, "uncertain", None)):
            self.assertTrue(self.ledger.mark_dispatching(attempt))
            self.ledger.record_outcome(attempt, state=state, receipt_ref=receipt)
        previous = self.history()
        self.graph = open_graph(self.root, "default")
        self.hold()
        reopened = BudgetLedger(self.graph.legacy, self.scope)
        self.assertFalse(reopened.mark_dispatching(first))
        self.assertFalse(reopened.mark_dispatching(second))
        for overrides in ({"pin": "fixture-rotated"}, {"run_cap": 1443}):
            with self.assertRaisesRegex(Conflict, "bound to another request"):
                self.hold(**overrides)
        self.assertEqual(self.history(), previous)
        self.assertEqual(previous[-1], 1442)
        self.assertEqual({(r[1], r[3], r[4]) for r in previous[0]},
                         {("accepted", "fixture:original", PIN), ("uncertain", None, PIN)})

    def test_late_failure_rolls_back_every_row_and_audit_event(self):
        original = BudgetLedger.reserve
        def fail_second(ledger, purchase, **kw):
            if purchase.charges[0].item_id == self.plan.charges[-1].item_id:
                raise RuntimeError("simulated crash before commit")
            return original(ledger, purchase, **kw)
        with patch.object(BudgetLedger, "reserve", fail_second), self.assertRaises(RuntimeError):
            self.hold()
        self.assertEqual(self.history(), ([], [], 0))
        self.hold()
        self.assertEqual(self.history()[-1], 1442)

    def test_existing_foreign_attempt_and_changed_quote_refuse_without_new_exposure(self):
        with self.assertRaisesRegex(Conflict, "immutable"):
            prepare(self.graph, replace(self.plan, charges=self.plan.charges[:1]), approved=721, run_cap=1442)
        with self.assertRaisesRegex(Conflict, "immutable"):
            prepare(self.graph, replace(self.plan, scope="someone/default"), approved=1442, run_cap=1442)
        purchase = next(lines(self.plan))[1]
        self.ledger.reserve(purchase, attempt_id="prior-operation", approved_cents=721,
                            run_cap_cents=1442, credential_version=PIN, provider_model=MODEL)
        self.assertTrue(self.ledger.mark_dispatching("prior-operation"))
        self.ledger.record_outcome("prior-operation", state="uncertain")
        baseline = self.history()
        with self.assertRaisesRegex(Conflict, "unrelated attempt"):
            self.hold()
        self.assertEqual(self.history(), baseline)

    def test_freshness_requote_and_cancel_never_reauthorize(self):
        stale = quote_for(self.graph, self.plan.run_id, self.created - 660)
        with self.assertRaisesRegex(Conflict, "stale"):
            prepare(self.graph, stale, approved=1442, run_cap=1442)
        self.assertEqual(self.history(), ([], [], 0))
        self.hold()
        previous = self.history()
        requote = quote_for(self.graph, self.plan.run_id, self.created - 1)
        with self.assertRaisesRegex(Conflict, "bound to another request"):
            prepare(self.graph, requote, approved=1442, run_cap=1442)
        self.graph.cancel(self.plan.run_id)
        self.assertIsNone(self.hold())  # historical lookup only; no release or dispatch permit
        self.assertEqual(self.history(), previous)

    def test_preexisting_execution_receipt_is_not_translated_into_a_second_purchase(self):
        claim = self.graph.claim_next(self.plan.run_id)
        self.graph.record_fixture_dispatch(claim)
        self.graph.accept_fixture(claim, "saved_fixture_operation")

        def saved_attempt():
            with self.graph.tx(False) as cx:
                return [tuple(row) for row in cx.execute(
                    "SELECT * FROM v3_attempts WHERE run_id=?", (self.plan.run_id,))]
        previous = saved_attempt()
        self.graph = open_graph(self.root, "default")
        with self.assertRaisesRegex(Conflict, "pristine"):
            self.hold()
        self.assertEqual(self.history(), ([], [], 0))
        self.assertEqual(saved_attempt(), previous)
        poll = self.graph.claim_next(self.plan.run_id, accepted_kinds=("video",))
        self.assertEqual((poll.attempt_id, poll.receipt), (claim.attempt_id, "saved_fixture_operation"))

    def test_sibling_workspace_cannot_admit_another_workspaces_quote(self):
        child, child_plan = self.new_graph(self.catalog.create("Sibling"))
        with self.assertRaisesRegex(Conflict, "unavailable in this workspace"):
            prepare(child, self.plan, approved=1442, run_cap=1442)
        with self.assertRaisesRegex(Conflict, "immutable"):
            prepare(child, replace(self.plan, run_id=child_plan.run_id), approved=1442, run_cap=1442)
        self.assertEqual(BudgetLedger(child.legacy, child_plan.scope).inspect(), [])
        self.assertEqual(self.history(), ([], [], 0))

    def test_two_independent_workspace_processes_compete_for_last_shared_balance(self):
        ws = self.catalog.create("Other")
        child, second = self.new_graph(ws)
        self.graph.legacy.reserve_topic_suggestion(DAILY_CAP - 1442)
        ctx = multiprocessing.get_context("spawn")
        processes = [ctx.Process(target=contender, args=(self.root, graph.scope.workspace_id,
                         plan.run_id, self.created, self.gate)) for graph, plan in
                     ((self.graph, self.plan), (child, second))]
        try:
            for p in processes:
                p.start()
            for name in ("default", ws):
                wait_for(self.gate / (name + ".ready"))
            (self.gate / "go").touch()
            for p in processes:
                p.join(25)
                self.assertEqual(p.exitcode, 0)
        finally:
            for p in processes:
                if p.is_alive():
                    p.kill()
                    p.join(5)
        results = [(self.gate / (name + ".result")).read_text() for name in ("default", ws)]
        self.assertCountEqual(results, ["prepared", "Not authorized: this step exceeds the UTC day spending limit."])
        for graph, plan, result in zip((self.graph, child), (self.plan, second), results):
            ledger = BudgetLedger(graph.legacy, plan.scope)
            self.assertEqual([entry["ceiling"] for entry in ledger.inspect()],
                             [721, 721] if result == "prepared" else [])
