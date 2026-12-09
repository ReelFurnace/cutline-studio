"""One worker fence, fair workspace visits, durable bounded local backoff."""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import logging
import os
import random
import sqlite3
import stat
import time

from .admission import AuthorityUnavailable
from . import artifact_recovery
from .db import Conflict
from .engine import Engine

MAX_BACKOFF=60.0
POLL_INTERVAL=0.5


class WorkerFenceLost(AuthorityUnavailable):
    pass


@dataclass
class Fault:
    failures: int
    retry_at: float
    code: str


class Supervisor:
    def __init__(self,studio,*,engine_factory=None,clock=time.monotonic,wall_clock=time.time,jitter=random.random):
        self.studio,self.root,self.tenants=studio,studio.store,studio.tenants
        self.clock,self.wall_clock,self.jitter=clock,wall_clock,jitter
        self.factory=engine_factory or (lambda member,workspace,store:Engine(store,allow_live=studio.live.deployment_enabled))
        self.workers={}
        self.faults={}
        self._cursor=0
        self._fd=None
        self._identity=None
        self.fatal_reason=None
        with self.root.tx() as cx:
            cx.execute("""CREATE TABLE IF NOT EXISTS worker_workspace_health (
                account TEXT NOT NULL,workspace TEXT NOT NULL,failures INTEGER NOT NULL,retry_epoch REAL NOT NULL,
                code TEXT NOT NULL,updated INTEGER NOT NULL DEFAULT(unixepoch()),PRIMARY KEY(account,workspace))""")
            cx.execute("""CREATE TABLE IF NOT EXISTS worker_health_events (
                id INTEGER PRIMARY KEY,account TEXT NOT NULL,workspace TEXT NOT NULL,event TEXT NOT NULL,
                code TEXT NOT NULL,created INTEGER NOT NULL DEFAULT(unixepoch()))""")
            cx.execute("CREATE TRIGGER IF NOT EXISTS worker_health_no_update BEFORE UPDATE ON worker_health_events BEGIN SELECT RAISE(ABORT,'Worker health audit is immutable'); END")
            cx.execute("CREATE TRIGGER IF NOT EXISTS worker_health_no_delete BEFORE DELETE ON worker_health_events BEGIN SELECT RAISE(ABORT,'Worker health audit is immutable'); END")
            for row in cx.execute("SELECT account,workspace,failures,retry_epoch,code FROM worker_workspace_health"):
                if row["failures"]:
                    remaining=min(MAX_BACKOFF,max(0,row["retry_epoch"]-self.wall_clock()))
                    self.faults[(None if row["account"]=="owner" else row["account"],row["workspace"])]=Fault(row["failures"],self.clock()+remaining,row["code"])

    @contextmanager
    def fence(self):
        if self._fd is not None:
            raise WorkerFenceLost("The worker fence is already in use.")
        fd=None
        try:
            fd=os.open(self.root.root/"worker.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise OSError("Invalid worker lock")
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self._fd,self._identity=fd,(info.st_dev,info.st_ino)
        except OSError:
            if fd is not None:
                os.close(fd)
            raise WorkerFenceLost("Another worker or an unavailable worker fence prevents generation.") from None
        try:
            yield
        finally:
            self._fd,self._identity=None,None
            os.close(fd)

    def check_fence(self):
        try:
            if self._fd is None:
                raise OSError("Worker fence absent")
            current=os.stat(self.root.root/"worker.lock",follow_symlinks=False)
            opened=os.fstat(self._fd)
            if not stat.S_ISREG(current.st_mode) or self._identity!=(current.st_dev,current.st_ino) or self._identity!=(opened.st_dev,opened.st_ino):
                raise OSError("Worker fence changed")
            fcntl.flock(self._fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            raise WorkerFenceLost("The generation worker lost its fence. New dispatch is stopped.") from None
        self.tenants.admission.validate()

    def _deferred(self,key):
        fault=self.faults.get(key)
        return bool(fault and self.clock()<fault.retry_at)

    def dispatch_guard(self,member,workspace,run_id,*,kind="legacy",version=1):
        self.check_fence()
        self.tenants.admission.require_slot(member,workspace,run_id,kind=kind,version=version)

    def _failure(self,key,error):
        if isinstance(error,AuthorityUnavailable):
            raise error
        previous=self.faults.get(key)
        count=min(16,(previous.failures if previous else 0)+1)
        delay=min(MAX_BACKOFF,(2**min(count,6))*(0.75+0.5*min(1,max(0,self.jitter()))))
        code="DATABASE_UNAVAILABLE" if isinstance(error,sqlite3.Error) else "STORAGE_UNAVAILABLE" if isinstance(error,OSError) else "WORKSPACE_UNAVAILABLE"
        self.faults[key]=Fault(count,self.clock()+delay,code)
        self.workers.pop(key,None)
        account,workspace=key[0] or "owner",key[1]
        try:
            with self.root.tx() as cx:
                cx.execute("INSERT INTO worker_workspace_health(account,workspace,failures,retry_epoch,code) VALUES (?,?,?,?,?) "
                           "ON CONFLICT(account,workspace) DO UPDATE SET failures=excluded.failures,retry_epoch=excluded.retry_epoch,code=excluded.code,updated=unixepoch()",
                           (account,workspace,count,self.wall_clock()+delay,code))
                cx.execute("INSERT INTO worker_health_events(account,workspace,event,code) VALUES (?,?,'deferred',?)",(account,workspace,code))
        except (Conflict,sqlite3.Error,OSError):
            raise AuthorityUnavailable("Shared worker health authority is unavailable. New dispatch is stopped.") from None
        logging.warning("Generation workspace deferred (%s); retry in at most %d seconds",code,int(delay)+1)

    def _recovered(self,key):
        if key not in self.faults:
            return
        with self.root.tx() as cx:
            cx.execute("UPDATE worker_workspace_health SET failures=0,retry_epoch=0,code='HEALTHY',updated=unixepoch() WHERE account=? AND workspace=?",(key[0] or "owner",key[1]))
            cx.execute("INSERT INTO worker_health_events(account,workspace,event,code) VALUES (?,?,'recovered','HEALTHY')",(key[0] or "owner",key[1]))
        self.faults.pop(key,None)
        logging.info("Generation workspace recovered after bounded backoff")

    def workspace_status(self,member,workspace):
        fault=self.faults.get((member,workspace)) or self.faults.get((member,"*"))
        if fault:
            return {"status":"deferred","reason_code":fault.code,"retry_after_seconds":max(0,int(fault.retry_at-self.clock()+0.999)),
                    "message":"Saved workspace data is temporarily unavailable. Existing provider requests are retained; recovery will retry after a bounded delay."}
        return {"status":"ready","reason_code":"HEALTHY"}

    def cycle(self,stop):
        """The production iteration; tests use serve(), not a parallel test loop."""
        self.check_fence()
        self.tenants.admission.refresh()
        work=[]
        for member in self.tenants.account_ids():
            key=(member,"*")
            if self._deferred(key):
                continue
            try:
                catalog=self.tenants.workspaces(member)
                entries=catalog.list(timeout=0.1)
            except Exception as error:
                self._failure(key,error)
                continue
            self._recovered(key)
            work.extend((member,row["id"],catalog) for row in entries)
        if work:
            start=self._cursor%len(work)
            work=work[start:]+work[:start]
            self._cursor=(start+1)%len(work)
        progressed=False
        for member,workspace,catalog in work:
            if stop.is_set():
                break
            key=(member,workspace)
            if self._deferred(key):
                continue
            self.check_fence()
            try:
                store=catalog.store(workspace)
                # Verify retained capacity before claim/dispatch, including
                # accepted operations in held legacy or versioned queues.
                self.tenants.admission.sync_workspace(member,workspace,store)
                if key not in self.workers:
                    with store.tx(timeout=0.1) as cx:
                        cx.execute("UPDATE runs SET state='queued' WHERE state='running'")
                    self.workers[key]=self.factory(member,workspace,store)
                    guard=lambda rid,kind="legacy",version=1,member=member,workspace=workspace:self.dispatch_guard(member,workspace,rid,kind=kind,version=version)
                    if hasattr(self.workers[key],"set_dispatch_guard"):
                        self.workers[key].set_dispatch_guard(guard)
                    else:
                        self.workers[key].dispatch_guard=guard
                self.check_fence()
                progressed=bool(self.workers[key].tick()) or progressed
                self.tenants.admission.sync_workspace(member,workspace,store)
                storage_pending=artifact_recovery.pending(store)
            except Exception as error:
                self._failure(key,error)
                continue
            if storage_pending and key not in self.faults:
                # A crash can occur after the workspace marker commits but
                # before root health/backoff does. Recover that durable fault
                # even when the accepted cursor is not yet due for another tick.
                self._failure(key,artifact_recovery.ArtifactStorageError())
            elif not storage_pending:
                self._recovered(key)
        return progressed

    def serve(self,stop):
        try:
            with self.fence():
                self.tenants.admission.bootstrap()
                while not stop.is_set():
                    # Import lazily to avoid server/worker module cycles.
                    from .server import admission_lock
                    with admission_lock(self.studio.release_lock) as admitted:
                        did_work=self.cycle(stop) if admitted else False
                    if not did_work:
                        stop.wait(POLL_INTERVAL)
        except AuthorityUnavailable as error:
            self.fatal_reason="WORKER_FENCE_LOST" if isinstance(error,WorkerFenceLost) else "AUTHORITY_UNAVAILABLE"
            logging.error("Generation worker stopped (%s)",self.fatal_reason)
        except Exception as error:
            self.fatal_reason="GLOBAL_WORKER_FAILURE"
            logging.error("Generation worker stopped (%s)",type(error).__name__)
