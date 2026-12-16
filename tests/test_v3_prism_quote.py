"""Public price evidence cannot create or reauthorize a Director purchase."""
from dataclasses import replace
from decimal import Decimal
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from cutline.db import Conflict
from cutline.v3.costing import BudgetLedger, CATEGORIES, DIRECTOR_NAMESPACE
from cutline.v3.director import ModelRequest
from cutline.v3.director_attempt import DirectorApproval
from cutline.v3.execution import canonical
from cutline.v3.provider_adapters import INTERACTIONS, TransportRequest
from cutline.v3.provider_http import HTTPTransportError, request_fingerprint
from tools import v3_prism_projection as prism
from tools import v3_prism_quote as prices
from test_v3_director_execution import BridgeFixture
import test_v3_prism_projection as projection


class PublicPricingTests(unittest.TestCase):
    def test_both_standard_periods_use_official_fixture_and_single_output_allowance(self):
        path = Path(__file__).resolve().parents[1] / "docs/v3/provider-capabilities-2026-12-09.json"
        evidence = json.loads(path.read_bytes())["pricing"]
        self.assertEqual((evidence["service_tier"], evidence["currency"], evidence["unit"]),
                         ("Standard", "USD", "per_1000000_tokens"))
        self.assertEqual(evidence["effective_boundary_timezone"], "not_established")
        with patch("socket.socket", side_effect=AssertionError("No sockets")), \
                patch("sqlite3.connect", side_effect=AssertionError("No database")):
            report = prices.preview()
        self.assertEqual((report["case"], report["model"], report["body_bytes"], report["request_count_limit"]),
                         ("science_prism_30", "gemini-3.8-flash", 17_676, 1))
        self.assertEqual(report["body_sha256"], "481909f1014f99777453314738b09f0a4a9bf3589856a0f4ff2e0395f3839b4a")
        self.assertEqual(set(report["outside_this_request"]), CATEGORIES - {"planning"})
        periods = report["scenarios"]
        rows = [r for r in evidence["rates"] if r["model"] == report["model"]]
        self.assertEqual([p["conditional_token_subtotal_microusd"] for p in periods], [817_152, 1_634_304])
        for period, row in zip(periods, rows, strict=True):
            direction, date = period["publication_window"].split(":")
            self.assertEqual(date, row["effective_" + direction])
            self.assertEqual(period["input_tokens_upper"], 1_048_576)
            self.assertEqual(period["output_and_thinking_tokens_upper"], 8_192)
            for lane, n in (("input", 1_048_576), ("output_including_thinking", 8_192)):
                self.assertEqual(period[lane + "_microusd_per_million"], Decimal(row[lane])*1_000_000)
                self.assertEqual(period[lane + "_microusd"], Decimal(row[lane])*n)
        for name in ("estimated", "invoice_ceiling", "available_budget", "provider_hard_cap", "authorized", "settled"):
            self.assertIsNone(report[name + "_cents"])
        self.assertIs(report["dispatch_authorized"], False)
        self.assertEqual(report["provider_requests"], 0)

    def test_changed_first_projection_requires_fresh_review(self):
        with patch.object(prism, "OUTPUT_LIMIT", 2048), self.assertRaises(ValueError):
            prices.preview()


class SavedReviewTests(BridgeFixture, unittest.TestCase):
    def setUp(self):
        projection.PrismProjectionTests.setUp(self)  # no sockets; disposable authenticated account
        self.enterContext(patch("cutline.provider_settings._decrypt", side_effect=AssertionError("No keys")))
        context = self.post("/api/v3/director/contexts", {"request_id": "source", "sources": self.sources})
        payload = self.payload(context=context, responses=[canonical(self.control)])
        self.job = self.post("/api/v3/director/jobs", payload)["job_id"]
        self.saved = self.service.view(self.job, include_evidence=True)["attempts"][0]
        raw = prism.body_bytes(ModelRequest(**self.saved["intent"]["request"]))
        self.request = TransportRequest("POST", INTERACTIONS, prism.HEADERS, raw.decode(), "version-test",
                                        "project-test", 10, 524288)

    def assert_unspent(self):
        with self.legacy.tx(False) as cx:
            for table in ("v3_spend_reservations", "v3_spend_events", "all_exposure", "v3_runs", "budget_records"):
                self.assertEqual(cx.execute("SELECT count(*) FROM " + table).fetchone()[0], 0, table)

    def test_exact_intent_incomplete_for_approval_and_direct_ledger_even_with_room(self):
        quotes = prices.review(self.service, self.job, self.request)
        self.assertNotEqual(quotes[0].digest, quotes[1].digest)
        ledger = BudgetLedger(self.legacy, "owner/default")
        for quote, period in zip(quotes, prices.preview()["scenarios"], strict=True):
            self.assertEqual(quote.request_digest, request_fingerprint(self.request, self.store.scope))
            self.assertEqual(quote.revision_id, self.saved["intent_sha256"])
            self.assertEqual(quote.run_id, DIRECTOR_NAMESPACE + self.job)
            self.assertEqual(quote.registry_revision, "public-standard:" + period["publication_window"])
            inputs, output, unknown = quote.charges
            self.assertEqual([c.maximum_quantity for c in (inputs, output)], [1_048_576, 8_192])
            subtotal = sum(c.tariff.amount(c.maximum_quantity) for c in (inputs, output))
            self.assertEqual(subtotal, period["conditional_token_subtotal_microusd"])
            self.assertEqual((unknown.item_id, unknown.tariff), ("unverified-account-terms", None))
            self.assertFalse(quote.complete)
            self.assertEqual(quote.missing, ("planning",))
            for field in ("minimum_quantity", "expected_quantity", "maximum_quantity"):
                self.assertIsNone(quote.amount(field))
            self.assertIsNone(quote.ceiling_cents)
            self.assertFalse(quote.public()["authorizes_dispatch"])
            for amount in ((subtotal + 9999) // 10000, 1_000_000):
                with self.assertRaises(ValueError):
                    DirectorApproval("a"*40, "b"*40, "c"*64, "d"*64, amount, quote)
                with self.assertRaises(Conflict):
                    ledger.reserve(quote, attempt_id="generic", approved_cents=amount, run_cap_cents=amount,
                                   credential_version="version-test", provider_model=prism.MODEL)
        self.assert_unspent()

    def test_changed_identity_cannot_reuse_the_same_review_digest(self):
        baseline = prices.review(self.service, self.job, self.request)[0]
        for change in ({"credential_version": "other"}, {"provider_account_id": "other"},
                       {"timeout_seconds": 9}, {"maximum_bytes": 524287}):
            other = prices.review(self.service, self.job, replace(self.request, **change))[0]
            self.assertNotEqual(baseline.request_digest, other.request_digest)
            self.assertNotEqual(baseline.digest, other.digest)
            self.assertFalse(other.complete)
        self.assert_unspent()

    def test_mutated_post_is_not_quoted(self):
        for change in ({"body_json": self.request.body_json + " "}, {"allow_redirects": True},
                       {"maximum_bytes": None}, {"maximum_bytes": 524289}, {"method": "GET"}, {"url": INTERACTIONS + "/other"},
                       {"headers": (("Api-Revision", "2099-01-01"), *prism.HEADERS[1:])}):
            with self.subTest(change=list(change)), self.assertRaises((Conflict, HTTPTransportError)):
                prices.review(self.service, self.job, replace(self.request, **change))
        self.assert_unspent()
