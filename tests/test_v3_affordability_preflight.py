"""Offline #77 acceptance proposal; NOT the production admission coordinator.

All prices/models/receipts are synthetic. The test-only orchestration exercises
existing quote/ledger primitives, not the worker or provider dispatch boundary.
"""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock

from cutline.db import Conflict, Store
from cutline.v3.costing import BudgetLedger, CATEGORIES, Charge, Quote, Tariff, digest
from cutline.workspaces import Workspaces


REGISTRY = "synthetic-affordability-45s-v1"
EVIDENCE = "fixture:synthetic-not-provider-pricing"
CENTS = 10_000  # micro-USD per cent
VIDEO = Tariff("synthetic-video", "v1", "milliseconds", 8 * CENTS,
               units_per_price=1000, increment=1000, evidence_ref=EVIDENCE)
PLANNING = Tariff("synthetic-planning", "v1", "bounded-request", 10 * CENTS,
                  evidence_ref=EVIDENCE)
NARRATION = Tariff("synthetic-narration", "v1", "bounded-request", 60 * CENTS,
                   evidence_ref=EVIDENCE)


def _fixed(item, category, tariff, quantity):
    return Charge(item, category, tariff, quantity, quantity, quantity)


def _quote(charges, *, revision="revision-1", now=None):
    now = int(time.time()) if now is None else now
    used = {charge.category for charge in charges}
    return Quote(
        "owner/default", "synthetic-run", revision,
        digest({"revision": revision, "items": [
            (c.item_id, c.category, c.maximum_quantity) for c in charges]}),
        REGISTRY, tuple(charges),
        tuple((category, "No new purchase in this synthetic remaining plan; "
               "prior exposure stays in the ledger.")
              for category in sorted(CATEGORIES - used)), now, now + 600,
    )


def _plan(*, durations=(7500,) * 6, include_prerequisites=True,
          revision="revision-1", now=None):
    charges = []
    if include_prerequisites:
        charges.extend((_fixed("planning", "planning", PLANNING, 1),
                        _fixed("narration", "narration", NARRATION, 1)))
    charges.extend(_fixed(f"shot-{i}", "video", VIDEO, duration)
                   for i, duration in enumerate(durations, 1))
    return _quote(charges, revision=revision, now=now)


def _fake_preflight_and_dispatch(ledger, plan, cap, callback, *, stop_after=None):
    """Test policy proposal: check ALL remaining costs before ANY prerequisite.

    Uses the real account/run exposure check and per-request reservations. This
    is sequential fixture orchestration, not race-safe whole-plan admission:
    the lock is released between preflight and per-purchase reservation. It
    must not be imported into production or mistaken for #77 implementation.
    stop_after simulates reaching the measured-narration boundary, not retry.
    """
    if not plan.complete or plan.ceiling_cents is None:
        raise Conflict("Synthetic preflight: required pricing is unknown.")
    with ledger.store._budget_guard(), ledger.store.tx() as cx:
        ledger.store.check_budget(cx, plan.run_id, cap, plan.ceiling_cents)
    for index, charge in enumerate(plan.charges):
        if stop_after is not None and index >= stop_after:
            break
        purchase = _quote((charge,), revision=plan.revision_id, now=plan.created_at)
        attempt = f"{plan.revision_id}:{charge.item_id}"
        ledger.reserve(purchase, attempt_id=attempt,
                       approved_cents=purchase.ceiling_cents, run_cap_cents=cap,
                       credential_version="synthetic-pin-v1", provider_model="synthetic-only")
        if ledger.mark_dispatching(attempt):
            callback(charge.item_id)
            ledger.record_outcome(attempt, state="accepted",
                                  receipt_ref=f"fixture:{attempt}")


class AffordabilityPreflightFixtureTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / "account")
        Workspaces(self.store)
        self.ledger = BudgetLedger(self.store, "owner/default")
        self.callback = Mock(name="fake_provider_no_network")
        # Observe attempted reservations as well as committed rows.
        self.ledger.reserve = Mock(wraps=self.ledger.reserve)

    def exposure(self):
        with self.store.tx(False) as cx:
            return cx.execute("SELECT coalesce(sum(ceiling),0) FROM all_exposure").fetchone()[0]

    def assert_no_purchases(self):
        self.callback.assert_not_called()
        self.ledger.reserve.assert_not_called()
        self.assertEqual(self.ledger.inspect(), [])
        self.assertEqual(self.exposure(), 0)

    def test_retained_430_lower_bound_is_not_the_454_executable_quote(self):
        plan = _plan()
        self.assertEqual(sum(c.maximum_quantity for c in plan.charges
                             if c.category == "video"), 45_000)
        generic_lower_bound = VIDEO.amount(45_000) + 70 * CENTS
        self.assertEqual(generic_lower_bound, 430 * CENTS)
        self.assertEqual([VIDEO.amount(7500) // CENTS] * 6, [64] * 6)
        self.assertEqual(plan.amount("maximum_quantity"), 454 * CENTS)
        # Even the executable quote's minimum rounds each purchased request.
        # Do not expose the old aggregate shortcut as Quote.lower_bound.
        self.assertEqual(plan.public()["lower_bound_microusd"], 454 * CENTS)
        self.assertEqual(plan.ceiling_cents, 454)
        self.assertEqual(plan.registry_revision, REGISTRY)
        self.assertFalse(plan.public()["authorizes_dispatch"])

    def test_430_authorization_stops_before_narration_or_any_reservation(self):
        with self.assertRaisesRegex(Conflict, "run spending limit"):
            _fake_preflight_and_dispatch(self.ledger, _plan(), 430, self.callback)
        self.assert_no_purchases()

    def test_one_cent_short_still_stops_before_prerequisites(self):
        with self.assertRaisesRegex(Conflict, "run spending limit"):
            _fake_preflight_and_dispatch(self.ledger, _plan(), 453, self.callback)
        self.assert_no_purchases()

    def test_exact_454_permits_only_the_synthetic_complete_plan(self):
        _fake_preflight_and_dispatch(self.ledger, _plan(), 454, self.callback)
        self.assertEqual([call.args[0] for call in self.callback.call_args_list],
                         ["planning", "narration"] + [f"shot-{i}" for i in range(1, 7)])
        self.assertEqual(self.ledger.reserve.call_count, 8)
        self.assertEqual(self.exposure(), 454)
        entries = self.ledger.inspect()
        self.assertEqual({row["attempt_id"]: row["ceiling"] for row in entries},
                         {"revision-1:planning": 10, "revision-1:narration": 60,
                          **{f"revision-1:shot-{i}": 64 for i in range(1, 7)}})
        self.assertTrue(all(row["state"] == "accepted" for row in entries))

    def test_changed_measured_timing_requotes_without_erasing_prior_exposure(self):
        plan = _plan()
        saved_artifacts = {}
        self.callback.side_effect = lambda item: saved_artifacts.setdefault(item, f"synthetic-{item}".encode())
        _fake_preflight_and_dispatch(self.ledger, plan, 454, self.callback, stop_after=2)
        self.assertEqual(set(saved_artifacts), {"planning", "narration"})
        # Synthetic confirmed planning charge, plus unresolved narration exposure.
        self.ledger.reconcile(
            "revision-1:planning", evidence_id="fixture-planning-charge",
            kind="confirmed_charge", amount_cents=10, actor="fixture-operator",
            reason="Synthetic receipt confirms the planning charge",
            evidence_ref="fixture:planning-receipt", billing_at=int(time.time()),
            expected_version=0,
        )
        before = [self.ledger.inspect(row["attempt_id"]) for row in self.ledger.inspect()]
        saved_copy = saved_artifacts.copy()
        remaining = _plan(durations=(8100,) * 6, include_prerequisites=False,
                          revision="revision-2", now=plan.created_at)
        self.assertNotEqual(plan.request_digest, remaining.request_digest)
        self.assertNotEqual(plan.digest, remaining.digest)
        self.assertEqual(remaining.ceiling_cents, 432)  # Six 9-second purchases.
        self.assertEqual(self.exposure(), 70)
        self.assertEqual(70 + remaining.ceiling_cents - 454, 48)
        self.callback.reset_mock()
        self.ledger.reserve.reset_mock()
        with self.assertRaisesRegex(Conflict, "run spending limit"):
            _fake_preflight_and_dispatch(self.ledger, remaining, 454, self.callback)
        self.callback.assert_not_called()
        self.ledger.reserve.assert_not_called()
        self.assertEqual(self.exposure(), 70)
        self.assertEqual([self.ledger.inspect(row["attempt_id"]) for row in self.ledger.inspect()], before)
        self.assertEqual(saved_artifacts, saved_copy)
        self.assertEqual({r["state"] for r in self.ledger.inspect()}, {"settled", "accepted"})

    def test_unknown_required_tariffs_stop_before_prerequisites(self):
        plan = _plan()
        for index in (0, 1, 2):  # Planning, narration, or a future video request.
            with self.subTest(category=plan.charges[index].category):
                charges = list(plan.charges)
                charges[index] = replace(charges[index], tariff=None)
                unknown = replace(plan, charges=tuple(charges))
                self.assertFalse(unknown.complete)
                with self.assertRaisesRegex(Conflict, "pricing is unknown"):
                    _fake_preflight_and_dispatch(self.ledger, unknown, 454, self.callback)
                self.assert_no_purchases()

    def test_unknown_required_input_price_and_unbounded_usage_fail_closed(self):
        plan = _plan()
        required_input = Charge("required-input", "video_inputs", None, 1, 1, 1)
        unknown_input = replace(
            plan, charges=plan.charges + (required_input,),
            not_applicable=tuple(pair for pair in plan.not_applicable if pair[0] != "video_inputs"),
        )
        unbounded = replace(plan, charges=plan.charges[:-1] +
                            (replace(plan.charges[-1], maximum_quantity=None),))
        for candidate in (unknown_input, unbounded):
            with self.subTest(missing=candidate.missing):
                self.assertIsNone(candidate.ceiling_cents)
                with self.assertRaisesRegex(Conflict, "pricing is unknown"):
                    _fake_preflight_and_dispatch(self.ledger, candidate, 454, self.callback)
                self.assert_no_purchases()


if __name__ == "__main__":
    unittest.main()
