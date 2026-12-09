"""Account-local workspaces and deliberately bounded hosted beta admission."""
from contextlib import contextmanager
import logging
import re
import sqlite3
import threading

from .db import Conflict, Store
from .workspaces import DEFAULT, Workspaces
from .admission import AdmissionIndex, MAX_ACCOUNT_RUNS, MAX_HOSTED_PENDING


class Tenants:
    def __init__(self, root, owner_workspaces, *, members=lambda:(), hosted=False):
        self.root, self.owner_workspaces = root, owner_workspaces
        self.members,self.hosted=members,hosted
        self._catalogs = {}
        self._cache_lock = threading.Lock()
        self._reported_unavailable=set()
        with root.tx() as cx:
            cx.execute("CREATE TABLE IF NOT EXISTS initialized_account_store (id TEXT PRIMARY KEY)")
        self.admission=AdmissionIndex(root,self.inventory)

    def workspaces(self, member):
        if member is None:
            return self.owner_workspaces
        if not re.fullmatch(r"[0-9a-f]{32}",member):
            raise ValueError("The account session is invalid.")
        with self._cache_lock:
            if member not in self._catalogs:
                directory=self.root.root/"members"/member
                # An initialized account must never be mistaken for a new signup
                # if its directory (including budgets) is lost.
                with self.root.tx() as cx:
                    known=cx.execute("SELECT 1 FROM initialized_account_store WHERE id=?",(member,)).fetchone()
                    root=Store(directory,allow_legacy_key=False,require_existing=bool(known or directory.exists()))
                    catalog=Workspaces(root)
                    cx.execute("INSERT OR IGNORE INTO initialized_account_store VALUES (?)",(member,))
                self._catalogs[member]=catalog
            return self._catalogs[member]

    def worklist(self, members, *, skip_unavailable=False):
        for member,workspace,load in self.references(members):
            try:
                store=load()
            except (Conflict, sqlite3.Error, OSError):
                if not skip_unavailable:
                    raise Conflict("Saved account data is unavailable. No new Short was queued.") from None
                if (member,workspace) not in self._reported_unavailable:
                    logging.warning("Skipped a workspace account with unavailable data.")
                    self._reported_unavailable.add((member,workspace))
                continue
            self._reported_unavailable.discard((member,workspace))
            yield member,workspace,store

    def account_ids(self,members=None):
        with self.root.tx(False) as cx:
            saved={r[0] for r in cx.execute("SELECT id FROM initialized_account_store")}
        accounts=saved|set(self.members() if members is None else members)
        return (None,*sorted(accounts))

    def references(self,members=None,*,skip=None):
        for member in self.account_ids(members):
            if skip and skip(member,DEFAULT):
                continue
            try:
                catalog=self.workspaces(member)
                entries=catalog.list(timeout=0.1)
            except (Conflict,sqlite3.Error,OSError) as error:
                def unavailable(error=error):
                    raise Conflict("Saved account data is unavailable.") from error
                yield member,DEFAULT,unavailable
                continue
            for row in entries:
                if skip and skip(member,row["id"]):
                    continue
                yield member,row["id"],lambda catalog=catalog,wid=row["id"]:catalog.store(wid)

    def inventory(self,*,loaders=False,skip=None):
        for member,workspace,load in self.references(skip=skip):
            yield member,workspace,load if loaders else load()

    @staticmethod
    def needs_onboarding(catalog):
        with catalog.store(DEFAULT).tx(False) as cx:
            return cx.execute("SELECT 1 FROM workspace_settings WHERE singleton=1 AND trim(brief)<>''").fetchone() is None

    @contextmanager
    def admit(self, member, members, store, *, request_id=None, new_run=False, hosted=False,run_id=None,kind="legacy",version=1):
        with self.admission.slot(member,store.workspace_id,request_id or run_id,
                                 kind=kind,version=version,hosted=hosted,new_run=new_run,run_id=run_id) as ticket:
            yield ticket

