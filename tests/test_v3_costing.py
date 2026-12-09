from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import localcontext
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import time
import unittest

from cutline.db import Conflict, Store
from cutline.workspaces import Workspaces
from cutline.v3.costing import BudgetLedger, CATEGORIES, Charge, Quote, Tariff


def quote(*, scope="owner/default", run="v3-run-1", amount=12_000_000, now=None):
    now = int(time.time()) if now is None else now
    return Quote(scope, run, "revision-1", "a"*64, "fixture-tariffs-1",
                 (Charge("clip-1", "video", Tariff("example-video", "v1", "seconds", amount,
                         evidence_ref="fixture:deliberate-example"), 1, 1, 1),),
                 tuple((x, "No operation in this explicitly bounded test request")
                       for x in sorted(CATEGORIES - {"video"})), now, now+600)


def reserve(ledger, value, attempt="attempt-1", cap=3000):
    return ledger.reserve(value, attempt_id=attempt, approved_cents=value.ceiling_cents,
                          run_cap_cents=cap, credential_version="fixture-pin-1", provider_model="fixture-model-1")


class QuoteTests(unittest.TestCase):
    def test_unaligned_minimum_is_rounded_to_a_billable_increment(self):
        tariff = Tariff("unaligned", "v1", "frames", 10000, increment=30,
                        minimum_units=31, evidence_ref="fixture:unaligned-minimum")
        self.assertEqual(tariff.amount(1), 600000)
        self.assertEqual(tariff.amount(61), 900000)

    def test_round_each_purchase_before_summing_not_final_trim(self):
        tariff = Tariff("seconds", "v1", "seconds", 69_504, increment=4,
                        minimum_units=4, evidence_ref="fixture:rounding")
        value = quote(amount=1)
        many = replace(value, charges=tuple(Charge(f"clip-{i}", "video", tariff, 3, 3, 3) for i in range(3)))
        one = replace(value, charges=(Charge("one", "video", tariff, 9, 9, 9),))
        self.assertEqual(many.amount("maximum_quantity"), 834048)
        self.assertEqual(one.amount("maximum_quantity"), 834048)
        short = replace(value, charges=(Charge("trimmed", "video", tariff, 2, 2, 2),))
        self.assertEqual(short.ceiling_cents, 28)
        # Deliberate per-shot minima make a different purchase even at equal final coverage.
        equal = replace(value, charges=(Charge("one-six", "video", tariff, 6, 6, 6),))
        self.assertLess(equal.ceiling_cents, many.ceiling_cents)

    def test_missing_inputs_and_unknown_rates_never_become_zero(self):
        value = quote()
        partial = replace(value, not_applicable=tuple(x for x in value.not_applicable if x[0] != "video_inputs"))
        self.assertFalse(partial.complete)
        self.assertIsNone(partial.ceiling_cents)
        self.assertEqual(partial.missing, ("video_inputs",))
        unknown = replace(value, charges=(Charge("unknown", "video", None, 1, 2, 3),))
        self.assertIsNone(unknown.amount("minimum_quantity"))
        self.assertFalse(unknown.complete)
        bounded = replace(value, charges=(replace(value.charges[0], maximum_quantity=None),))
        self.assertFalse(bounded.complete)

    def test_integer_pricing_ignores_decimal_context(self):
        with localcontext() as ctx:
            ctx.prec = 1
            value = quote(amount=2_700_001)
            self.assertEqual(value.ceiling_cents, 271)
            self.assertEqual(value.public()["maximum_microusd"], 2_700_001)

    def test_digest_binds_request_revision_rate_and_scope(self):
        value = quote()
        for edited in (replace(value, scope="member/default"), replace(value, revision_id="revision-2"),
                       replace(value, request_digest="b"*64), replace(value, registry_revision="v2"),
                       replace(value, charges=(replace(value.charges[0], tariff=replace(value.charges[0].tariff, revision="v2")),))):
            self.assertNotEqual(value.digest, edited.digest)
        self.assertFalse(value.public()["authorizes_dispatch"])

    def test_malformed_bounds_and_ambiguous_exclusions_fail(self):
        with self.assertRaises(ValueError):
            Charge("x", "video", None, 3, 2, 1)
        with self.assertRaises(ValueError):
            Charge("x", "video", None, True, 2, 3)
        with self.assertRaises(ValueError):
            replace(quote(), not_applicable=(("video", "Because a model said so"),))
        with self.assertRaises(ValueError):
            replace(quote(), expires_at=int(time.time())+100000)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name)/"account")
        self.catalog = Workspaces(self.store)
        self.ledger = BudgetLedger(self.store, "owner/default")

    def test_same_intent_reserves_once_and_dispatches_once(self):
        value = quote()
        first = reserve(self.ledger, value)
        second = reserve(self.ledger, value)
        self.assertEqual(first, second)
        self.assertTrue(self.ledger.mark_dispatching("attempt-1"))
        self.assertFalse(self.ledger.mark_dispatching("attempt-1"))
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT sum(ceiling) FROM all_exposure").fetchone()[0], 1200)
        with self.assertRaises(Conflict):
            reserve(self.ledger, replace(value, request_digest="b"*64))

    def test_reopen_preserves_shared_exposure_and_legacy_cannot_bypass(self):
        reserve(self.ledger, quote())
        opened = Store(self.store.root, require_existing=True)
        Workspaces(opened)
        rid = opened.create("A legacy run", "Kore", "live", 3000)
        with opened.tx() as cx:
            cx.execute("UPDATE runs SET state='running' WHERE id=?", (rid,))
        opened.step(rid, "shot", 1, "legacy", 1000)
        with self.assertRaisesRegex(Conflict, "UTC day"):
            opened.dispatch(rid, "shot")

    def test_two_workspaces_race_for_last_budget_one_wins(self):
        child = self.catalog.store(self.catalog.create("Other"))
        ledgers = (self.ledger, BudgetLedger(child, "owner/other"))
        barrier = Barrier(2)
        def race(index):
            barrier.wait(5)
            try:
                reserve(ledgers[index], quote(scope=ledgers[index].scope), attempt=f"attempt-{index}")
                return "reserved"
            except Conflict:
                return "held"
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(race, range(2)))
        self.assertEqual(sorted(outcomes), ["held", "reserved"])

    def test_uncertainty_survives_window_rollover_and_restart(self):
        reserve(self.ledger, quote())
        self.ledger.mark_dispatching("attempt-1")
        self.ledger.record_outcome("attempt-1", state="uncertain")
        with self.store.tx() as cx:
            cx.execute("UPDATE v3_spend_reservations SET created=1")
        restarted = BudgetLedger(Store(self.store.root, require_existing=True), self.ledger.scope)
        self.assertEqual(restarted.inspect("attempt-1")["disposition"], "reserved")
        with self.assertRaisesRegex(Conflict, "UTC day"):
            reserve(restarted, quote(run="new-run"), "attempt-2")
        with self.assertRaisesRegex(Conflict, "cannot be proven"):
            restarted.reconcile("attempt-1", evidence_id="proof-1", kind="proven_not_dispatched",
                                amount_cents=0, actor="owner", reason="Local output is missing",
                                evidence_ref="case:1", expected_version=0)

    def test_late_receipt_preserves_original_operation_and_pin(self):
        reserve(self.ledger, quote())
        self.ledger.mark_dispatching("attempt-1")
        self.ledger.record_outcome("attempt-1", state="uncertain")
        self.ledger.record_outcome("attempt-1", state="accepted", receipt_ref="receipt:original")
        with self.assertRaises(Conflict):
            self.ledger.record_outcome("attempt-1", state="accepted", receipt_ref="receipt:other")
        private = str(self.ledger.inspect())
        self.assertNotIn("fixture-pin", private)
        self.assertNotIn("request_digest", private)

    def reconcile(self, **changes):
        values = dict(evidence_id="evidence-1", kind="confirmed_no_charge", amount_cents=0,
                      actor="owner", reason="Provider confirmed request was not billed",
                      evidence_ref="case:provider-1", expected_version=0)
        values.update(changes)
        return self.ledger.reconcile("attempt-1", **values)

    def test_noncharge_and_repeated_evidence_do_not_double_release(self):
        reserve(self.ledger, quote())
        self.ledger.mark_dispatching("attempt-1")
        self.ledger.record_outcome("attempt-1", state="uncertain")
        first = self.reconcile()
        self.assertEqual(first["state"], "released")
        self.assertEqual(first["ceiling"], 0)
        self.assertEqual(self.reconcile(), first)
        with self.assertRaises(Conflict):
            self.reconcile(evidence_id="evidence-2")
        with self.assertRaises(Conflict):
            self.reconcile(reason="Changed the same evidence to a new explanation")
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_evidence").fetchone()[0], 1)

    def test_stale_concurrent_reconciliation_rejected_and_audit_immutable(self):
        reserve(self.ledger, quote())
        self.reconcile(kind="proven_not_dispatched")
        with self.assertRaisesRegex(Conflict, "changed"):
            self.reconcile(kind="correction", evidence_id="correction-1", amount_cents=100,
                           billing_at=int(time.time()), expected_version=0)
        with self.store.tx() as cx:
            with self.assertRaises(sqlite3.IntegrityError):
                cx.execute("DELETE FROM v3_spend_events")
            with self.assertRaises(sqlite3.IntegrityError):
                cx.execute("UPDATE v3_spend_evidence SET digest='changed'")

    def test_charge_correction_above_authority_holds_all_account_queues(self):
        child = self.catalog.store(self.catalog.create("Other"))
        reserve(self.ledger, quote(amount=1000000))
        self.ledger.mark_dispatching("attempt-1")
        self.reconcile(kind="confirmed_charge", amount_cents=90, billing_at=int(time.time()))
        corrected = self.reconcile(kind="correction", evidence_id="correction-1", amount_cents=110,
                                   billing_at=int(time.time()), expected_version=1)
        self.assertEqual(corrected["ceiling"], 110)
        with self.assertRaisesRegex(Conflict, "discrepancy"):
            reserve(BudgetLedger(child, "owner/other"), quote(scope="owner/other", amount=10000), "new")
        actions = [x["action"] for x in self.ledger.inspect("attempt-1")["audit"]]
        self.assertEqual(actions, ["reserve", "dispatch", "confirmed_charge", "correction"])

    def test_cross_scope_inspection_and_reconciliation_are_denied(self):
        reserve(self.ledger, quote())
        other = BudgetLedger(self.store, "someone-else/default")
        self.assertEqual(other.inspect(), [])
        with self.assertRaises(Conflict):
            other.inspect("attempt-1")
        with self.assertRaises(Conflict):
            reserve(other, quote())
        with self.assertRaises(Conflict):
            other.reconcile("attempt-1", evidence_id="x", kind="confirmed_no_charge", amount_cents=0,
                            actor="other", reason="Untrusted access attempt", evidence_ref="case:x", expected_version=0)

    def test_stale_and_unpriced_quote_never_reserve(self):
        with self.assertRaisesRegex(Conflict, "stale"):
            reserve(self.ledger, quote(now=int(time.time())-1000))
        value = quote()
        with self.assertRaisesRegex(Conflict, "complete"):
            reserve(self.ledger, replace(value, charges=(replace(value.charges[0], tariff=None),)))
        self.assertEqual(self.ledger.inspect(), [])


if __name__ == "__main__":
    unittest.main()
