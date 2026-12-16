"""Operator experiment in a disposable WSGI fixture; never configures a paid provider."""
from dataclasses import replace
import json
import sqlite3
import time
import unittest
from unittest.mock import patch

from cutline.db import Store, Conflict
from cutline.v3.api import API_VERSION, fields
from cutline.v3.costing import BudgetLedger
from cutline.v3 import integration
from cutline.v3.offline_settlement import OfflineSettlement, FixtureEvidence, FixtureObservation
from cutline.server import Studio
from test_v3_costing import quote
import test_v3_routes as routes

class Settlement(unittest.TestCase):
    def setUp(self):
        self.h = routes.V3Routes()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.enterContext(patch("socket.socket", side_effect=AssertionError("No provider traffic")))
        self.attempt = "fixture:operator-case"
        self.path = "/api/v3/offline-settlement/" + self.attempt
        self.ledger = BudgetLedger(self.h.root, "owner/default")
        q = quote(amount=700000)
        self.ledger.reserve(q, attempt_id=self.attempt, approved_cents=70,
                            run_cap_cents=100, credential_version="fixture-secret-pin",
                            provider_model="fixture-motion")
        self.assertTrue(self.ledger.mark_dispatching(self.attempt))
        self.ledger.record_outcome(self.attempt, state="uncertain", receipt_ref="fixture-secret-receipt")
        with self.h.root.tx(False) as cx:
            binding = OfflineSettlement.binding(self.ledger._row(cx, self.attempt))
        a = FixtureEvidence("fixture-evidence", binding, "confirmed_charge", 42, int(time.time()),
                            "Verified synthetic invoice line.")
        self.evidence = (a, replace(a, evidence_id="fixture-hold", kind="continued_hold",
                                    amount_cents=0, billing_at=None, reason="Retain this unresolved operation."),
                         replace(a, evidence_id="fixture-over", kind="correction", amount_cents=81),
                         replace(a, evidence_id="fixture-discrepancy", kind="discrepancy_hold",
                                 amount_cents=0, billing_at=None, reason="Verified duplicate fixture entry.",
                                 observation=FixtureObservation("owner/default","duplicate_receipt","a"*64)))
        normal = integration.api_for

        def api(studio, member, workspace_id, store):
            route = normal(studio, member, workspace_id, store)
            if member is not None or workspace_id != "default":
                return route
            # Test transport adapter only. The supported operator entry is the
            # standalone CLI; do not change the byte-pinned Studio API.
            operator = OfflineSettlement(BudgetLedger(store, route.scope_key),
                actor="fixture-operator", evidence=self.evidence, preview_key=b"x"*32)
            fallback_get, fallback_post = route.get, route.post

            def get(path):
                if path == self.path + "/audit":
                    return {"api_version": API_VERSION, **operator.audit(self.attempt)}
                return fallback_get(path)

            def post(path, data):
                if path == self.path + "/preview":
                    fields(data, {"api_version", "evidence_id"})
                    return 200, {"api_version": API_VERSION,
                                 **operator.preview(self.attempt, data["evidence_id"])}
                if path == self.path + "/commit":
                    fields(data, {"api_version", "evidence_id", "version", "before_digest", "preview_digest"})
                    return 200, {"api_version": API_VERSION, **operator.commit(
                        self.attempt, data["evidence_id"], data["version"],
                        data["before_digest"], data["preview_digest"])}
                return fallback_post(path, data)

            route.get, route.post = get, post
            return route

        self.inject = patch.object(integration, "api_for", side_effect=api)

    def call(self, action, data=None, **kw):
        return self.h.call(self.path + "/" + action,
                           data=None if data is None else {"api_version":API_VERSION, **data}, **kw)

    def preview(self, evidence):
        code, _, p = self.call("preview", {"evidence_id":evidence})
        self.assertEqual(code, 200, p)
        return {k:p[k] for k in ("evidence_id","version","before_digest","preview_digest")}

    def test_authenticated_preview_hold_commit_restart_audit_and_repeat(self):
        self.assertEqual(self.call("audit")[0],404)
        with self.inject:
            self.assertEqual(self.call("audit",headers={"HTTP_AUTHORIZATION":""})[0],401)
            before=self.ledger.inspect(self.attempt)
            a=self.preview("fixture-evidence")
            b=self.preview("fixture-hold")
            self.assertEqual(self.ledger.inspect(self.attempt),before)
            self.assertEqual(self.call("commit",{**b,"actor":"spoof"})[0],400)
            self.assertEqual(self.call("commit",{**b,"preview_digest":"0"*64})[0],409)
            self.assertEqual(self.call("commit",b)[2]["ceiling"],70)
            self.assertEqual(self.call("commit",a)[0],409)
            a=self.preview("fixture-evidence")
            settled=self.call("commit",a)
            self.assertEqual((settled[0],settled[2]["state"],settled[2]["ceiling"]),(200,"settled",42))
            self.h.root=Store(self.h.root.root,require_existing=True)
            self.h.studio=Studio(self.h.root,"local-fixture-password")
            self.assertEqual(self.call("commit",a)[2],settled[2])
            audit=self.call("audit")[2]
            self.assertEqual([e["action"] for e in audit["events"]].count("confirmed_charge"),1)
            self.assertNotIn("fixture-secret",json.dumps(audit))
            self.assertEqual(audit["events"][-1]["actor"],"fixture-operator")
            with self.h.root.tx() as cx, self.assertRaises(sqlite3.IntegrityError):
                cx.execute("DELETE FROM v3_spend_events")

    def test_unknown_evidence_and_wrong_scope_cannot_commit(self):
        with self.inject:
            self.assertEqual(self.call("preview",{"evidence_id":"unknown"})[0],409)
            other=self.h.studio.workspaces.create("Other")
            code,*_=self.call("audit",scope=other,cookie=self.h.studio.workspaces.cookie(other).split(";",1)[0])
            self.assertEqual(code,404)
        self.assertEqual(self.ledger.inspect(self.attempt)["state"],"uncertain")

    def test_evidence_identity_change_before_commit_is_refused(self):
        with self.inject:
            p=self.preview("fixture-evidence")
            a,*tail=self.evidence
            self.evidence=(replace(a,binding=(*a.binding[:-1],"wrong-receipt")),*tail)
            self.assertEqual(self.call("commit",p)[0],409)
            self.assertEqual(self.ledger.inspect(self.attempt)["ceiling"],70)

    def test_competing_release_commits_once_and_restored_copy_keeps_uncertainty(self):
        from concurrent.futures import ThreadPoolExecutor
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as directory:
            backup = Store(Path(directory) / "snapshot")
            with self.h.root.tx(False) as origin:
                with sqlite3.connect(backup.root / "studio.sqlite3") as target:
                    origin.backup(target)
            restored = BudgetLedger(Store(backup.root, require_existing=True), "owner/default")
            with patch("cutline.v3.costing.time.time", return_value=time.time()+40*86400):
                self.assertEqual(restored.inspect(self.attempt)["state"],"uncertain")
                self.assertEqual(restored.inspect(self.attempt)["ceiling"],70)
        a,*tail=self.evidence
        a=replace(a,kind="confirmed_no_charge",amount_cents=0,billing_at=None)
        service=OfflineSettlement(self.ledger, actor="fixture-operator", evidence=(a,*tail),
                                  preview_key=b"x"*32)
        p=service.preview(self.attempt,a.evidence_id)
        def commit(_):
            return service.commit(self.attempt,a.evidence_id,p["version"],p["before_digest"],p["preview_digest"])
        with ThreadPoolExecutor(2) as pool:
            left,right=pool.map(commit,range(2))
        self.assertEqual(left,right)
        self.assertEqual((left["state"],left["ceiling"]),("released",0))
        self.assertEqual(sum(e["action"]=="confirmed_no_charge"
                             for e in self.ledger.inspect(self.attempt)["audit"]),1)

    def test_confirmed_non_dispatch_only_for_prepared_and_later_correction_appends(self):
        a,*tail=self.evidence
        rejected=replace(a,evidence_id="fixture-unsent",kind="proven_not_dispatched",
                         amount_cents=0,billing_at=None,reason="Signed fixture never sent.")
        self.evidence=(a,*tail,rejected)
        with self.inject:
            self.assertEqual(self.call("preview",{"evidence_id":rejected.evidence_id})[0],409)
            self.assertEqual(self.call("commit",self.preview(a.evidence_id))[2]["ceiling"],42)
            corrected=self.call("commit",self.preview("fixture-over"))[2]
            self.assertEqual((corrected["state"],corrected["ceiling"]),("corrected",81))
            audit=self.call("audit")[2]["events"]
            self.assertEqual([e["action"] for e in audit[-2:]],["confirmed_charge","correction"])
            self.assertEqual(audit[-2]["after"]["ceiling"],42)
            self.assertEqual(audit[-1]["before"]["ceiling"],42)
        q=quote(run="not-sent",amount=10000)
        # Use a separate clean fixture account so that the above confirmed
        # overrun has not blocked the proven-unsent setup.
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as directory:
            ledger=BudgetLedger(Store(Path(directory)),"owner/default")
            ledger.reserve(q,attempt_id="fixture:unsent",approved_cents=1,run_cap_cents=5,
                           credential_version="fixture-pin",provider_model="fixture-motion")
            with ledger.store.tx(False) as cx:
                binding=OfflineSettlement.binding(ledger._row(cx,"fixture:unsent"))
            svc=OfflineSettlement(ledger,actor="fixture-operator",
                                  evidence=(replace(rejected,binding=binding),),preview_key=b"x"*32)
            p=svc.preview("fixture:unsent",rejected.evidence_id)
            self.assertEqual(svc.commit("fixture:unsent",rejected.evidence_id,p["version"],p["before_digest"],p["preview_digest"])["state"],
                             "released")

    def test_state_change_without_version_invalidates_preview_and_late_discrepancy_can_pause(self):
        with self.inject:
            before=self.preview("fixture-evidence")
            self.ledger.record_outcome(self.attempt,state="accepted",receipt_ref="fixture-secret-receipt")
            self.assertEqual(self.ledger.inspect(self.attempt)["version"],before["version"])
            self.assertEqual(self.call("commit",before)[0],409)
            current=self.preview("fixture-evidence")
            self.assertEqual(self.call("commit",current)[0],200)
            later=self.preview("fixture-discrepancy")
            self.assertEqual(self.call("commit",later)[0],200)
            self.assertEqual(self.ledger.inspect(self.attempt)["ceiling"],42)

    def test_trusted_snapshot_checkpoint_disallows_recovered_older_attempt(self):
        a,*tail=self.evidence
        self.evidence=(replace(a,minimum_version=1),*tail)
        with self.inject:
            self.assertEqual(self.call("preview",{"evidence_id":a.evidence_id})[0],409)
        self.assertEqual(self.ledger.inspect(self.attempt)["ceiling"],70)

    def test_ledger_event_failure_rolls_back_decision_and_can_retry_exact_preview(self):
        with self.inject:
            p=self.preview("fixture-evidence")
            before=self.ledger.inspect(self.attempt)
            with patch.object(BudgetLedger,"_event",side_effect=Conflict("Fixture audit write failed.")):
                self.assertEqual(self.call("commit",p)[0],409)
            self.assertEqual(self.ledger.inspect(self.attempt),before)
            with self.h.root.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_evidence").fetchone()[0],0)
            self.assertEqual(self.call("commit",p)[0],200)

    def test_runnable_console_accepts_or_declines_fixture_without_provider(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from tools.offline_settlement_fixture import main
        for case, action, status, state in (
            ("confirmed-non-charge","NO",1,None),
            ("confirmed-non-charge","APPLY FIXTURE",0,"released"),
            ("confirmed-charge","APPLY FIXTURE",0,"settled"),
            ("continued-hold","APPLY FIXTURE",0,"uncertain"),
        ):
            with self.subTest(case=case, action=action), patch("sys.argv",["fixture",case]), \
                    patch("builtins.input",return_value=action), redirect_stdout(StringIO()) as out:
                self.assertEqual(main(),status)
            lines=out.getvalue().splitlines()
            self.assertNotIn("fixture-private-receipt",out.getvalue())
            if state is None:
                self.assertTrue(any(x.startswith("Not committed.") for x in lines))
                self.assertFalse(any(x.startswith("Committed:") for x in lines))
            else:
                line=next(x for x in lines if x.startswith("Committed: "))
                self.assertEqual(json.loads(line.split(": ",1)[1])["state"],state)

    def test_discrepancy_pauses_admission_without_rewriting_original_amount(self):
        with self.inject:
            p=self.preview("fixture-discrepancy")
            self.assertEqual(self.call("commit",p)[0],200)
        self.assertEqual(self.ledger.inspect(self.attempt)["ceiling"],70)
        q=quote(run="another",amount=10000)
        with self.assertRaisesRegex(Conflict,"discrepancy"):
            self.ledger.reserve(q,attempt_id="fixture:another",approved_cents=1,run_cap_cents=100,
                credential_version="fixture-pin",provider_model="fixture-motion")

if __name__=="__main__": unittest.main()
