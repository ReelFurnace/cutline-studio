"""Actual suggestion workflow, pinned fake provider and disposable account stores."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import time
import unittest
from unittest.mock import patch

import test_suggestions as fixtures
from cutline.db import Conflict, Store
from cutline.provider_settings import save_settings, TEXT_CEILING
from cutline.providers import ProviderError, Live, DefiniteRejection
from cutline.server import Studio
from cutline.suggestion_spend import SuggestionSpend
from cutline.v3.costing import BudgetLedger, digest
from cutline.v3.offline_settlement import OfflineSettlement, FixtureEvidence, FixtureLateEvidence


class ManagedSuggestion(unittest.TestCase):
    def setUp(self):
        self.h=fixtures.TopicSuggestions()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.enterContext(patch.dict("os.environ", {"CUTLINE_V3_OFFLINE":"1"}))
        self.h.studio = Studio(self.h.root, "owner-fixture-only")
        self.enterContext(patch("socket.socket",side_effect=AssertionError("No network traffic")))
        with self.h.root.tx() as cx:
            save_settings(cx,{"enabled":True,"key":"fixture-managed-not-real"})
            self.pin=cx.execute("SELECT key_version FROM cutline_provider_settings").fetchone()[0]
        self.ledger=BudgetLedger(self.h.root,"owner/default")

    def endpoint(self, provider=None):
        from cutline import suggestions
        target=suggestions.draft
        with patch.object(suggestions,"draft",side_effect=lambda *a,**kw:target(
                *a,**kw,fetch=self.h.fetch,live=provider or self.h.provider)):
            return self.h.req()

    def attempt(self):
        return self.ledger.inspect()[0]["attempt_id"]

    def test_timeout_preserves_legacy_and_new_single_holds_across_rollover_and_reload(self):
        self.h.root.reserve_topic_suggestion(TEXT_CEILING)
        self.h.adapter.gemini.side_effect=ProviderError("fake uncertain")
        self.assertEqual(self.endpoint()[0],503)
        with self.h.root.tx() as cx:
            row=self.ledger._row(cx,self.attempt())
            self.assertEqual((row["state"],row["credential_version"],row["receipt_ref"]),
                             ("uncertain",self.pin,None))
            old=int(time.time())-45*86400
            cx.execute("UPDATE v3_spend_reservations SET created=?",(old,))
            cx.execute("UPDATE account_suggestion_spend SET created=?",(old,))
        restarted=Store(self.h.root.root,require_existing=True)
        self.h.root=restarted
        self.h.studio=Studio(restarted,"owner-fixture-only")
        response=self.h.req("/api/v3/spending",method="GET")
        self.assertEqual(response[0],200,response)
        self.assertEqual(response[1]["attempts"][0]["state"],"uncertain")
        self.assertNotIn(self.pin,json.dumps(response))
        with restarted.tx(False) as cx:
            v=cx.execute("SELECT sum(ceiling) FROM all_exposure WHERE disposition='reserved'").fetchone()[0]
            l=cx.execute("SELECT sum(ceiling) FROM account_suggestion_spend WHERE disposition='reserved'").fetchone()[0]
            self.assertEqual((v,l),(TEXT_CEILING,TEXT_CEILING))
        self.assertEqual(self.endpoint()[0],429)
        self.h.adapter.gemini.assert_called_once()

    def test_exact_response_provenance_and_no_raw_receipt_or_false_invoice_on_real_adapter(self):
        result="fixture-private-google-response-id"
        with patch("cutline.providers.json_body",return_value={"responseId":result,"candidates":[
                {"finishReason":"STOP","content":{"parts":self.h.adapter.gemini.return_value}}]}) as send:
            code,_=self.endpoint(provider=Live)
        self.assertEqual(code,200)
        send.assert_called_once()
        with self.h.root.tx(False) as cx:
            row=self.ledger._row(cx,self.attempt())
        self.assertEqual((row["state"],row["ceiling"],row["billing_at"],row["receipt_ref"]),
                         ("accepted",TEXT_CEILING,None,"gemini-response:"+digest(result)))
        self.assertNotIn("fixture-managed-not-real",row["quote_json"])
        self.assertNotIn("Space",row["quote_json"])
        self.assertNotIn(result,str(self.ledger.inspect(self.attempt())))
        before=row["request_digest"]
        self.assertEqual(len(before),64)

    def test_definite_http_rejection_is_estimated_exposure_not_noncharge(self):
        self.h.adapter.gemini.side_effect=DefiniteRejection("HTTP 429: fake")
        self.assertEqual(self.endpoint()[0],503)
        row=self.ledger.inspect(self.attempt())
        self.assertEqual((row["state"],row["ceiling"],row["billing_at"],row["disposition"]),
                         ("uncertain",TEXT_CEILING,None,"exposure"))

    def test_v3_disabled_at_startup_uses_legacy_account_accounting_despite_environment_change(self):
        with patch.dict("os.environ", {"CUTLINE_V3_OFFLINE":"0"}):
            self.h.studio=Studio(self.h.root,"owner-fixture-only")
        self.assertEqual(self.endpoint()[0],200)
        self.assertEqual(self.ledger.inspect(),[])
        with self.h.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM account_suggestion_spend").fetchone()[0],1)

    def test_real_timeout_post_accepts_exact_typed_late_proof_without_fabricating_receipt(self):
        from cutline import suggestions
        from cutline.provider_settings import resolve_suggestion_request
        def fixture_model(*args,**kwargs):
            key,models,pin=resolve_suggestion_request(*args,**kwargs)
            return key,{**models,"text":"fixture-motion"},pin
        self.h.adapter.gemini.side_effect=ProviderError("fake timeout")
        with patch.object(suggestions,"resolve_suggestion_request",side_effect=fixture_model):
            self.assertEqual(self.endpoint()[0],503)
        attempt=self.attempt()
        with self.h.root.tx(False) as cx:
            row=self.ledger._row(cx,attempt)
        self.assertEqual((row["state"],row["receipt_ref"],row["disposition"]),("uncertain",None,"reserved"))

        exact=FixtureLateEvidence(row["scope"],attempt,row["request_digest"],row["credential_version"],
                                  "confirmed_no_charge",digest("independent redacted non-charge evidence"),
                                  int(time.time())+200)
        def evidence(name,proof,kind="confirmed_no_charge",amount=0):
            return FixtureEvidence(name,OfflineSettlement.binding(row),kind,amount,
                                   int(time.time()) if amount else None,
                                   "Independent fixture evidence bound to the attempt.",late_evidence=proof)
        wrong=evidence("wrong",replace(exact,request_digest="0"*64))
        expired=evidence("expired",replace(exact,expires_at=0))
        unsealed=evidence("unsealed",None)
        first=evidence("verified",exact)
        corrected=replace(exact,kind="correction")
        a=evidence("corrected-a",replace(corrected,digest=digest("supplier line A")),"correction",6)
        b=evidence("corrected-b",replace(corrected,digest=digest("supplier line B")),"correction",7)
        svc=OfflineSettlement(self.ledger,actor="fixture-operator",evidence=(wrong,expired,unsealed,first,a,b),
                              preview_key=b"k"*32)
        for bad in (wrong,expired,unsealed):
            with self.assertRaises(Conflict):
                svc.preview(attempt,bad.evidence_id)
        self.assertEqual(self.ledger.inspect(attempt)["ceiling"],TEXT_CEILING)
        def commit(i):
            return svc.commit(attempt,i["evidence_id"],i["version"],i["before_digest"],i["preview_digest"])
        self.assertEqual(commit(svc.preview(attempt,"verified"))["state"],"released")
        self.assertTrue(svc.audit(attempt)["events"][-1]["evidence"].endswith(":"+exact.digest))
        p=[svc.preview(attempt,item.evidence_id) for item in (a,b)]
        def compete(i):
            try:
                return commit(i)["ceiling"]
            except Conflict:
                return None
        with ThreadPoolExecutor(2) as pool:
            final=list(pool.map(compete,p))
        self.assertEqual(len([i for i in final if i in (6,7)]),1)
        self.assertEqual(final.count(None),1)
        with self.h.root.tx(False) as cx:
            self.assertIsNone(self.ledger._row(cx,attempt)["receipt_ref"])
        self.assertEqual([e["action"] for e in svc.audit(attempt)["events"]].count("correction"),1)
        self.h.adapter.gemini.assert_called_once()

    def test_verified_shared_charge_is_not_the_previous_local_estimate(self):
        spend=SuggestionSpend(self.h.root,"default")
        attempt=spend.reserve(10,model="fixture-motion",pin="fixture-pin",prompt="synthetic",
                              config={},instruction="fixture")
        spend.outcome(True,"fake-invoice-correlated-response")
        with self.h.root.tx(False) as cx:
            binding=OfflineSettlement.binding(self.ledger._row(cx,attempt))
        bill=FixtureEvidence("invoice-fixture",binding,"confirmed_charge",4,int(time.time()),
                             "Verified synthetic invoice total.")
        svc=OfflineSettlement(self.ledger,actor="fixture-operator",evidence=(bill,),preview_key=b"k"*32)
        preview=svc.preview(attempt,bill.evidence_id)
        self.assertEqual(preview["previous_cents"],10)
        result=svc.commit(attempt,bill.evidence_id,preview["version"],preview["before_digest"],
                          preview["preview_digest"])
        self.assertEqual((result["state"],result["ceiling"],result["billing_at"]),("settled",4,bill.billing_at))
        self.h.provider.assert_not_called()

    def test_scope_denial_then_shared_evidence_release_correction_races(self):
        mock=SuggestionSpend(self.h.root,"default")
        a=mock.reserve(10,model="fixture-motion",pin="fixture-pin",prompt="synthetic",
                       config={},instruction="fixture")
        mock.outcome(True,"fake-verified-receipt")
        self.assertEqual(a,self.attempt())
        with self.h.root.tx(False) as cx:
            original=OfflineSettlement.binding(self.ledger._row(cx,a))
        source=FixtureEvidence("receipt-1",original,"confirmed_no_charge",0,None,
                               "Independent synthetic receipt confirms noncharge.")
        corrected=replace(source,evidence_id="receipt-2",kind="correction",amount_cents=6,
                          billing_at=int(time.time()),reason="Independent corrected synthetic invoice.")
        svc=OfflineSettlement(self.ledger,actor="fixture-operator",evidence=(source,corrected),preview_key=b"k"*32)
        other=OfflineSettlement(BudgetLedger(self.h.root,"other/default"),actor="fixture-operator",
                                evidence=(source,),preview_key=b"k"*32)
        with self.assertRaises(Conflict):
            other.preview(a,source.evidence_id)
        with self.assertRaisesRegex(Conflict,"requires verified"):
            self.ledger.reconcile(a,evidence_id="not-verified",kind="confirmed_no_charge",amount_cents=0,
                                  actor="user",reason="A claimed noncharge.",evidence_ref="fake",expected_version=1)
        p=svc.preview(a,source.evidence_id)
        def release(_):
            return svc.commit(a,source.evidence_id,p["version"],p["before_digest"],p["preview_digest"])
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(release,range(2)))
        self.assertEqual(results[0],results[1])
        self.assertEqual(results[0]["ceiling"],0)
        p=svc.preview(a,corrected.evidence_id)
        self.assertEqual(svc.commit(a,corrected.evidence_id,p["version"],p["before_digest"],p["preview_digest"])["ceiling"],6)
        self.assertEqual([x["action"] for x in svc.audit(a)["events"]][-2:],["confirmed_no_charge","correction"])
        self.h.provider.assert_not_called()
