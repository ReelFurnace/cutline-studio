"""Fault injection runs the production Supervisor.serve loop and real claims."""
from contextlib import contextmanager,ExitStack
import sqlite3
import time
import unittest
from unittest.mock import patch

from cutline.admission import AuthorityUnavailable
from cutline.engine import Engine
from cutline.worker_supervisor import Supervisor,WorkerFenceLost
import test_admission_recovery as recovery
import test_run_actions as run_actions


class SimulatedClock:
    def __init__(self):
        self.now=0.0
    def monotonic(self):
        return self.now
    def epoch(self):
        return 1000+self.now


class LoopStop:
    def __init__(self,clock,until=7,on_wait=lambda:None):
        self.clock,self.until,self.on_wait=clock,until,on_wait
        self.stopped=False
    def is_set(self):
        return self.stopped or self.clock.now>=self.until
    def wait(self,seconds):
        self.clock.now+=seconds
        self.on_wait()
        return self.is_set()
    def set(self):
        self.stopped=True


class WorkerSupervisorTests(unittest.TestCase):
    setUp=recovery.AdmissionRoutes.setUp
    configure_sessions=recovery.AdmissionRoutes.configure_sessions
    store=recovery.AdmissionRoutes.store
    payload=recovery.AdmissionRoutes.payload
    call=recovery.AdmissionRoutes.call
    restart=recovery.AdmissionRoutes.restart
    make_run=run_actions.RunActions.make_run
    resume=run_actions.RunActions.resume

    def supervisor(self,clock,**kwargs):
        return Supervisor(self.studio,clock=clock.monotonic,wall_clock=clock.epoch,jitter=lambda:0.5,**kwargs)

    def exercise_workspace_fault(self,point):
        a,_=self.make_run()
        self.assertEqual(self.resume(a)[1],200)
        b=self.call("/api/runs",self.payload(),self.accounts[1])[1]["id"]
        store_a=self.store();store_b=self.store(self.accounts[1]);catalog=self.studio.tenants.workspaces(self.accounts[0])
        clock=SimulatedClock();fault={"active":True};polls=[];visits=[]
        original_store=catalog.store;original_tx=store_a.tx
        @contextmanager
        def fail_read(*args,**kwargs):
            with original_tx(*args,**kwargs) as cx:
                class Connection:
                    def execute(self,sql,*values):
                        if fault["active"] and sql.startswith("SELECT * FROM runs WHERE state='queued'"):
                            raise sqlite3.DatabaseError("PRIVATE query detail must not be logged")
                        return cx.execute(sql,*values)
                yield Connection()
        def fail_open(wid):
            if fault["active"]:
                raise OSError("PRIVATE workspace path must not be logged")
            return original_store(wid)
        if point=="claim":
            with store_a.tx() as cx:
                cx.execute("CREATE TRIGGER injected_claim BEFORE UPDATE OF state ON runs WHEN NEW.state='running' BEGIN SELECT RAISE(ABORT,'PRIVATE simulated claim corruption'); END")
        def recovered():
            if clock.now>=2 and fault["active"]:
                self.assertEqual(store_b.view(b)["state"],"review","healthy B must progress before A is restored")
                fault["active"]=False
                if point=="claim":
                    with original_tx() as cx:
                        cx.execute("DROP TRIGGER injected_claim")
        class Adapter:
            enabled=True
            def poll(self,receipt):
                polls.append(receipt);return {"status":"completed"}
            def download(self,path,result):
                path.write_bytes(b"same accepted provider output")
            def submit(self,_):
                raise AssertionError("accepted operation was dispatched twice")
        def factory(member,workspace,store):
            engine=Engine(store,poll_delay=0)
            if member!=self.accounts[0]:
                def finish(run):
                    visits.append(member)
                    with store.tx() as cx:
                        cx.execute("UPDATE runs SET state='review' WHERE id=?",(run["id"],))
                engine.run=finish
            return engine
        supervisor=self.supervisor(clock,engine_factory=factory)
        with ExitStack() as stack:
            stack.enter_context(patch("cutline.engine.Live",return_value=Adapter()))
            stack.enter_context(patch("cutline.media.checked_clip"))
            stack.enter_context(patch("cutline.engine.shutil.which",return_value="fixture"))
            if point=="read":
                stack.enter_context(patch.object(store_a,"tx",side_effect=fail_read))
            if point=="open":
                stack.enter_context(patch.object(catalog,"store",side_effect=fail_open))
            with self.assertLogs(level="WARNING") as logs:
                supervisor.serve(LoopStop(clock,on_wait=recovered))
        self.assertIsNone(supervisor.fatal_reason)
        self.assertNotIn("PRIVATE"," ".join(logs.output))
        self.assertIn(self.accounts[1],visits)
        self.assertEqual(polls,["original-operation-123"])
        self.assertEqual(store_a.view(a)["state"],"hold")
        with store_a.tx(False) as cx:
            step=cx.execute("SELECT state,request_id FROM steps WHERE run_id=? AND name='shot 1'",(a,)).fetchone()
            self.assertEqual(tuple(step),("done","original-operation-123"))
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records WHERE run_id=? AND step='shot 1'",(a,)).fetchone()[0],1)
        with self.studio.store.tx(False) as cx:
            events=[r[0] for r in cx.execute("SELECT event FROM worker_health_events WHERE account=?",(self.accounts[0],))]
        self.assertEqual(events,["deferred","recovered"])

    def test_open_failure_isolated_and_accepted_operation_recovers(self):
        self.exercise_workspace_fault("open")

    def test_claim_failure_isolated_and_accepted_operation_recovers(self):
        self.exercise_workspace_fault("claim")

    def test_run_read_failure_isolated_and_accepted_operation_recovers(self):
        self.exercise_workspace_fault("read")

    def test_backoff_and_diagnostics_survive_supervisor_restart(self):
        rid=self.call("/api/runs",self.payload())[1]["id"]
        self.call("/api/runs",self.payload(),self.accounts[1])
        clock=SimulatedClock();attempts=[]
        failing_account=self.accounts[0]
        def factory(member,workspace,store):
            class Worker:
                def tick(self):
                    if member==failing_account:
                        attempts.append(clock.now)
                        raise sqlite3.DatabaseError("private data")
                    return False
            return Worker()
        first=self.supervisor(clock,engine_factory=factory)
        first.serve(LoopStop(clock,until=1))
        second=self.supervisor(clock,engine_factory=factory)
        self.assertEqual(second.workspace_status(self.accounts[0],"default")["status"],"deferred")
        second.serve(LoopStop(clock,until=5))
        self.assertEqual(attempts,[0,2],"workspace retries must honor persisted exponential delay")
        self.assertEqual(self.store().view(rid)["state"],"queued")
        with self.studio.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM worker_health_events WHERE event='deferred'").fetchone()[0],2)

    def test_locked_workspace_claim_has_bounded_delay_for_healthy_account(self):
        self.call("/api/runs",self.payload())
        b=self.call("/api/runs",self.payload(),self.accounts[1])[1]["id"]
        clock=SimulatedClock()
        def factory(member,workspace,store):
            engine=Engine(store)
            def finish(run):
                with store.tx() as cx:
                    cx.execute("UPDATE runs SET state='review' WHERE id=?",(run["id"],))
            engine.run=finish
            return engine
        blocker=sqlite3.connect(self.store().db,timeout=0.1,isolation_level=None)
        try:
            blocker.execute("BEGIN IMMEDIATE")
            began=time.monotonic()
            self.supervisor(clock,engine_factory=factory).serve(LoopStop(clock,until=1))
            self.assertLess(time.monotonic()-began,2.0)
            self.assertEqual(self.store(self.accounts[1]).view(b)["state"],"review")
        finally:
            blocker.rollback();blocker.close()

    def exercise_fence_loss(self,authority=False):
        rid=self.call("/api/runs",self.payload())[1]["id"]
        b=self.call("/api/runs",self.payload(),self.accounts[1])[1]["id"]
        clock=SimulatedClock();calls=[]
        def factory(member,workspace,store):
            engine=Engine(store)
            def execute(run):
                folder=store.root/run["id"];folder.mkdir(exist_ok=True)
                def first(path):
                    calls.append("first")
                    path.write_bytes(b"paid fixture saved before fence loss")
                    target=self.studio.store.root/("admission-authority.id" if authority else "worker.lock")
                    target.unlink()
                    if not authority:
                        target.write_text("replacement inode")
                engine.stage(run,folder,"first",0,"first.txt",first,provider="gemini",ceiling=10)
                engine.stage(run,folder,"second",1,"second.txt",lambda p:calls.append("unsafe second"),provider="gemini",ceiling=10)
            if member==self.accounts[0]:
                engine.run=execute
            return engine
        supervisor=self.supervisor(clock,engine_factory=factory)
        supervisor.serve(LoopStop(clock,until=1))
        self.assertEqual(supervisor.fatal_reason,"AUTHORITY_UNAVAILABLE" if authority else "WORKER_FENCE_LOST")
        self.assertEqual(calls,["first"])
        self.assertEqual(self.store(self.accounts[1]).view(b)["state"],"queued")
        with self.store().tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records WHERE run_id=?",(rid,)).fetchone()[0],1)
            # A successful paid stage now yields immediately. The global fence
            # is checked before the next tick can even create the second step.
            self.assertIsNone(cx.execute("SELECT state FROM steps WHERE run_id=? AND name='second'",(rid,)).fetchone())

    def test_worker_fence_loss_stops_next_dispatch_inside_same_tick(self):
        self.exercise_fence_loss()

    def test_global_authority_loss_stops_next_dispatch_inside_same_tick(self):
        self.exercise_fence_loss(authority=True)

    def test_single_worker_guard_rejects_overlap(self):
        clock=SimulatedClock()
        first,second=self.supervisor(clock),self.supervisor(clock)
        with first.fence():
            with self.assertRaises(WorkerFenceLost):
                with second.fence():
                    self.fail("two workers held one fence")

    def test_untracked_post_migration_run_holds_global_worker(self):
        self.call("/api/runs",self.payload())
        untracked=self.store(self.accounts[1]).create("An old admission writer bypassed the new index","Kore","live",550)
        supervisor=self.supervisor(SimulatedClock(),engine_factory=lambda *args:self.fail("an untracked queue reached dispatch"))
        supervisor.serve(LoopStop(SimulatedClock(),until=1))
        self.assertEqual(supervisor.fatal_reason,"AUTHORITY_UNAVAILABLE")
        self.assertEqual(self.store(self.accounts[1]).view(untracked)["state"],"queued")


if __name__=="__main__":
    unittest.main()
