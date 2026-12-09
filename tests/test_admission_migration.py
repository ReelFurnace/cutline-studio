"""Populated migration and interrupted writes retain authoritative capacity."""
from contextlib import contextmanager
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from cryptography.fernet import Fernet

from cutline.admission import AdmissionIndex, AuthorityUnavailable, Ticket, request_digest
from cutline.db import Store
from cutline.provider_settings import save_settings
from cutline.server import Studio
from cutline.workspaces import Workspaces
import test_admission_recovery as recovery


class PopulatedAdmissionMigration(unittest.TestCase):
    configure_sessions=recovery.AdmissionRoutes.configure_sessions
    payload=recovery.AdmissionRoutes.payload
    call=recovery.AdmissionRoutes.call

    def setUp(self):
        temporary=TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path=temporary.name
        environment=patch.dict("os.environ",{"CUTLINE_PUBLIC_SIGNUP":"1","CUTLINE_ENABLE_LIVE":"1",
            "CUTLINE_PUBLIC_ORIGIN":"https://fixture.example.test",
            "CUTLINE_STORAGE_ENCRYPTION_KEY":Fernet.generate_key().decode()},clear=True)
        environment.start();self.addCleanup(environment.stop)
        self.accounts=[letter*32 for letter in "abcd"]
        self.root=Store(self.path)
        Workspaces(self.root)
        # Model the pre-index account catalog: none of these writes can consult
        # an admission authority because that authority does not exist yet.
        with self.root.tx() as cx:
            cx.execute("CREATE TABLE initialized_account_store (id TEXT PRIMARY KEY)")
            cx.executemany("INSERT INTO initialized_account_store VALUES (?)",[(a,) for a in self.accounts])
        self.catalogs={}
        for account in self.accounts:
            store=Store(self.root.root/"members"/account,allow_legacy_key=False)
            self.catalogs[account]=Workspaces(store)
            self.configure_store(store)

    @staticmethod
    def configure_store(store,name="Saved workspace"):
        store.save_workspace({"name":name,"brief":"Offline migration fixture","voice":"Kore","cap":550})
        with store.tx() as cx:
            save_settings(cx,{"enabled":True,"key":"offline-migration-original-key"})

    def old_run(self,account,*,state,step_state=None,child=False):
        catalog=self.catalogs[account]
        wid=catalog.create("Another workspace") if child else "default"
        store=catalog.store(wid)
        if child:
            self.configure_store(store,"Another workspace")
        payload=self.payload(topic="Saved legacy migration run "+str(uuid4()))
        rid=store.create(payload["topic"],payload["voice"],"live",payload["cap"],payload["request_id"],pin_provider=True)
        with store.tx() as cx:
            cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
        if step_state:
            store.step(rid,"shot 1",1,"gemini_omni",24)
            store.dispatch(rid,"shot 1")
            if step_state=="accepted":
                store.transition(rid,"shot 1","accepted",receipt="original-"+rid)
            elif step_state=="uncertain":
                store.transition(rid,"shot 1","uncertain",reason="Response lost before receipt")
            else:
                store.transition(rid,"shot 1",step_state,reason="Historical terminal outcome")
        with store.tx() as cx:
            cx.execute("UPDATE runs SET state=? WHERE id=?",(state,rid))
        return {"account":account,"workspace":wid,"store":store,"id":rid,"payload":payload,
                "active":state in ("queued","running") or step_state in ("accepted","uncertain","dispatching")}

    def start(self):
        self.studio=Studio(Store(self.path,require_existing=True),None)
        self.configure_sessions()
        return self.studio.tenants.admission

    @staticmethod
    def retained(run):
        with run["store"].tx(False) as cx:
            return {"run":tuple(cx.execute("SELECT * FROM runs WHERE id=?",(run["id"],)).fetchone()),
                    "steps":[tuple(r) for r in cx.execute("SELECT * FROM steps WHERE run_id=? ORDER BY name",(run["id"],))],
                    "exposure":[tuple(r) for r in cx.execute("SELECT * FROM all_exposure WHERE run_id=? ORDER BY step",(run["id"],))]}

    def test_populated_legacy_snapshot_preserves_pins_receipts_and_counts(self):
        a,b,c,d=self.accounts
        runs=[self.old_run(a,state="queued"),self.old_run(a,state="running",child=True),
              self.old_run(b,state="review",step_state="done"),
              self.old_run(b,state="hold",step_state="accepted",child=True),
              self.old_run(c,state="hold",step_state="uncertain"),
              self.old_run(c,state="hold",step_state="rejected",child=True)]
        before={r["id"]:self.retained(r) for r in runs}
        self.assertFalse((self.root.root/"admission-authority.id").exists())
        index=self.start()
        index.bootstrap()
        index.bootstrap();index.refresh()
        with self.studio.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT ready FROM admission_authority").fetchone()[0],1)
            self.assertEqual(cx.execute("SELECT count(*) FROM admission_slots").fetchone()[0],6)
            self.assertEqual(cx.execute("SELECT count(*) FROM admission_slots WHERE state='active'").fetchone()[0],4)
            self.assertEqual(cx.execute("SELECT count(*) FROM admission_events WHERE action='initial snapshot'").fetchone()[0],6)
            for run in runs:
                slot=cx.execute("SELECT run_id,state FROM admission_slots WHERE account=? AND workspace=? AND reservation_id=?",
                    (run["account"],run["workspace"],run["payload"]["request_id"])).fetchone()
                self.assertEqual(tuple(slot),(run["id"],"active" if run["active"] else "inactive"))
                outcome=cx.execute("SELECT run_id,digest,status FROM admission_requests WHERE account=? AND workspace=? AND request_id=?",
                    (run["account"],run["workspace"],run["payload"]["request_id"])).fetchone()
                self.assertEqual(tuple(outcome),(run["id"],request_digest(run["payload"]),"admitted"))
        self.assertEqual({r["id"]:self.retained(r) for r in runs},before)
        for run in runs:
            if run["workspace"]=="default":
                status,response=self.call("/api/runs",run["payload"],run["account"])
                self.assertEqual((status,response["id"]),(201,run["id"]),"migration must preserve actual lost-ack replay")
        # Actual hosted admission sees all four retained occupied slots,
        # including the accepted and uncertain work held in old databases.
        with patch("cutline.admission.MAX_HOSTED_PENDING",4):
            self.assertEqual(self.call("/api/runs",self.payload(),d)[0],409)
        with patch("cutline.admission.MAX_HOSTED_PENDING",5):
            self.assertEqual(self.call("/api/runs",self.payload(),d)[0],201)

    def test_incomplete_first_bootstrap_holds_then_recovers_idempotently(self):
        a,b,_,d=self.accounts
        runs=[self.old_run(a,state="queued"),self.old_run(b,state="hold",step_state="accepted")]
        before={r["id"]:self.retained(r) for r in runs}
        missing=runs[1]["store"].db
        backup=missing.with_suffix(".saved")
        missing.rename(backup)
        try:
            index=self.start()
            with self.assertRaisesRegex(AuthorityUnavailable,"every saved workspace"):
                index.bootstrap()
            with self.studio.store.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT ready FROM admission_authority").fetchone()[0],0)
                self.assertEqual(cx.execute("SELECT count(*) FROM admission_slots WHERE state='active'").fetchone()[0],1)
            self.assertEqual(self.call("/api/runs",self.payload(),d)[0],503)
            self.assertFalse(missing.exists(),"bootstrap cannot recreate a missing ledger")
        finally:
            backup.rename(missing)
        index=self.start()
        index.bootstrap();index.bootstrap();index.refresh()
        with self.studio.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT ready FROM admission_authority").fetchone()[0],1)
            self.assertEqual(cx.execute("SELECT count(*) FROM admission_slots WHERE state='active'").fetchone()[0],2)
            self.assertEqual(cx.execute("SELECT count(*) FROM admission_events WHERE action='initial snapshot'").fetchone()[0],2)
        self.assertEqual({r["id"]:self.retained(r) for r in runs},before)

    def test_marker_without_committed_tables_never_becomes_an_empty_index(self):
        marker=self.root.root/"admission-authority.id"
        original=self.root.tx
        @contextmanager
        def interrupted(write=True,**kwargs):
            if write and marker.exists():
                raise OSError("Interrupted after fsynced authority marker")
            with original(write,**kwargs) as cx:
                yield cx
        with patch.object(self.root,"tx",side_effect=interrupted):
            with self.assertRaises(OSError):
                AdmissionIndex(self.root,lambda:())
        self.assertTrue(marker.is_file())
        identity=marker.read_bytes()
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM sqlite_master WHERE name='admission_authority'").fetchone()[0],0)
        with self.assertRaises(AuthorityUnavailable):
            AdmissionIndex(Store(self.path,require_existing=True),lambda:())
        self.assertEqual(marker.read_bytes(),identity)


class AdmissionPersistenceBoundaries(unittest.TestCase):
    setUp=recovery.AdmissionRoutes.setUp
    configure_sessions=recovery.AdmissionRoutes.configure_sessions
    store=recovery.AdmissionRoutes.store
    payload=recovery.AdmissionRoutes.payload
    call=recovery.AdmissionRoutes.call
    restart=recovery.AdmissionRoutes.restart

    def authority_snapshot(self):
        with self.studio.store.tx(False) as cx:
            return {name:[tuple(r) for r in cx.execute("SELECT * FROM "+name+" ORDER BY rowid")]
                    for name in ("admission_slots","admission_requests","admission_events")}

    def test_interruption_after_slot_confirmation_adopts_the_original_run(self):
        payload=self.payload()
        original=Ticket.confirm
        def interrupted(ticket,**kwargs):
            original(ticket,**kwargs)
            raise OSError("Lost process after capacity confirmation")
        with patch.object(Ticket,"confirm",interrupted):
            status,response=self.call("/api/runs",payload)
        self.assertEqual(status,503)
        self.assertFalse(response["admission"]["safe_to_start_new"])
        rid=self.store().list()[0]["id"]
        with self.store().tx(False) as cx:
            original_pin=cx.execute("SELECT provider_key_version FROM runs WHERE id=?",(rid,)).fetchone()[0]
        with self.studio.store.tx(False) as cx:
            self.assertEqual(tuple(cx.execute("SELECT run_id,state FROM admission_slots").fetchone()),(rid,"active"))
            self.assertEqual(cx.execute("SELECT status FROM admission_requests").fetchone()[0],"pending")
        self.restart()
        status,response=self.call("/api/runs",payload)
        self.assertEqual((status,response["id"]),(201,rid))
        self.assertEqual(len(self.store().list()),1)
        with self.store().tx(False) as cx:
            self.assertEqual(cx.execute("SELECT provider_key_version FROM runs WHERE id=?",(rid,)).fetchone()[0],original_pin)
        with self.studio.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM admission_slots").fetchone()[0],1)
            self.assertEqual(cx.execute("SELECT status FROM admission_requests").fetchone()[0],"admitted")

    def test_committed_work_under_terminal_rejection_holds_without_erasing_history(self):
        payload=self.payload(confirmed=False)
        self.assertEqual(self.call("/api/runs",payload)[0],409)
        # Simulate an obsolete writer bypassing the index, never a supported
        # automatic repair. Its contradiction must stop every new admission.
        rid=self.store().create(payload["topic"],payload["voice"],"live",payload["cap"],payload["request_id"])
        before=self.authority_snapshot()
        with self.assertRaisesRegex(AuthorityUnavailable,"rejected admission"):
            self.studio.tenants.admission.refresh()
        self.assertEqual(self.call("/api/runs",self.payload(),self.accounts[1])[0],503)
        self.assertEqual(self.authority_snapshot(),before)
        self.assertEqual(self.store().view(rid)["state"],"queued")

    def test_changed_saved_payload_holds_without_rewriting_original_identity(self):
        payload=self.payload()
        rid=self.call("/api/runs",payload)[1]["id"]
        with self.store().tx() as cx:
            cx.execute("UPDATE runs SET voice='Puck' WHERE id=?",(rid,))
        before=self.authority_snapshot()
        with self.assertRaisesRegex(AuthorityUnavailable,"Submission identity"):
            self.studio.tenants.admission.refresh()
        self.restart()
        self.assertEqual(self.call("/api/runs",self.payload(),self.accounts[1])[0],503)
        self.assertEqual(self.authority_snapshot(),before)
        self.assertEqual(self.store().view(rid)["voice"],"Puck","mismatch diagnosis must not rewrite saved work")


if __name__=="__main__":
    unittest.main()
