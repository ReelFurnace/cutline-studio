"""Durable, single-host capacity authority and scoped Create outcome fences.

This is a queue-capacity ledger, not permission to spend. Provider dispatch still
requires its separate account budget and original credential/receipt authority.
All cooperating admission writers serialize before changing workspace queues.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
import threading
import time
import uuid

from .db import Conflict
from .provider_settings import ProviderSettingsError

MAX_ACCOUNT_RUNS=24
MAX_HOSTED_PENDING=6
REQUEST=re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
UNAVAILABLE="The admission ledger is unavailable. New work is held until it is restored."
TABLES={"admission_authority","admission_slots","admission_requests","admission_events"}


class AuthorityUnavailable(Conflict):
    """Worker-wide fence: no new capacity-dependent dispatch is safe."""


class ConfirmedNonAdmission(Conflict):
    """A trusted scoped reconciler proved this exact request never committed."""
    def __init__(self, request_id, account_id, workspace_id):
        super().__init__("This exact request did not create a run. Its rejected identity remains retained; explicitly start a new request to continue.")
        self.outcome = {"request_id": request_id, "scope": {"account_id": account_id, "workspace_id": workspace_id},
                        "status": "rejected", "safe_to_start_new": True}


class AdmissionError(Conflict):
    def __init__(self,message,*,status=409,outcome=None):
        super().__init__(message)
        self.status=status
        self.outcome=outcome or {"id":None,"admission":{"status":"unknown","safe_to_start_new":False}}


def request_digest(payload):
    value={k:payload.get(k) for k in ("topic","voice","mode","cap","confirmed")}
    if isinstance(value["topic"],str):
        value["topic"]=value["topic"].strip()
    try:
        encoded=json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False).encode("utf-8")
    except (ValueError,TypeError,UnicodeError):
        raise ValueError("The request contains unsupported settings.") from None
    return hashlib.sha256(encoded).hexdigest()


def legacy_snapshot(store):
    """A held accepted/uncertain operation still occupies global capacity."""
    with store.tx(False,timeout=0.1) as cx:
        rows=cx.execute("SELECT r.id,r.state,r.topic,r.voice,r.mode,r.cap,s.request_id,"
                        "EXISTS(SELECT 1 FROM steps p WHERE p.run_id=r.id AND p.state IN ('accepted','dispatching','uncertain')) AS unresolved "
                        "FROM runs r LEFT JOIN submissions s ON s.run_id=r.id").fetchall()
    return {r["id"]:{"active":r["state"] in ("queued","running") or bool(r["unresolved"]),
                      "request_id":r["request_id"],
                      "digest":request_digest({**dict(r),"confirmed":True})} for r in rows}


@dataclass
class Ticket:
    index: object
    key: tuple
    confirmed: bool=False

    def confirm(self,*,run_id=None,active=True):
        if type(active) is not bool or (run_id is not None and not REQUEST.fullmatch(run_id)):
            raise ValueError("A valid committed run and capacity state are required.")
        with self.index.root.tx() as cx:
            row=self.index._slot(cx,self.key)
            target=run_id or row["run_id"]
            if target is None or (row["run_id"] is not None and row["run_id"]!=target) or row["state"]=="rejected":
                raise AuthorityUnavailable(UNAVAILABLE)
            cx.execute("UPDATE admission_slots SET run_id=?,state=?,updated=unixepoch() WHERE account=? AND workspace=? AND kind=? AND reservation_id=?",
                       (target,"active" if active else "inactive",*self.key))
            self.index._event(cx,self.key,"confirmed")
        self.confirmed=True


@contextmanager
def workspace_admission_file_guard(root):
    """Share the physical admission lock without installing an authority.

    Take this lock outside every workspace DB writer. Only the AdmissionIndex
    wrapper supplies reentrancy and optional authority validation.
    """
    fd = None
    try:
        fd = os.open(root / "admission.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Invalid admission lock")
        fcntl.flock(fd, fcntl.LOCK_EX)
    except (OSError, sqlite3.Error):
        if fd is not None:
            os.close(fd)
        raise AuthorityUnavailable(UNAVAILABLE) from None
    try:
        yield
    finally:
        os.close(fd)


class AdmissionIndex:
    def __init__(self,root,inventory):
        self.root,self.inventory=root,inventory
        self._thread_lock=threading.RLock()
        self._local=threading.local()
        self._kinds={("legacy",1):legacy_snapshot}
        self._health={}
        with self.guard(validate=False):
            self._install()

    def register_kind(self,kind,version,snapshot):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}",kind) or type(version) is not int or version<1 or not callable(snapshot):
            raise ValueError("A versioned capacity snapshot is required.")
        self._kinds[(kind,version)]=snapshot

    @contextmanager
    def guard(self,*,validate=True):
        with self._thread_lock:
            if getattr(self._local,"depth",0):
                self._local.depth+=1
                try:
                    yield
                finally:
                    self._local.depth-=1
                return
            with workspace_admission_file_guard(self.root.root):
                self._local.depth=1
                try:
                    if validate:
                        self.validate()
                    yield
                finally:
                    self._local.depth=0

    def _install(self):
        marker=self.root.root/"admission-authority.id"
        with self.root.tx(False) as cx:
            tables={r[0] for r in cx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            present=tables&TABLES
            if not present and not marker.exists() and "v3_execution_revisions" in tables:
                # The constructor already holds the same workspace file lock as
                # the gain writer. Reject this private-use vault before creating
                # the marker, including a malformed/non-parked known gain row.
                from .v3.private_gain_revision import GAIN_COMPILER

                if cx.execute("SELECT 1 FROM v3_execution_revisions WHERE "
                              "CASE WHEN json_valid(document) THEN json_extract(document,'$.compiler_version') "
                              "END = ? LIMIT 1", (GAIN_COMPILER,)).fetchone():
                    raise AuthorityUnavailable(UNAVAILABLE)
        if present or marker.exists():
            self.validate()
            return
        identity=uuid.uuid4().hex
        # File first: interruption during initial install is held for explicit
        # repair, never misidentified as an empty trusted index on restart.
        fd=os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
        try:
            os.write(fd,identity.encode("ascii"));os.fsync(fd)
        finally:
            os.close(fd)
        directory=os.open(self.root.root,os.O_RDONLY|os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        with self.root.tx() as cx:
            cx.execute("CREATE TABLE admission_authority(singleton INTEGER PRIMARY KEY CHECK(singleton=1),identity TEXT NOT NULL,version INTEGER NOT NULL,ready INTEGER NOT NULL CHECK(ready IN (0,1)))")
            cx.execute("INSERT INTO admission_authority VALUES (1,?,1,0)",(identity,))
            cx.execute("""CREATE TABLE admission_slots(account TEXT NOT NULL,workspace TEXT NOT NULL,kind TEXT NOT NULL,version INTEGER NOT NULL,
                reservation_id TEXT NOT NULL,run_id TEXT,state TEXT NOT NULL CHECK(state IN ('pending','active','inactive','rejected')),
                new_run INTEGER NOT NULL CHECK(new_run IN (0,1)),created INTEGER NOT NULL DEFAULT(unixepoch()),updated INTEGER NOT NULL DEFAULT(unixepoch()),
                PRIMARY KEY(account,workspace,kind,reservation_id),UNIQUE(account,workspace,kind,run_id))""")
            cx.execute("""CREATE TABLE admission_requests(account TEXT NOT NULL,workspace TEXT NOT NULL,request_id TEXT NOT NULL,digest TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending','admitted','rejected')),run_id TEXT,reason TEXT,http_status INTEGER,message TEXT,
                created INTEGER NOT NULL DEFAULT(unixepoch()),PRIMARY KEY(account,workspace,request_id))""")
            cx.execute("""CREATE TABLE admission_events(id INTEGER PRIMARY KEY,account TEXT NOT NULL,workspace TEXT NOT NULL,kind TEXT NOT NULL,
                reservation_id TEXT NOT NULL,action TEXT NOT NULL,created INTEGER NOT NULL DEFAULT(unixepoch()))""")
            cx.execute("CREATE TRIGGER admission_event_no_update BEFORE UPDATE ON admission_events BEGIN SELECT RAISE(ABORT,'Admission audit is immutable'); END")
            cx.execute("CREATE TRIGGER admission_event_no_delete BEFORE DELETE ON admission_events BEGIN SELECT RAISE(ABORT,'Admission audit is immutable'); END")
            cx.execute("CREATE TRIGGER admission_terminal_request BEFORE UPDATE ON admission_requests WHEN OLD.status='rejected' BEGIN SELECT RAISE(ABORT,'Terminal non-admission is immutable'); END")
            cx.execute("CREATE TRIGGER admission_request_no_delete BEFORE DELETE ON admission_requests BEGIN SELECT RAISE(ABORT,'Admission outcomes cannot be removed'); END")
            cx.execute("CREATE TRIGGER admission_slot_no_delete BEFORE DELETE ON admission_slots BEGIN SELECT RAISE(ABORT,'Capacity history cannot be removed'); END")

    def validate(self):
        try:
            marker=self.root.root/"admission-authority.id"
            if marker.is_symlink():
                raise OSError("Invalid authority marker")
            identity=marker.read_text(encoding="ascii")
            with self.root.tx(False) as cx:
                row=cx.execute("SELECT identity,version FROM admission_authority WHERE singleton=1").fetchone()
                if not row or tuple(row)!=(identity,1):
                    raise AuthorityUnavailable(UNAVAILABLE)
                cx.execute("SELECT account,workspace,kind,version,reservation_id,run_id,state,new_run FROM admission_slots LIMIT 0")
                cx.execute("SELECT digest,status,run_id,reason,http_status,message FROM admission_requests LIMIT 0")
                cx.execute("SELECT action FROM admission_events LIMIT 0")
                triggers={r[0] for r in cx.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
                if not {"admission_event_no_update","admission_event_no_delete","admission_terminal_request","admission_request_no_delete","admission_slot_no_delete"}<=triggers:
                    raise AuthorityUnavailable(UNAVAILABLE)
        except (Conflict,OSError,UnicodeError,sqlite3.Error):
            raise AuthorityUnavailable(UNAVAILABLE) from None

    @staticmethod
    def _account(member):
        if member is not None and not re.fullmatch(r"[0-9a-f]{32}",member):
            raise ValueError("The account scope is invalid.")
        return member or "owner"

    @staticmethod
    def _event(cx,key,action):
        cx.execute("INSERT INTO admission_events(account,workspace,kind,reservation_id,action) VALUES (?,?,?,?,?)",(*key,action))

    @staticmethod
    def _slot(cx,key):
        row=cx.execute("SELECT * FROM admission_slots WHERE account=? AND workspace=? AND kind=? AND reservation_id=?",key).fetchone()
        if row is None:
            raise AuthorityUnavailable(UNAVAILABLE)
        return row

    def bootstrap(self):
        """First snapshot must be complete; later outages retain established slots."""
        with self.guard():
            with self.root.tx(False) as cx:
                ready=bool(cx.execute("SELECT ready FROM admission_authority").fetchone()[0])
            if ready:
                return
            try:
                for member,workspace,store in self.inventory():
                    self._sync_workspace(member,workspace,store,initial=True)
            except (Conflict,sqlite3.Error,OSError):
                raise AuthorityUnavailable("Initial admission reconciliation requires every saved workspace. Restore unavailable data before admitting work.") from None
            with self.root.tx() as cx:
                cx.execute("UPDATE admission_authority SET ready=1 WHERE singleton=1")

    def _sync_workspace(self,member,workspace,store,*,initial=False):
        account=self._account(member)
        with store.tx(False,timeout=0.1) as cx:
            has_v3=cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v3_runs'").fetchone()
        if has_v3 and not any(k[0]=="v3" for k in self._kinds):
            raise AuthorityUnavailable("The V3 capacity reconciler must be installed before admitting work.")
        for (kind,version),snapshot in self._kinds.items():
            actual=snapshot(store)
            if not isinstance(actual,dict) or any(not REQUEST.fullmatch(rid) or type(v.get("active")) is not bool for rid,v in actual.items()):
                raise AuthorityUnavailable(UNAVAILABLE)
            by_request={v["request_id"]:rid for rid,v in actual.items() if v.get("request_id")}
            if len(by_request)!=sum(bool(v.get("request_id")) for v in actual.values()):
                raise AuthorityUnavailable(UNAVAILABLE)
            with self.root.tx() as cx:
                known=list(cx.execute("SELECT * FROM admission_slots WHERE account=? AND workspace=? AND kind=?",(account,workspace,kind)))
                for old in known:
                    if old["version"]!=version:
                        raise AuthorityUnavailable("An unsupported queue version requires capacity reconciliation.")
                    if old["state"]=="rejected":
                        if old["run_id"] in actual or old["reservation_id"] in by_request:
                            raise AuthorityUnavailable("A rejected admission conflicts with committed work. Dispatch is held.")
                        continue
                    rid=old["run_id"] or by_request.get(old["reservation_id"])
                    key=(account,workspace,kind,old["reservation_id"])
                    if rid in actual:
                        state="active" if actual[rid]["active"] else "inactive"
                        if state!=old["state"] or rid!=old["run_id"]:
                            cx.execute("UPDATE admission_slots SET run_id=?,state=?,updated=unixepoch() WHERE account=? AND workspace=? AND kind=? AND reservation_id=?",(rid,state,*key))
                            self._event(cx,key,"reconciled committed run")
                    elif old["state"]=="pending" and old["run_id"] is None and old["new_run"]:
                        # This exclusive guard proves the previous local writer
                        # is no longer in flight. A complete readable snapshot
                        # proves it never committed. Fence that reservation ID.
                        cx.execute("UPDATE admission_slots SET state='rejected',updated=unixepoch() WHERE account=? AND workspace=? AND kind=? AND reservation_id=?",key)
                        self._event(cx,key,"interrupted before local commit")
                    # A previously bound run disappearing is data loss, not a
                    # release signal. Its previous active/pending count stays.
                for rid,data in actual.items():
                    if cx.execute("SELECT 1 FROM admission_slots WHERE account=? AND workspace=? AND kind=? AND run_id=?",(account,workspace,kind,rid)).fetchone():
                        continue
                    if not initial:
                        raise AuthorityUnavailable("Committed work has no capacity reservation. Reconcile the admission ledger before dispatch.")
                    reservation=data.get("request_id") or rid
                    key=(account,workspace,kind,reservation)
                    cx.execute("INSERT INTO admission_slots(account,workspace,kind,version,reservation_id,run_id,state,new_run) VALUES (?,?,?,?,?,?,?,1)",
                               (account,workspace,kind,version,reservation,rid,"active" if data["active"] else "inactive"))
                    self._event(cx,key,"initial snapshot")
                if kind=="legacy":
                    for rid,data in actual.items():
                        if data.get("request_id"):
                            existing=cx.execute("SELECT digest,status,run_id FROM admission_requests WHERE account=? AND workspace=? AND request_id=?",(account,workspace,data["request_id"])).fetchone()
                            if existing and (existing["status"]=="rejected" or existing["digest"]!=data["digest"] or existing["run_id"] not in (None,rid)):
                                raise AuthorityUnavailable("Submission identity conflicts with retained work. Dispatch is held.")
                            if not existing:
                                cx.execute("INSERT INTO admission_requests(account,workspace,request_id,digest,status,run_id) VALUES (?,?,?,?,'admitted',?)",(account,workspace,data["request_id"],data["digest"],rid))
                            elif existing["status"]=="pending":
                                cx.execute("UPDATE admission_requests SET status='admitted',run_id=? WHERE account=? AND workspace=? AND request_id=?",(rid,account,workspace,data["request_id"]))
        self._health.pop((account,workspace),None)

    def sync_workspace(self,member,workspace,store):
        with self.guard():
            self.bootstrap()
            self._sync_workspace(member,workspace,store)

    def require_slot(self,member,workspace,run_id,*,kind="legacy",version=1):
        self.validate()
        with self.root.tx(False) as cx:
            row=cx.execute("SELECT state,version FROM admission_slots WHERE account=? AND workspace=? AND kind=? AND run_id=?",
                           (self._account(member),workspace,kind,run_id)).fetchone()
        if row is None or row["version"]!=version or row["state"] not in ("active","pending"):
            raise AuthorityUnavailable("This run has no active global capacity reservation. New dispatch is stopped.")

    def refresh(self):
        with self.guard():
            self.bootstrap()
            # Inventory exposes each loader separately so one unavailable
            # account cannot prevent visiting healthy accounts after bootstrap.
            def skip(member,workspace):
                state=self._health.get((self._account(member),workspace))
                return bool(state and time.monotonic()<state["retry_at"])
            for member,workspace,load in self.inventory(loaders=True,skip=skip):
                try:
                    self._sync_workspace(member,workspace,load())
                except AuthorityUnavailable:
                    raise
                except (Conflict,sqlite3.Error,OSError) as error:
                    key=(self._account(member),workspace)
                    if key not in self._health:
                        logging.warning("Capacity retained for an unavailable workspace (%s)",type(error).__name__)
                    count=self._health.get(key,{}).get("failures",0)+1
                    self._health[key]={"failures":count,"retry_at":time.monotonic()+min(60,2**min(count,6))}

    @contextmanager
    def slot(self,member,workspace_id,reservation_id,*,kind="legacy",version=1,hosted=False,new_run=False,run_id=None):
        if not REQUEST.fullmatch(reservation_id) or (run_id is not None and not REQUEST.fullmatch(run_id)):
            raise ValueError("A valid admission identifier is required.")
        if (kind,version) not in self._kinds:
            raise AuthorityUnavailable("The capacity contract for this queue is unavailable.")
        account=self._account(member)
        with self.guard():
            self.refresh()
            with self.root.tx() as cx:
                old=None
                if run_id:
                    old=cx.execute("SELECT * FROM admission_slots WHERE account=? AND workspace=? AND kind=? AND run_id=?",(account,workspace_id,kind,run_id)).fetchone()
                if old is None:
                    old=cx.execute("SELECT * FROM admission_slots WHERE account=? AND workspace=? AND kind=? AND reservation_id=?",(account,workspace_id,kind,reservation_id)).fetchone()
                key=(account,workspace_id,kind,old["reservation_id"] if old else reservation_id)
                if old is None and not new_run:
                    raise Conflict("Only an admitted run can reserve recovery capacity.")
                if old and (old["state"]=="rejected" or old["version"]!=version):
                    raise Conflict("That admission was definitively rejected. Review the outcome before starting a new request.")
                active=cx.execute("SELECT count(*) FROM admission_slots WHERE state IN ('pending','active')").fetchone()[0]
                own_active=cx.execute("SELECT count(*) FROM admission_slots WHERE account=? AND state IN ('pending','active')",(account,)).fetchone()[0]
                own_total=cx.execute("SELECT count(*) FROM admission_slots WHERE account=? AND state!='rejected'",(account,)).fetchone()[0]
                occupied=bool(old and old["state"] in ("pending","active"))
                if hosted and own_active-int(occupied)>0:
                    raise Conflict("Finish your active Short before queueing another.")
                if hosted and active-int(occupied)>=MAX_HOSTED_PENDING:
                    raise Conflict("The studio is at its generation limit. Try again later.")
                if hosted and new_run and old is None and own_total>=MAX_ACCOUNT_RUNS:
                    raise Conflict("This account has reached its saved-run limit.")
                if old:
                    cx.execute("UPDATE admission_slots SET state='pending',updated=unixepoch() WHERE account=? AND workspace=? AND kind=? AND reservation_id=?",key)
                else:
                    cx.execute("INSERT INTO admission_slots(account,workspace,kind,version,reservation_id,run_id,state,new_run) VALUES (?,?,?,?,?,?,'pending',?)",(account,workspace_id,kind,version,reservation_id,run_id,int(new_run)))
                self._event(cx,key,"reserved capacity")
            # Exceptions and process death leave a conservative durable slot.
            yield Ticket(self,key)

    def lookup(self,member,workspace,request_id,*,scope=None):
        account=self._account(member)
        self.validate()
        with self.root.tx(False) as cx:
            row=cx.execute("SELECT * FROM admission_requests WHERE account=? AND workspace=? AND request_id=?",(account,workspace,request_id)).fetchone()
        status=(row["status"] if row else "unknown")
        return {"id":row["run_id"] if row and status=="admitted" else None,
                "admission":{"status":"unknown" if status=="pending" else status,"safe_to_start_new":status=="rejected",
                             "request_id":request_id,"workspace_scope":scope or workspace,
                             "reason_code":row["reason"] if row else "OUTCOME_UNKNOWN"}}

    def _reject(self,member,workspace,request_id,message,status,reason):
        account=self._account(member)
        with self.root.tx() as cx:
            cx.execute("UPDATE admission_requests SET status='rejected',message=?,http_status=?,reason=? WHERE account=? AND workspace=? AND request_id=? AND status='pending'",(message,status,reason,account,workspace,request_id))
            cx.execute("UPDATE admission_slots SET state='rejected',updated=unixepoch() WHERE account=? AND workspace=? AND kind='legacy' AND reservation_id=? AND run_id IS NULL",(account,workspace,request_id))
            self._event(cx,(account,workspace,"legacy",request_id),"definitive non-admission: "+reason)

    def submit(self,member,workspace,store,payload,create,*,hosted=False,scope=None):
        request_id=payload.get("request_id")
        if not isinstance(request_id,str) or not REQUEST.fullmatch(request_id):
            raise ValueError("Missing or invalid submission identifier.")
        digest=request_digest(payload)
        account=self._account(member)
        with self.guard():
            self.refresh()
            self._sync_workspace(member,workspace,store)
            with self.root.tx(False) as cx:
                previous=cx.execute("SELECT * FROM admission_requests WHERE account=? AND workspace=? AND request_id=?",(account,workspace,request_id)).fetchone()
            if previous:
                if previous["digest"]!=digest:
                    raise AdmissionError("That submission identifier was used for different settings.",outcome=self.lookup(member,workspace,request_id,scope=scope))
                if previous["status"]=="admitted":
                    return self.lookup(member,workspace,request_id,scope=scope)
                if previous["status"]=="pending":
                    # refresh already adopted every provably committed local
                    # submission while this exclusive writer fence was held.
                    self._reject(member,workspace,request_id,"The earlier request stopped before admission. Review your settings and start a new request.",409,"INTERRUPTED_BEFORE_ADMISSION")
                outcome=self.lookup(member,workspace,request_id,scope=scope)
                raise AdmissionError(previous["message"] or "This request was not admitted. Correct the settings and start a new request.",status=previous["http_status"] or 409,outcome=outcome)
            with self.root.tx() as cx:
                cx.execute("INSERT INTO admission_requests(account,workspace,request_id,digest,status) VALUES (?,?,?,?,'pending')",(account,workspace,request_id,digest))
            try:
                with self.slot(member,workspace,request_id,hosted=hosted,new_run=True) as ticket:
                    rid=create()
                    ticket.confirm(run_id=rid,active=True)
                with self.root.tx() as cx:
                    cx.execute("UPDATE admission_requests SET status='admitted',run_id=? WHERE account=? AND workspace=? AND request_id=? AND status='pending'",(rid,account,workspace,request_id))
            except AuthorityUnavailable:
                raise
            except (Conflict,ValueError) as error:
                # Check the local commit before making a terminal claim. An
                # exception after commit must recover the original run.
                self._sync_workspace(member,workspace,store)
                outcome=self.lookup(member,workspace,request_id,scope=scope)
                if outcome["id"]:
                    return outcome
                status=400 if isinstance(error,ValueError) and not isinstance(error,ProviderSettingsError) else 409
                self._reject(member,workspace,request_id,str(error),status,"NOT_ADMITTED")
                raise AdmissionError(str(error),status=status,outcome=self.lookup(member,workspace,request_id,scope=scope)) from None
            except (OSError,sqlite3.Error):
                raise AdmissionError("The admission outcome is not yet known. Keep this request ID and check again.",status=503,outcome=self.lookup(member,workspace,request_id,scope=scope)) from None
            return self.lookup(member,workspace,request_id,scope=scope)
