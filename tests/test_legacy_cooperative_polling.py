"""Actual Engine/Supervisor scheduling with only injected provider responses."""
import base64
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from cutline import media, providers
from cutline.db import Conflict, Store
from cutline.engine import Engine
from cutline.legacy_polling import RecoveryCursor, StageDeferred, resume_window
from cutline.v3.api import API_VERSION
from cutline.v3.integration import WorkspaceWorker, api_for
from cutline.worker_supervisor import Supervisor
from tools.v3_render_fixture import fixture_manifest
import test_admission_recovery as admission_tests
import test_run_actions as action_tests

RECEIPT="original-operation-123"
URI="https://generativelanguage.googleapis.com/v1beta/files/original-video"
BYTES=b"offline media bytes belonging to original operation"


class Clock:
    def __init__(self): self.now=1000.0
    def time(self): return self.now
    def advance(self,seconds): self.now+=seconds


def result(status="in_progress",**video):
    value={"id":RECEIPT,"status":status}
    if video:
        value["steps"]=[{"type":"model_output","content":[{"type":"video","mime_type":"video/mp4",**video}]}]
    return value


class Crash(BaseException):
    pass


class CooperativePolling(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=Store(Path(self.tmp.name)/"workspace")
        self.clock=Clock()
        self.rid=self.store.create("Accepted video fixture","Kore","live",500)
        self.directory=self.store.root/self.rid;self.directory.mkdir()
        self.adapter=providers.Live(key="offline-fixture-key")
        self.shot={"model":providers.VIDEO_MODEL,"prompt":"A saved visual request","seconds":7}
        self.no_network=patch("socket.socket",side_effect=AssertionError("Offline test cannot contact a provider"))
        self.no_network.start();self.addCleanup(self.no_network.stop)

    def accepted(self):
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='running' WHERE id=?",(self.rid,))
        self.store.step(self.rid,"shot 1",11,providers.VIDEO_PROVIDER,56)
        self.store.dispatch(self.rid,"shot 1")
        self.store.transition(self.rid,"shot 1","accepted",receipt=RECEIPT)
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='queued' WHERE id=?",(self.rid,))

    def worker(self,adapter=None,delay=5):
        engine=Engine(self.store,live=self.adapter if adapter is None else adapter,poll_delay=delay,clock=self.clock.time)
        def run(row):
            if row["id"]==self.rid:
                engine.stage(row,self.directory,"shot 1",11,"shot-1.mp4",None,
                    provider=providers.VIDEO_PROVIDER,ceiling=56,shot=self.shot,adapter=engine.live)
            with self.store.tx() as cx:
                cx.execute("UPDATE runs SET state='review' WHERE id=?",(row["id"],))
        engine.run=run
        return engine

    def cursor(self):
        return RecoveryCursor(self.store,clock=self.clock.time).get(self.rid,"shot 1",RECEIPT)

    def assert_retained(self):
        with self.store.tx(False) as cx:
            self.assertEqual(tuple(cx.execute("SELECT state,request_id FROM steps WHERE run_id=? AND name='shot 1'",(self.rid,)).fetchone())[1],RECEIPT)
            self.assertEqual(cx.execute("SELECT count(*),sum(ceiling) FROM budget_records WHERE run_id=?",(self.rid,)).fetchone()[0],1)
        self.assertEqual(self.store.view(self.rid)["exposure"],56)

    def test_pending_operation_yields_after_one_read_and_other_run_progresses(self):
        self.accepted()
        healthy=self.store.create("Another local run","Kore","fixture",0)
        worker=self.worker()
        with patch("cutline.providers.json_body",return_value=result()) as read,patch("cutline.engine.time.sleep",side_effect=AssertionError("No in-tick sleeping")):
            self.assertTrue(worker.tick())
            self.assertEqual(read.call_count,1)
            self.assertEqual(self.store.view(self.rid)["state"],"queued")
            self.assertTrue(worker.tick())
            self.assertEqual(self.store.view(healthy)["state"],"review")
            self.assertFalse(worker.tick())
            self.assertEqual(read.call_count,1)
        self.assert_retained()

    def test_backoff_and_read_counts_survive_engine_restart(self):
        self.accepted()
        with patch("cutline.providers.json_body",return_value=result()) as read:
            self.assertTrue(self.worker().tick())
            first=self.cursor()
            self.assertEqual((first["poll_count"],first["total_reads"],first["next_due"]),(1,1,1005.0))
            self.assertFalse(self.worker().tick())
            self.clock.advance(5)
            self.assertTrue(self.worker().tick())
            second=self.cursor()
            self.assertEqual((second["poll_count"],second["total_reads"],second["next_due"]),(2,2,1015.0))
            self.clock.advance(9)
            self.assertFalse(self.worker().tick())
            self.assertEqual(read.call_count,2)
        self.assert_retained()

    def test_initial_uri_survives_restart_and_files_progress_on_separate_ticks(self):
        values=[result(uri=URI+":download?alt=media"),result("completed"),
                {"name":"files/original-video","state":"PROCESSING"},
                {"name":"files/original-video","state":"ACTIVE"}]
        with patch("cutline.providers.json_body",side_effect=values) as reads,patch("cutline.providers.body",return_value=BYTES) as download:
            self.assertTrue(self.worker().tick())  # submit only
            self.assertEqual(reads.call_count,1)
            self.assertEqual(self.cursor()["locator"],URI)
            self.clock.advance(5)
            self.assertTrue(self.worker().tick())  # interaction GET only
            self.assertEqual(reads.call_count,2)
            self.assertEqual(self.cursor()["phase"],"file")
            self.assertTrue(self.worker().tick())  # PROCESSING Files GET only
            self.assertEqual(reads.call_count,3)
            self.assertEqual(download.call_count,0)
            self.assertFalse(self.worker().tick())
            self.clock.advance(5)
            self.assertTrue(self.worker().tick())  # ACTIVE Files GET only
            self.assertEqual(reads.call_count,4)
            self.assertEqual(download.call_count,0)
            self.assertTrue(self.worker().tick())  # media GET only
            self.assertEqual(reads.call_count,4)
            self.assertEqual(download.call_count,1)
            self.assertTrue(self.worker().tick())  # local run completion
            self.assertEqual(self.store.view(self.rid)["state"],"review")
            self.assertEqual((self.directory/"shot-1.mp4").read_bytes(),BYTES)
            self.assertEqual(sum(len(call.args)>1 for call in reads.call_args_list),1)
            self.assertEqual(self.cursor()["total_reads"],4)
            self.assertTrue(all(call.kwargs.get("timeout")==10 for call in reads.call_args_list[1:]))
        self.assert_retained()

    def test_inline_response_is_durable_and_next_tick_is_entirely_local(self):
        self.accepted()
        inline=result("completed",data=base64.b64encode(BYTES).decode())
        with patch("cutline.providers.json_body",return_value=inline) as read:
            self.assertTrue(self.worker().tick())
            cursor=self.cursor()
            self.assertEqual(cursor["phase"],"inline")
            self.assertEqual(cursor["inline_sha"],hashlib.sha256(BYTES).hexdigest())
        restarted=self.worker()
        restarted.live=None
        with patch("cutline.providers.json_body",side_effect=AssertionError("Must reuse local accepted bytes")):
            self.assertTrue(restarted.tick())
        self.assertEqual((self.directory/"shot-1.mp4").read_bytes(),BYTES)
        self.assert_retained()

    def test_transient_read_failure_defers_same_receipt_with_bounded_retry_after(self):
        self.accepted()
        with patch("cutline.providers.json_body",side_effect=[providers.ReadPending(retry_after=999),result()]) as read:
            self.assertTrue(self.worker().tick())
            self.assertEqual(self.cursor()["next_due"],1060)
            self.clock.advance(59)
            self.assertFalse(self.worker().tick())
            self.clock.advance(1)
            self.assertTrue(self.worker().tick())
            self.assertEqual(read.call_count,2)
            self.assertTrue(all(call.args[0].endswith("/"+RECEIPT) for call in read.call_args_list))
        self.assert_retained()

    def test_crash_after_durable_read_intent_does_not_reset_budget_or_submit(self):
        self.accepted()
        with patch("cutline.providers.json_body",side_effect=Crash()):
            with self.assertRaises(Crash):
                self.worker().tick()
        self.assertEqual((self.cursor()["poll_count"],self.cursor()["next_due"]),(1,1005))
        class Stop:
            calls=0
            def is_set(self):
                self.calls+=1
                return self.calls>1
            def wait(self,_): pass
        with patch("cutline.providers.json_body",side_effect=AssertionError("Restart must retain backoff")):
            self.worker().serve(Stop())  # actual standalone restart requeues running state
        self.assertEqual(self.store.view(self.rid)["state"],"queued")
        self.assertEqual(self.cursor()["poll_count"],1)
        self.assert_retained()

    def test_crash_after_inline_identity_before_bytes_recovers_original_read(self):
        self.accepted()
        inline=result("completed",data=base64.b64encode(BYTES).decode())
        with patch("cutline.providers.json_body",return_value=inline),patch("cutline.legacy_polling.media.atomic",side_effect=Crash()):
            with self.assertRaises(Crash):
                self.worker().tick()
        row=self.cursor();self.assertEqual(row["phase"],"inline_pending")
        self.assertEqual(row["inline_sha"],hashlib.sha256(BYTES).hexdigest())
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='queued' WHERE id=?",(self.rid,))
        with patch("cutline.providers.json_body",return_value=inline) as read:
            self.assertTrue(self.worker().tick())  # missing local bytes schedules original poll
            self.assertEqual(read.call_count,0)
            self.assertTrue(self.worker().tick())
            self.assertEqual(read.call_count,1)
            self.assertTrue(self.worker().tick())
        self.assertEqual((self.directory/"shot-1.mp4").read_bytes(),BYTES)
        self.assert_retained()

    def test_read_window_expiry_holds_until_explicit_resume_hook(self):
        self.accepted()
        with patch("cutline.providers.json_body",return_value=result()) as read:
            self.worker().tick()
            self.clock.advance(601)
            self.assertTrue(self.worker().tick())
            self.assertEqual(self.store.view(self.rid)["state"],"hold")
            self.assertEqual(self.cursor()["exhausted"],1)
            self.assertFalse(self.worker().tick())
            self.assertEqual(read.call_count,1)
            self.store.resume(self.rid)
            # Actual Store.resume invokes the hook. Reopening the same unconsumed
            # window explicitly is also idempotent.
            with self.store.tx() as cx:
                resume_window(cx,self.rid)
                resume_window(cx,self.rid)  # an unconsumed reset is idempotent
            self.assertTrue(self.worker().tick())
            self.assertEqual(read.call_count,2)
            self.assertEqual((self.cursor()["window"],self.cursor()["poll_count"],self.cursor()["total_reads"]),(2,1,2))
        self.assert_retained()

    def test_changed_run_pin_fails_before_another_provider_read(self):
        self.accepted()
        with patch("cutline.providers.json_body",return_value=result()) as read:
            self.worker().tick()
            with self.store.tx() as cx:
                cx.execute("UPDATE runs SET provider_key_version='different-key' WHERE id=?",(self.rid,))
            self.clock.advance(5)
            self.worker().tick()
            self.assertEqual(read.call_count,1)
        self.assertEqual(self.store.view(self.rid)["state"],"hold")
        self.assert_retained()

    def test_unknown_status_or_receipt_holds_without_replacement(self):
        self.accepted()
        with patch("cutline.providers.json_body",return_value={"id":"different-operation","status":"completed"}) as read:
            self.worker().tick()
            self.assertEqual(read.call_count,1)
        self.assertEqual(self.store.view(self.rid)["state"],"hold")
        self.assert_retained()

    def test_cursor_history_and_media_identity_cannot_be_deleted_or_changed(self):
        self.accepted()
        helper=RecoveryCursor(self.store,clock=self.clock.time)
        row=helper.ensure(self.rid,"shot 1",RECEIPT)
        helper.update(row,locator=URI)
        for statement in ("DELETE FROM legacy_video_poll_cursor", "UPDATE legacy_video_poll_cursor SET receipt='replacement'",
                          "UPDATE legacy_video_poll_cursor SET locator='https://other.invalid/'"):
            with self.assertRaises(sqlite3.IntegrityError),self.store.tx() as cx:
                cx.execute(statement)
        self.assert_retained()

    def test_partial_or_unknown_helper_schema_is_never_recreated(self):
        with self.store.tx() as cx:
            cx.execute("CREATE TABLE legacy_video_poll_version(singleton INTEGER,version INTEGER)")
            cx.execute("INSERT INTO legacy_video_poll_version VALUES (1,999)")
        with self.assertRaises(Conflict):
            self.worker()
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT version FROM legacy_video_poll_version").fetchone()[0],999)
            self.assertIsNone(cx.execute("SELECT name FROM sqlite_master WHERE name='legacy_video_poll_cursor'").fetchone())


class SupervisorFairness(unittest.TestCase):
    setUp=admission_tests.AdmissionRoutes.setUp
    configure_sessions=admission_tests.AdmissionRoutes.configure_sessions
    store=admission_tests.AdmissionRoutes.store
    payload=admission_tests.AdmissionRoutes.payload
    call=admission_tests.AdmissionRoutes.call
    make_run=action_tests.RunActions.make_run
    resume=action_tests.RunActions.resume

    def test_pending_accepted_video_allows_healthy_legacy_and_real_v3_claim_to_progress(self):
        pending,_=self.make_run()
        self.assertEqual(self.resume(pending)[1],200)
        healthy=self.call("/api/runs",self.payload(),self.accounts[1])[1]["id"]
        self.studio.v3_offline_enabled=True
        third=self.store(self.accounts[2])
        api=api_for(self.studio,self.accounts[2],"default",third)
        plan=api.preview({"api_version":API_VERSION,"mode":"offline","manifest":fixture_manifest(2)})
        v3=api.admit({"api_version":API_VERSION,"plan_id":plan["plan_id"],"request_id":"fairness-fixture","confirmed_offline":True})["id"]
        clock=Clock();visits=[]
        class PendingAdapter(providers.Live):
            def poll(self,receipt):
                visits.append(("pending",receipt));return {"id":receipt,"status":"in_progress"}
            def submit(self,_): raise AssertionError("Accepted operation must not be resubmitted")
        def local_v3(context,path):
            visits.append(("v3",context.node.node_id))
            path.write_bytes(b"synthetic graph scheduling evidence; not decoded video")
            frames=context.node.request["shot"]["generation"]["duration_frames"]
            return {"width":720,"height":1280,"fps_num":30,"fps_den":1,"frame_count":frames,
                    "duration_num":frames,"duration_den":30}
        def factory(member,workspace,store):
            if member==self.accounts[2]:
                worker=WorkspaceWorker(self.studio,member,workspace,store)
                worker.v3.handlers={"video":local_v3}
                return worker
            engine=Engine(store,live=PendingAdapter(key="offline-fixture-key"),clock=clock.time)
            if member==self.accounts[1]:
                def finish(row):
                    visits.append(("legacy",row["id"]))
                    with store.tx() as cx: cx.execute("UPDATE runs SET state='review' WHERE id=?",(row["id"],))
                engine.run=finish
            return engine
        class Stop:
            checks=0
            def is_set(self):
                self.checks+=1
                return self.checks>100 or {kind for kind,_ in visits}>={"pending","legacy","v3"}
            def wait(self,seconds): clock.advance(seconds)
        supervisor=Supervisor(self.studio,engine_factory=factory,clock=clock.time,wall_clock=clock.time,jitter=lambda:0.5)
        with patch("socket.socket",side_effect=AssertionError("No provider networking")),patch("cutline.media.checked_clip"), \
             patch("cutline.engine.shutil.which",return_value="fixture"), \
             patch("cutline.engine.time.sleep",side_effect=AssertionError("Provider wait must yield")):
            supervisor.serve(Stop())
        self.assertIsNone(supervisor.fatal_reason)
        self.assertEqual([value for kind,value in visits if kind=="pending"],["original-operation-123"])
        self.assertEqual(self.store(self.accounts[1]).view(healthy)["state"],"review")
        self.assertEqual(self.store().view(pending)["state"],"queued")
        with third.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_nodes WHERE run_id=? AND state='done'",(v3,)).fetchone()[0],1)
        with self.store().tx(False) as cx:
            self.assertEqual(tuple(cx.execute("SELECT state,request_id FROM steps WHERE run_id=? AND name='shot 1'",(pending,)).fetchone()),("accepted","original-operation-123"))
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records WHERE run_id=? AND step='shot 1'",(pending,)).fetchone()[0],1)


if __name__=="__main__":
    unittest.main()
