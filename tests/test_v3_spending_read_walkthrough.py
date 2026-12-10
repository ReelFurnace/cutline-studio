"""Offline #78 walkthrough: observe a synthetic ledger through the existing WSGI GET.

The HTTP response is scoped but contains operational IDs. Only the small
fixture summary below is intended for a redacted walkthrough; it is not an API.
"""
import json
import time
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.costing import BudgetLedger
from cutline.v3.execution import TrustedScope
from cutline.v3.provider_adapters import ProviderJournal
from cutline.v3.store import V3Store
import test_public_accounts as accounts
import test_v3_costing as costing
import test_v3_routes as routes


PATH = "/api/v3/spending"
TABLES = ("v3_spend_reservations", "v3_spend_events", "v3_spend_evidence",
          "v3_spend_holds", "v3_attempts", "v3_events", "v3_provider_attempts",
          "v3_provider_events")
PUBLIC_ROW = {"attempt_id", "run_id", "revision_id", "state", "authorized_cents",
              "ceiling", "disposition", "created", "billing_at", "version"}
EXPECTED = {"unit":"USD cents", "attempts":3, "prepared_reserved":30,
            "uncertain_reserved":20, "corrected_exposure":12, "total_exposure":62}


def census(store):
    # Compare values as well as counts, so an UPDATE is observable.
    with store.tx(False) as cx:
        return {name: [tuple(row) for row in cx.execute("SELECT * FROM " + name + " ORDER BY rowid")]
                for name in TABLES}


def redacted_fixture_summary(response):
    # Deliberately handles only our three seeded states. Do not treat unknown
    # states as free or expose original IDs, timestamps, credentials or audit.
    categories = {("prepared","reserved"):"prepared_reserved",
                  ("uncertain","reserved"):"uncertain_reserved",
                  ("corrected","exposure"):"corrected_exposure"}
    totals = dict.fromkeys(categories.values(), 0)
    for item in response["attempts"]:
        totals[categories[item["state"], item["disposition"]]] += item["ceiling"]
    return {"unit":"USD cents", "attempts":len(response["attempts"]),
            **totals, "total_exposure":sum(totals.values())}


def seed(store, scope):
    ledger = BudgetLedger(store, scope)
    for attempt, maximum in (("prepared-local",30), ("uncertain-local",20), ("amended-local",15)):
        costing.reserve(ledger, costing.quote(scope=scope, run="fixture-read-run",
                        amount=maximum*10000), attempt=attempt)
    # All transitions are local SQLite fixture setup. No provider transport.
    if not ledger.mark_dispatching("uncertain-local"):
        raise AssertionError("Synthetic uncertainty requires one first dispatch intent")
    ledger.record_outcome("uncertain-local", state="uncertain")
    if not ledger.mark_dispatching("amended-local"):
        raise AssertionError("Synthetic correction requires one first dispatch intent")
    ledger.record_outcome("amended-local", state="accepted", receipt_ref="fixture:original-receipt")
    for version, (kind, amount) in enumerate((("confirmed_charge",15), ("correction",12))):
        ledger.reconcile("amended-local", kind=kind, evidence_id=f"fake-evidence-{version}",
            amount_cents=amount, actor="fixture-private-reviewer",
            reason="Synthetic correction walkthrough only", evidence_ref=f"fixture:billing-{version}",
            billing_at=int(time.time()), expected_version=version)


class SpendingReadWalkthrough(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket",side_effect=AssertionError("No network in spending fixture")))

    def test_repeat_and_reopen_preserve_every_row_and_redact_only_the_walkthrough(self):
        h=routes.V3Routes()
        self.addCleanup(h.doCleanups)
        h.setUp()
        scope="owner/default"
        # Initialize schemas separately: this test proves no financial or
        # attempt mutations from GET, not that first access creates no schema.
        ProviderJournal(V3Store(h.root, TrustedScope("owner","default")), BudgetLedger(h.root,scope))
        sibling=h.studio.workspaces.create("Synthetic sibling")
        sibling_store=h.studio.workspaces.store(sibling)
        sibling_scope="owner/"+sibling
        ProviderJournal(V3Store(sibling_store,TrustedScope("owner",sibling)),
                        BudgetLedger(sibling_store,sibling_scope))
        seed(h.root,scope)
        before,other_before=census(h.root),census(sibling_store)
        self.assertEqual([len(before[t]) for t in TABLES],[3,9,2,0,0,0,0,0])
        first=None
        for read in range(3):
            if read==2:
                h.root=Store(h.root.root,require_existing=True)
                h.studio=Studio(h.root,"local-fixture-password")
            code,headers,body=h.call(PATH)
            self.assertEqual(code,200)
            self.assertEqual(headers["Cache-Control"],"private, no-store")
            self.assertEqual(headers["X-Cutline-Review-Scope"],scope)
            self.assertEqual(set(body),{"api_version","attempts"})
            self.assertEqual(body["api_version"],API_VERSION)
            self.assertTrue(all(set(row)==PUBLIC_ROW for row in body["attempts"]))
            self.assertEqual({row["attempt_id"] for row in body["attempts"]},
                             {"prepared-local","uncertain-local","amended-local"})
            self.assertEqual(redacted_fixture_summary(body),EXPECTED)
            if first is None:
                first=body
            else:
                self.assertEqual(body,first)
            self.assertEqual(census(h.root),before)
        amended=next(r for r in first["attempts"] if r["state"]=="corrected")
        self.assertEqual((amended["authorized_cents"],amended["ceiling"],amended["version"]),(15,12,2))
        for secret in ("fixture:original-receipt","fixture-private-reviewer","Synthetic correction",
                       "fixture:billing-","fake-evidence-","fixture-pin-1","fixture-model-1"):
            self.assertNotIn(secret,json.dumps(first))
        summary=json.dumps(redacted_fixture_summary(first))
        for key in ("prepared-local","uncertain-local","amended-local","fixture-read-run","revision-1"):
            self.assertNotIn(key,summary)
        cookie=h.studio.workspaces.cookie(sibling).split(";",1)[0]
        self.assertEqual(h.call(PATH,scope=sibling,cookie=cookie)[2],{"api_version":API_VERSION,"attempts":[]})
        self.assertEqual(h.call(PATH,scope="default",cookie=cookie)[0],409)
        self.assertEqual(h.call(PATH,headers={"HTTP_AUTHORIZATION":""})[0],401)
        self.assertEqual(census(h.root),before)
        self.assertEqual(census(sibling_store),other_before)

    def test_separately_authenticated_member_cannot_read_the_other_members_fixture(self):
        h=accounts.PublicAccountsTests()
        self.addCleanup(h.doCleanups)
        h.setUp()  # existing disposable fake Google login; no wire requests
        self.enterContext(patch.dict("os.environ",{"CUTLINE_V3_OFFLINE":"1","CUTLINE_ENABLE_LIVE":"0",
                                                   "CUTLINE_PUBLIC_LIVE":"0"}))
        h.studio=Studio(h.root,"not-a-public-login")
        alice,bob=h.login("spending-reader-alice"),h.login("spending-reader-bob")
        a,b=(h.settings(cookie)["workspace_scope"] for cookie in (alice,bob))
        catalog=h.studio.tenants.workspaces(h.studio.accounts.member(alice))
        ledger=BudgetLedger(catalog.store("default"),a)
        costing.reserve(ledger,costing.quote(scope=a,amount=70_000),attempt="alice-only-attempt")
        self.assertEqual(h.call(PATH,cookie=alice,scope=a)[0],200)
        self.assertEqual(h.call(PATH,cookie=alice,scope=a)[2]["attempts"][0]["attempt_id"],"alice-only-attempt")
        code,_,body=h.call(PATH,cookie=bob,scope=b)
        self.assertEqual((code,body),(200,{"api_version":API_VERSION,"attempts":[]}))
        for expected,(code,_,denied) in ((409,h.call(PATH,cookie=bob,scope=a)),
                                        (401,h.call(PATH,cookie="",scope=a))):
            self.assertEqual(code,expected)
            self.assertNotIn("attempts",denied)
            self.assertNotIn("alice-only-attempt",json.dumps(denied))
