from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.v3.costing import BudgetLedger
from cutline.v3.execution import TrustedScope
from cutline.workspaces import Workspaces
from tools import v3_planner_canary_fixture as fixture


class PlannerCanaryFixture(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Store(Path(root.name) / "account")
        Workspaces(self.store)
        self.ledger = BudgetLedger(self.store, "owner/default")
        _, _, self.raw = fixture._fixture()
        quote = fixture._quote(self.raw)
        self.consent = fixture.FixtureConsent(quote.request_digest, quote.digest, quote.ceiling_cents)
        for target in ("socket.socket", "socket.getaddrinfo"):
            stop = patch(target, side_effect=AssertionError("This fixture cannot make network calls"))
            stop.start()
            self.addCleanup(stop.stop)

    def prepare(self, **changed):
        args = dict(raw=self.raw, terms=fixture.TERMS, consent=self.consent, now=fixture.TEST_TIME)
        return fixture._prepare_fixture(self.ledger, **{**args, **changed})

    def cli(self, *argv):
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(fixture.main(argv), 0)
        report = json.loads(out.getvalue())
        self.assertTrue(report["offline_only"])
        self.assertFalse(report["dispatch_authorized"])
        self.assertIsNone(report["executable_quote_cents"])
        self.assertIsNone(report["provider_wire_sha256"])
        self.assertEqual(report["provider_requests"], 0)
        return report

    def test_default_entry_reports_required_evidence_without_opening_database(self):
        with patch.object(fixture, "Store", side_effect=AssertionError("Default mode cannot write")):
            report = self.cli()
        self.assertNotIn("exercise", report)
        self.assertEqual(report["combined_output_fixture_bound"], 2048)
        self.assertCountEqual(
            [report[k] for k in ("corpus_case_sha256", "source_evidence_sha256", "local_envelope_sha256")],
            fixture.FROZEN_HASHES)

    def test_changed_custody_refuses_exercise(self):
        with patch.object(fixture, "EVIDENCE", ()), patch.object(fixture, "Store") as unopened:
            with self.assertRaisesRegex(ValueError, "custody mismatch"):
                fixture.main(["--exercise-fixture", "accepted"])
            unopened.assert_not_called()

    def test_missing_account_or_stale_project_pin_and_tariff_fail_closed(self):
        for terms in (None,
                      replace(fixture.TERMS, scope=TrustedScope("different", "default")),
                      replace(fixture.TERMS, provider_project="other"),
                      replace(fixture.TERMS, credential_pin="other"),
                      replace(fixture.TERMS, tariff_revision="other")):
            with self.subTest(terms=terms):
                self.assertEqual(self.prepare(terms=terms), "fixture_account_pin_or_tariff_mismatch")
        self.assertEqual(self.ledger.inspect(), [])

    def test_expiry_request_and_consent_variations_are_never_reserved(self):
        for change, reason in (
            ({"now": fixture.TERMS.expires_at}, "fixture_terms_expired"),
            ({"raw": self.raw + b" "}, "request_mismatch"),
            ({"consent": None}, "fixture_consent_mismatch"),
            ({"consent": replace(self.consent, approved_cents=True)}, "fixture_consent_mismatch"),
            ({"consent": replace(self.consent, approved_cents=2)}, "fixture_consent_mismatch"),
            ({"consent": replace(self.consent, request_sha256="f"*64)}, "fixture_consent_mismatch"),
            ({"consent": replace(self.consent, quote_sha256="f"*64)}, "fixture_consent_mismatch"),
        ):
            with self.subTest(change=change):
                self.assertEqual(self.prepare(**change), reason)
        self.assertEqual(self.ledger.inspect(), [])

    def test_concurrent_claim_one_winner_then_restart_does_not_retry(self):
        self.assertEqual(self.prepare(), "prepared")
        barrier = Barrier(2)
        def claim():
            ledger = BudgetLedger(Store(self.store.root, require_existing=True), self.ledger.scope)
            barrier.wait(5)
            return ledger.mark_dispatching(fixture.ATTEMPT)
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.submit(claim), pool.submit(claim)
            self.assertEqual(sorted((a.result(timeout=7), b.result(timeout=7))), [False, True])
        self.assertFalse(self.ledger.mark_dispatching(fixture.ATTEMPT))
        self.assertEqual(self.ledger.inspect(fixture.ATTEMPT)["disposition"], "reserved")
        with self.assertRaisesRegex(Conflict, "cannot be proven unsent"):
            self.ledger.reconcile(fixture.ATTEMPT, evidence_id="not-proof", kind="proven_not_dispatched",
                                  amount_cents=0, actor="fixture", reason="Missing response is not evidence",
                                  evidence_ref="fixture:nothing", expected_version=0)

    def test_actual_entry_lost_receipt_holds_exposure(self):
        result = self.cli("--exercise-fixture", "uncertain")["exercise"]
        self.assertEqual(result["fixture_audit"], ["reserve", "dispatch", "uncertain"])
        self.assertEqual(result["fixture_reserved_cents"], 1)
        self.assertFalse(result["claim_after_restart"])
        self.assertEqual(result["synthetic_claim_count"], 1)

    def test_actual_entry_accepted_receipt_does_not_settle_exposure(self):
        result = self.cli("--exercise-fixture", "accepted")["exercise"]
        self.assertEqual(result["fixture_audit"], ["reserve", "dispatch", "accepted"])
        self.assertEqual(result["fixture_disposition"], "reserved")
        self.assertFalse(result["claim_after_restart"])

    def test_incorrect_existing_ledger_scope_refused(self):
        alien = BudgetLedger(self.store, "owner/other")
        self.assertEqual(fixture._prepare_fixture(alien, raw=self.raw, terms=fixture.TERMS,
                         consent=self.consent, now=fixture.TEST_TIME), "fixture_account_pin_or_tariff_mismatch")
        self.assertEqual(alien.inspect(), [])
