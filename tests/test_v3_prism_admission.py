"""No Gemini, credentials, actual consent, customer ledger or real transport."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import json
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from cutline.db import Conflict
from cutline.v3.costing import QuoteInvalidated
from tools import v3_prism_admission as admission


# Each alternative has the same rounded price. The signed source can actually
# replace the offer while the numeric expiry and wire bytes remain unchanged.
REPLACEMENTS = (
    {"tariff": "fictional-2"},
    {"input_micros": 1_000_002},
    {"project": "fixture-project-2"},
    {"credential": "fixture-key-version-2"},
    {"revision": "fixture-revision-2"},
)


class PrismAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("No sockets")))

    def lab(self):
        lab = admission.Lab()
        self.addCleanup(lab.tmp.cleanup)
        return lab

    def reserved(self):
        lab = self.lab()
        lab.install_fiction()
        quote = lab.offer()
        self.assertEqual(quote.amount("maximum_quantity"), 1_064_963)
        self.assertEqual(quote.ceiling_cents, 107)
        consent = lab.consent(quote, 107)
        lab.reserve(consent)
        return lab, consent

    def empty(self, lab):
        self.assertEqual(lab.callbacks, 0)
        self.assertEqual(lab.ledger.inspect(), [])
        with lab.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_events").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM all_exposure").fetchone()[0], 0)

    def held(self, lab, state, callbacks):
        row = lab.ledger.inspect(admission.ATTEMPT)
        self.assertEqual((row["state"], row["disposition"], row["ceiling"]), (state, "reserved", 107))
        events = ["reserve"] if state == "prepared" else ["reserve", "dispatch", "uncertain"]
        self.assertEqual([e["action"] for e in row["audit"]], events)
        self.assertEqual(lab.callbacks, callbacks)
        with lab.store.tx(False) as cx:
            self.assertEqual(tuple(cx.execute("SELECT count(*),sum(ceiling) FROM all_exposure").fetchone()), (1, 107))

    def test_public_arithmetic_even_with_mock_consent_is_not_an_account_ceiling(self):
        lab = self.lab()
        quote = lab.offer()
        self.assertTrue(quote.complete)
        self.assertLess(int(time.time()), quote.expires_at)
        self.assertEqual(quote.amount("maximum_quantity"), 817_152)
        self.assertEqual(quote.ceiling_cents, 82)
        with self.assertRaisesRegex(Conflict, "Public prices"):
            lab.reserve(lab.consent(quote, 82))
        self.empty(lab)
        lab.install_fiction()
        with self.assertRaises(QuoteInvalidated):
            lab.reserve(lab.consent(quote, 82))
        self.empty(lab)

    def test_authenticated_approval_and_terms_do_not_override_the_cap_or_allow_substitution(self):
        lab = self.lab()
        lab.install_fiction()
        quote = lab.offer()
        approval = lab.consent(quote, 107)
        for invalid in (replace(approval, cap=108), replace(approval, signature=b"not-approved"),
                        replace(approval, quote=replace(quote, request_digest="c"*64)),
                        lab.consent(quote, 106), lab.consent(replace(quote, scope="owner/other"), 107)):
            with self.assertRaises(Conflict):
                lab.reserve(invalid)
            self.empty(lab)
        lab.source = replace(lab.source[0], credential="other"), lab.source[1]
        with self.assertRaisesRegex(Conflict, "Unauthenticated fixture terms"):
            lab.reserve(approval)
        self.empty(lab)

    def test_signed_but_incomplete_project_or_non_fixture_tariff_is_rejected(self):
        for change in ({"project": ""}, {"tariff": admission.DOCUMENT}, {"input_micros": 0}):
            with self.subTest(change=change):
                lab = self.lab()
                lab.install_fiction(**change)
                with self.assertRaises(QuoteInvalidated):
                    lab.offer()
                self.empty(lab)

    def test_wire_requires_literal_body_and_headers_not_just_model_or_estimate(self):
        lab = self.lab()
        lab.install_fiction()
        consent = lab.consent(lab.offer(), 107)
        with patch.object(admission.projection, "HEADERS", (("Api-Revision", "2099-01-01"),)):
            with self.assertRaises(QuoteInvalidated):
                lab.reserve(consent)
        with patch.object(admission.projection, "OUTPUT_LIMIT", 2048):
            with self.assertRaises(QuoteInvalidated):
                lab.reserve(consent)
        self.empty(lab)

    def test_removal_between_initial_check_and_ledger_transaction_cannot_reserve(self):
        lab = self.lab()
        lab.install_fiction()
        consent = lab.consent(lab.offer(), 107)
        reserve = lab.ledger.reserve

        def withdraw_then_reserve(*args, **kwargs):
            lab.source = None
            return reserve(*args, **kwargs)

        with patch.object(lab.ledger, "reserve", withdraw_then_reserve):
            with self.assertRaisesRegex(Conflict, "Public prices"):
                lab.reserve(consent)
        lab.reopen()
        self.empty(lab)

    def test_change_after_tentative_insert_rolls_back_hold_and_event(self):
        lab = self.lab()
        lab.install_fiction()
        consent = lab.consent(lab.offer(), 107)
        original = admission.BudgetLedger._insert_reservation

        def revoke_after_insert(ledger, cx, *args):
            row = original(ledger, cx, *args)
            self.assertEqual(cx.execute("SELECT count(*) FROM all_exposure").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_events").fetchone()[0], 1)
            cx.execute("DELETE FROM fixture_source")
            return row

        with patch.object(admission.BudgetLedger, "_insert_reservation", revoke_after_insert):
            with self.assertRaisesRegex(Conflict, "Public prices"):
                lab.reserve(consent)
        lab.reopen()
        self.empty(lab)

    def test_changed_signed_terms_before_claim_latch_without_intent_or_callback(self):
        for change in REPLACEMENTS:
            with self.subTest(change=change):
                lab, approval = self.reserved()
                original = lab.source
                lab.install_fiction(**change)
                self.assertEqual(lab.offer().ceiling_cents, 107)
                self.assertNotEqual(lab.offer().digest, approval.quote.digest)
                self.assertEqual(lab.simulate(approval), "refused")
                lab.source = original
                lab.reopen()
                self.assertEqual(lab.simulate(approval), "refused")
                self.held(lab, "prepared", 0)

    def test_changed_terms_at_final_boundary_hold_even_without_a_callback(self):
        for change in REPLACEMENTS:
            with self.subTest(change=change):
                lab, approval = self.reserved()
                original = lab.source
                claim = lab._claim

                def replace_after_commit(value):
                    won = claim(value)
                    self.assertEqual(lab.ledger.inspect(admission.ATTEMPT)["state"], "dispatching")
                    lab.install_fiction(**change)
                    return won

                with patch.object(lab, "_claim", replace_after_commit):
                    self.assertEqual(lab.simulate(approval), "withheld_after_intent")
                lab.source = original
                lab.reopen()
                self.assertEqual(lab.simulate(approval), "refused")
                self.held(lab, "uncertain", 0)

    def test_changed_attempt_after_commit_is_held_no_correction_or_replay(self):
        lab, approval = self.reserved()
        claim = lab._claim

        def correction(value):
            won = claim(value)
            lab.request = replace(lab.request, attempt=2)
            return won

        with patch.object(lab, "_claim", correction):
            self.assertEqual(lab.simulate(approval), "withheld_after_intent")
        lab.reopen()
        self.assertEqual(lab.simulate(approval), "refused")
        self.held(lab, "uncertain", 0)

    def test_expiry_cannot_be_undone_by_rewinding_the_clock(self):
        lab, approval = self.reserved()
        with patch("time.time", return_value=approval.quote.expires_at):
            self.assertEqual(lab.simulate(approval), "refused")
        lab.reopen()
        self.assertEqual(lab.simulate(approval), "refused")
        self.held(lab, "prepared", 0)

    def test_transient_account_refusal_rolls_back_without_tombstoning_still_valid_terms(self):
        lab, approval = self.reserved()
        with patch.object(lab.store, "check_account_budget", side_effect=Conflict("Account headroom")):
            with self.assertRaisesRegex(Conflict, "headroom"):
                lab.simulate(approval)
        self.held(lab, "prepared", 0)
        self.assertEqual(lab.simulate(approval), "synthetic_timeout")
        self.held(lab, "uncertain", 1)

    def test_fresh_interpreter_cannot_reclaim_the_uncertain_attempt(self):
        lab, approval = self.reserved()
        self.assertEqual(lab.simulate(approval), "synthetic_timeout")
        # Independent ledger only, no signer or fabricated transport in the child.
        program = """
from pathlib import Path
import sys
from cutline.db import Store
from cutline.workspaces import Workspaces
from cutline.v3.costing import BudgetLedger
from tools.v3_prism_admission import ATTEMPT, SCOPE
store = Store(Path(sys.argv[1]), require_existing=True)
Workspaces(store)
ledger = BudgetLedger(store, SCOPE)
row = ledger.inspect(ATTEMPT)
print(row["state"], row["ceiling"], ledger.mark_dispatching(ATTEMPT))
"""
        result = subprocess.run([sys.executable, "-B", "-c", program, str(lab.store.root)],
                                check=True, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.stdout.strip(), "uncertain 107 False")
        self.held(lab, "uncertain", 1)

    def test_only_one_winner_gets_exact_wire_and_lost_ack_never_repeats(self):
        lab, approval = self.reserved()
        timeout = lab._timeout

        def inspect_timeout(body):
            self.assertEqual(lab.ledger.inspect(admission.ATTEMPT)["state"], "dispatching")
            self.assertEqual(len(body), 17_676)
            self.assertEqual(sha256(body).hexdigest(),
                             "481909f1014f99777453314738b09f0a4a9bf3589856a0f4ff2e0395f3839b4a")
            self.assertEqual(json.loads(body)["generation_config"]["max_output_tokens"], 8192)
            timeout(body)

        with patch.object(lab, "_timeout", inspect_timeout), ThreadPoolExecutor(2) as workers:
            results = list(workers.map(lab.simulate, (approval, approval)))
        self.assertCountEqual(results, ["refused", "synthetic_timeout"])
        lab.reopen()
        self.assertEqual(lab.reserve(approval)["state"], "uncertain")
        self.assertEqual(lab.simulate(approval), "refused")
        self.held(lab, "uncertain", 1)
