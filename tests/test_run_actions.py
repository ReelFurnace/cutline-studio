"""Per-run controls and actual Engine recovery never borrow a new credential."""
import json
import sqlite3
import unittest
from unittest.mock import patch

from cutline import media
from cutline.db import SCRIPT_JSON_FAILURE,SCRIPT_TOKEN_LIMIT
from cutline.engine import Engine
from cutline.provider_settings import save_settings
from cutline.providers import VIDEO_MODEL,VIDEO_PROVIDER
import test_admission_recovery as recovery


class RunActions(unittest.TestCase):
    setUp=recovery.AdmissionRoutes.setUp
    configure_sessions=recovery.AdmissionRoutes.configure_sessions
    store=recovery.AdmissionRoutes.store
    payload=recovery.AdmissionRoutes.payload
    call=recovery.AdmissionRoutes.call
    restart=recovery.AdmissionRoutes.restart

    def make_run(self,*,accepted=True,later_done=False):
        status,body=self.call("/api/runs",self.payload())
        self.assertEqual(status,201,body)
        rid=body["id"];store=self.store();folder=store.root/rid
        folder.mkdir();(folder/"preflight.mp4").write_bytes(b"local preflight fixture")
        manifest=[{"beat":i,"frames":90,"seconds":3,"text":text,"prompt":prompt,
                   "model":VIDEO_MODEL,"ceiling":24} for i,(text,prompt) in enumerate(media.FIXTURE,1)]
        with store.tx() as cx:
            cx.execute("UPDATE runs SET state='running',manifest=? WHERE id=?",(json.dumps(manifest),rid))
            pin=cx.execute("SELECT provider_key_version FROM runs WHERE id=?",(rid,)).fetchone()[0]
        stages=[("script",0,"script.json","gemini",10)]
        stages.extend((f"narration {i}",i,f"voice-{i}.wav","gemini",10) for i in range(1,5))
        stages.extend((f"shot {i}",10+i,f"shot-{i}.mp4",VIDEO_PROVIDER,24) for i in range(1,5))
        for name,ordinal,filename,provider,ceiling in stages:
            store.step(rid,name,ordinal,provider,ceiling)
            if name.startswith("shot ") and not later_done and name!="shot 1":
                continue
            store.dispatch(rid,name)
            if name=="shot 1" and accepted:
                store.transition(rid,name,"accepted",receipt="original-operation-123")
                continue
            (folder/filename).write_text(json.dumps(media.FIXTURE) if name=="script" else "offline saved output")
            store.transition(rid,name,"done",artifact=filename)
        store.hold(rid,"Accepted operation still processing" if accepted else "Local export interrupted")
        return rid,pin

    def resume(self,rid):
        code,view=self.call("/api/runs/"+rid)
        self.assertEqual(code,200)
        permission=view["actions"]["resume"]
        code,body=self.call("/api/runs/"+rid+"/resume",{"intent":permission["kind"],"revision":permission["revision"]})
        return permission,code,body

    def remove_current_key(self):
        with self.store().tx() as cx:
            save_settings(cx,{"enabled":False,"remove":True})

    def test_removed_current_key_preserves_original_poll_and_stops_before_purchase(self):
        rid,pin=self.make_run()
        self.remove_current_key()
        self.assertFalse(self.call("/api/runs")[1]["live"])
        permission,code,body=self.resume(rid)
        self.assertEqual((permission["kind"],code),("poll",200),body)
        calls=[]
        class SavedOperation:
            enabled=True
            def poll(self,receipt):
                calls.append(("poll",receipt));return {"status":"completed"}
            def download(self,path,result):
                path.write_bytes(b"original accepted output")
            def submit(self,shot):
                raise AssertionError("recovery dispatched a second paid operation")
        def original_adapter(*,key,models):
            calls.append(("credential",key));return SavedOperation()
        with patch("cutline.engine.Live",side_effect=original_adapter),patch("cutline.media.checked_clip"),patch("cutline.engine.shutil.which",return_value="fixture"):
            engine=Engine(self.store(),poll_delay=0)
            for _ in range(4):
                if self.store().view(rid)["state"]!="queued":
                    break
                self.assertTrue(engine.tick())
        self.assertIn(("credential","offline-not-a-real-provider-key"),calls)
        self.assertEqual(calls.count(("poll","original-operation-123")),1)
        view=self.store().view(rid)
        self.assertEqual(view["state"],"hold")
        self.assertIn("before a new paid step",view["public_error"])
        with self.store().tx(False) as cx:
            self.assertEqual(cx.execute("SELECT provider_key_version FROM runs WHERE id=?",(rid,)).fetchone()[0],pin)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records WHERE run_id=? AND step='shot 2'",(rid,)).fetchone()[0],0)

    def test_missing_original_pin_never_uses_new_saved_key(self):
        rid,pin=self.make_run()
        with self.store().tx() as cx:
            save_settings(cx,{"enabled":True,"key":"new-key-that-must-never-be-borrowed"})
            cx.execute("DELETE FROM cutline_provider_versions WHERE id=?",(pin,))
        permission,code,_=self.resume(rid)
        self.assertFalse(permission["eligible"])
        self.assertEqual(permission["reason_code"],"ORIGINAL_PIN_UNAVAILABLE")
        self.assertEqual(code,409)
        self.assertEqual(self.store().view(rid)["state"],"hold")

    def test_global_pause_allows_original_receipt_check_but_no_dispatch(self):
        rid,_=self.make_run()
        with patch.dict("os.environ",{"CUTLINE_ENABLE_LIVE":"0"}):
            permission,code,_=self.resume(rid)
            self.assertEqual((permission["kind"],code),("poll",200))
            with self.store().tx() as cx:
                cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
            with self.assertRaisesRegex(Exception,"before a new paid step"):
                self.store().dispatch(rid,"shot 2")
            with self.assertRaisesRegex(sqlite3.IntegrityError,"cannot dispatch"):
                with self.store().tx() as cx:
                    cx.execute("UPDATE steps SET state='dispatching' WHERE run_id=? AND name='shot 2'",(rid,))
            with self.assertRaisesRegex(sqlite3.IntegrityError,"cannot reserve"):
                with self.store().tx() as cx:
                    cx.execute("INSERT INTO budget_records(run_id,step,ceiling,disposition) VALUES (?,'shot 2',24,'reserved')",(rid,))

    def test_local_rebuild_needs_no_key_and_no_enabled_provider(self):
        rid,pin=self.make_run(accepted=False,later_done=True)
        self.remove_current_key()
        with self.store().tx() as cx:
            cx.execute("DELETE FROM cutline_provider_versions WHERE id=?",(pin,))
        with patch.dict("os.environ",{"CUTLINE_ENABLE_LIVE":"0"}):
            permission,code,_=self.resume(rid)
            self.assertEqual((permission["kind"],code),("local",200))
            with patch("cutline.engine.Live",side_effect=AssertionError("local rebuild requested a provider")),patch("cutline.media.checked_clip"),patch("cutline.media.verify"),patch("cutline.engine.shutil.which",return_value="fixture"),patch("cutline.media.render",side_effect=lambda path,*_:path.write_bytes(b"rebuilt export")):
                self.assertTrue(Engine(self.store(),allow_live=False).tick())
        self.assertEqual(self.store().view(rid)["state"],"review")

    def test_action_revision_fences_poll_button_from_becoming_paid_continue(self):
        rid,_=self.make_run()
        view=self.call("/api/runs/"+rid)[1]
        old=view["actions"]["resume"]
        path=self.store().root/rid/"shot-1.mp4";path.write_bytes(b"accepted output")
        self.store().transition(rid,"shot 1","done",artifact="shot-1.mp4")
        status,_=self.call("/api/runs/"+rid+"/resume",{"intent":old["kind"],"revision":old["revision"]})
        self.assertEqual(status,409)
        self.assertEqual(self.store().view(rid)["state"],"hold")

    def test_paid_replacement_requires_current_quote_confirmation_and_original_pin(self):
        rid=self.call("/api/runs",self.payload())[1]["id"]
        store=self.store()
        with store.tx() as cx:
            cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
        store.step(rid,"script",0,"gemini",10);store.dispatch(rid,"script")
        store.transition(rid,"script","rejected",reason=SCRIPT_JSON_FAILURE);store.hold(rid,SCRIPT_JSON_FAILURE)
        replacement=self.call("/api/runs/"+rid)[1]["actions"]["replace"]
        quote=replacement["quote"]
        self.assertTrue(replacement["eligible"])
        self.assertEqual(self.call("/api/runs/"+rid+"/replace",{"ceiling":10,"confirmed":True})[0],409)
        self.assertEqual(self.call("/api/runs/"+rid+"/replace",{**quote,"confirmed":False})[0],409)
        with store.tx() as cx:
            cx.execute("UPDATE steps SET reason=? WHERE run_id=? AND name='script'",(SCRIPT_TOKEN_LIMIT,rid))
        self.assertEqual(self.call("/api/runs/"+rid+"/replace",{**quote,"confirmed":True})[0],409)
        quote=self.call("/api/runs/"+rid)[1]["actions"]["replace"]["quote"]
        self.assertEqual(self.call("/api/runs/"+rid+"/replace",{**quote,"confirmed":True})[0],200)
        self.assertEqual(store.view(rid)["exposure"],10)
        self.assertEqual(self.call("/api/runs/"+rid+"/replace",{**quote,"confirmed":True})[0],409)

    def test_another_account_cannot_inspect_or_recover_run(self):
        rid,_=self.make_run()
        self.assertEqual(self.call("/api/runs/"+rid,account=self.accounts[1])[0],404)
        self.assertEqual(self.call("/api/runs/"+rid+"/resume",{},self.accounts[1])[0],404)
        self.assertEqual(self.call("/api/runs/"+rid+"/replace",{"confirmed":True},self.accounts[1])[0],404)


if __name__=="__main__":
    unittest.main()
