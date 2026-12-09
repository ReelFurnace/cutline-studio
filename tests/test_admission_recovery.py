"""Real WSGI Create routes exercise the capacity/tombstone saga offline."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

from cryptography.fernet import Fernet

from cutline.admission import AuthorityUnavailable
from cutline.db import Store
from cutline.provider_settings import save_settings
from cutline.server import Studio


class AdmissionRoutes(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=tmp.name
        environment=patch.dict("os.environ",{"CUTLINE_PUBLIC_SIGNUP":"1","CUTLINE_ENABLE_LIVE":"1",
            "CUTLINE_PUBLIC_ORIGIN":"https://fixture.example.test","CUTLINE_STORAGE_ENCRYPTION_KEY":Fernet.generate_key().decode()},clear=True)
        environment.start();self.addCleanup(environment.stop)
        self.accounts=["a"*32,"b"*32,"c"*32]
        self.studio=Studio(Store(self.path),None)
        self.configure_sessions()
        for account in self.accounts:
            store=self.studio.tenants.workspaces(account).store("default")
            store.save_workspace({"name":"Test","brief":"Physics for everyone","voice":"Kore","cap":550})
            with store.tx() as cx:
                save_settings(cx,{"enabled":True,"key":"offline-not-a-real-provider-key"})

    def configure_sessions(self):
        # Existing Google-session tests cover authentication. These fixtures
        # inject only a verified member identity, never a provider response.
        self.studio.accounts.authenticated=lambda cookie:False
        self.studio.accounts.member=lambda cookie:cookie if cookie in self.accounts else None
        self.studio.accounts.members=lambda:tuple(self.accounts)
        self.studio.tenants.members=self.studio.accounts.members

    def store(self,account=None):
        return self.studio.tenants.workspaces(account or self.accounts[0]).store("default")

    def payload(self,**changes):
        return {"topic":"How the planets move","voice":"Kore","mode":"live","cap":550,
                "confirmed":True,"request_id":str(uuid4()),**changes}

    def call(self,path,payload=None,account=None):
        account=account or self.accounts[0]
        raw=json.dumps(payload or {}).encode();status=[]
        body=b"".join(self.studio({"PATH_INFO":path,"REQUEST_METHOD":"GET" if payload is None else "POST",
            "HTTP_COOKIE":account,"HTTP_ORIGIN":"https://fixture.example.test",
            "HTTP_X_CUTLINE_WORKSPACE":account+"/default","HTTP_X_CUTLINE_INTENT":"studio",
            "CONTENT_TYPE":"application/json","CONTENT_LENGTH":str(len(raw)),"wsgi.input":BytesIO(raw)},
            lambda s,h:status.append(s)))
        return int(status[0].split()[0]),json.loads(body)

    def restart(self):
        self.studio=Studio(Store(self.path,require_existing=True),None)
        self.configure_sessions()

    def test_terminal_409_and_400_fence_late_requests_and_allow_new_id(self):
        denied=self.payload(confirmed=False)
        status,outcome=self.call("/api/runs",denied)
        self.assertEqual(status,409)
        self.assertEqual(outcome["admission"]["status"],"rejected")
        self.assertTrue(outcome["admission"]["safe_to_start_new"])
        corrected={**denied,"confirmed":True}
        self.assertEqual(self.call("/api/runs",corrected)[0],409)
        self.restart()
        self.assertEqual(self.call("/api/runs",denied)[0],409)
        invalid=self.payload(cap=True)
        status,outcome=self.call("/api/runs",invalid)
        self.assertEqual(status,400)
        self.assertTrue(outcome["admission"]["safe_to_start_new"])
        accepted=self.payload()
        self.assertEqual(self.call("/api/runs",accepted)[0],201)
        self.assertEqual(len(self.store().list()),1)
        with self.studio.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM admission_requests WHERE status='rejected'").fetchone()[0],2)

    def test_lost_success_and_concurrent_same_id_converge(self):
        payload=self.payload()
        with ThreadPoolExecutor(max_workers=6) as workers:
            replies=list(workers.map(lambda _:self.call("/api/runs",payload),range(12)))
        self.assertEqual({code for code,_ in replies},{201})
        self.assertEqual(len({body["id"] for _,body in replies}),1)
        self.assertEqual(len(self.store().list()),1)
        self.restart()
        recovered=self.call("/api/runs",payload)
        self.assertEqual(recovered[1]["id"],replies[0][1]["id"])
        self.assertEqual(self.call("/api/submissions/"+payload["request_id"])[1]["id"],recovered[1]["id"])
        self.assertEqual(self.call("/api/runs",{**payload,"voice":"Puck"})[0],409)

    def test_lookup_unknown_while_first_writer_is_in_flight_never_fences_it(self):
        payload=self.payload();entered=threading.Event();release=threading.Event()
        original=self.store().create
        def delayed(*args,**kwargs):
            entered.set();self.assertTrue(release.wait(3));return original(*args,**kwargs)
        with patch.object(self.store(),"create",side_effect=delayed),ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(self.call,"/api/runs",payload)
            self.assertTrue(entered.wait(3))
            code,unknown=self.call("/api/submissions/"+payload["request_id"])
            self.assertEqual(code,200)
            self.assertEqual(unknown["admission"]["status"],"unknown")
            self.assertFalse(unknown["admission"]["safe_to_start_new"])
            release.set()
            self.assertEqual(first.result(timeout=3)[0],201)
        self.assertEqual(len(self.store().list()),1)

    def test_crash_before_commit_releases_only_after_fenced_snapshot(self):
        payload=self.payload()
        with patch.object(self.store(),"create",side_effect=OSError("simulated process loss")):
            code,unknown=self.call("/api/runs",payload)
        self.assertEqual(code,503)
        self.assertFalse(unknown["admission"]["safe_to_start_new"])
        self.restart()
        code,rejected=self.call("/api/runs",payload)
        self.assertEqual(code,409)
        self.assertTrue(rejected["admission"]["safe_to_start_new"])
        self.assertEqual(self.call("/api/runs",self.payload())[0],201)
        with self.studio.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM admission_slots WHERE state='pending'").fetchone()[0],0)

    def test_crash_after_local_commit_adopts_original_without_second_run(self):
        payload=self.payload();original=self.store().create
        def interrupted(*args,**kwargs):
            original(*args,**kwargs)
            raise OSError("lost commit acknowledgement")
        with patch.object(self.store(),"create",side_effect=interrupted):
            self.assertEqual(self.call("/api/runs",payload)[0],503)
        run=self.store().list()[0]["id"]
        self.restart()
        self.assertEqual(self.call("/api/runs",payload)[1]["id"],run)
        self.assertEqual(len(self.store().list()),1)

    def test_missing_tenant_retains_capacity_but_healthy_account_can_admit(self):
        with patch("cutline.admission.MAX_HOSTED_PENDING",2):
            a=self.call("/api/runs",self.payload())[1]["id"]
            missing=self.store().db
            backup=missing.with_suffix(".saved")
            missing.rename(backup)
            self.assertEqual(self.call("/api/runs",self.payload())[0],503)
            self.assertEqual(self.call("/api/runs",self.payload(),self.accounts[1])[0],201)
            self.assertEqual(self.call("/api/runs",self.payload(),self.accounts[2])[0],409)
            with self.studio.store.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT state FROM admission_slots WHERE run_id=?",(a,)).fetchone()[0],"active")
            self.restart()
            self.assertEqual(self.call("/api/runs",self.payload(),self.accounts[2])[0],409)
            backup.rename(missing)

    def test_concurrent_accounts_reserve_exact_ceiling(self):
        with patch("cutline.admission.MAX_HOSTED_PENDING",1),ThreadPoolExecutor(max_workers=3) as pool:
            replies=list(pool.map(lambda member:self.call("/api/runs",self.payload(),member)[0],self.accounts))
        self.assertEqual(sorted(replies),[201,409,409])

    def test_cross_account_same_request_id_has_no_shared_result(self):
        payload=self.payload()
        first=self.call("/api/runs",payload)[1]
        unknown=self.call("/api/submissions/"+payload["request_id"],account=self.accounts[1])[1]
        self.assertIsNone(unknown["id"])
        self.assertEqual(unknown["admission"]["status"],"unknown")
        second=self.call("/api/runs",payload,self.accounts[1])[1]
        self.assertNotEqual(first["id"],second["id"])

    def test_missing_index_is_not_recreated_as_empty(self):
        self.call("/api/runs",self.payload())
        with self.studio.store.tx() as cx:
            cx.execute("DROP TABLE admission_slots")
        self.assertEqual(self.call("/api/runs",self.payload(),self.accounts[1])[0],503)
        with self.assertRaises(AuthorityUnavailable):
            self.restart()


if __name__=="__main__":
    unittest.main()
