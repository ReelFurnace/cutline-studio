"""Account-local workspaces and deliberately bounded hosted beta admission."""
from contextlib import contextmanager, nullcontext
import logging
import re
import sqlite3
import threading

from .db import Conflict, Store
from .workspaces import DEFAULT, Workspaces

MAX_ACCOUNT_RUNS = 24
MAX_HOSTED_PENDING = 6


class Tenants:
    def __init__(self, root, owner_workspaces):
        self.root, self.owner_workspaces = root, owner_workspaces
        self._catalogs = {}
        self._cache_lock = threading.Lock()
        self._admission = threading.Lock()
        self._reported_unavailable=set()
        with root.tx() as cx:
            cx.execute("CREATE TABLE IF NOT EXISTS initialized_account_store (id TEXT PRIMARY KEY)")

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
        for member in (None,*members):
            try:
                catalog=self.workspaces(member)
                entries=[(member,row["id"],catalog.store(row["id"])) for row in catalog.list()]
            except (Conflict, sqlite3.Error, OSError):
                if not skip_unavailable:
                    raise Conflict("Saved account data is unavailable. No new Short was queued.") from None
                if member not in self._reported_unavailable:
                    logging.warning("Skipped a workspace account with unavailable data.")
                    self._reported_unavailable.add(member)
                continue
            self._reported_unavailable.discard(member)
            yield from entries

    @staticmethod
    def needs_onboarding(catalog):
        with catalog.store(DEFAULT).tx(False) as cx:
            return cx.execute("SELECT 1 FROM workspace_settings WHERE singleton=1 AND trim(brief)<>''").fetchone() is None

    @contextmanager
    def admit(self, member, members, store, *, request_id=None, new_run=False, hosted=False):
        with (self._admission if hosted else nullcontext()):
            if not hosted:
                yield
                return
            if new_run and isinstance(request_id,str):
                with store.tx(False) as cx:
                    existing=cx.execute("SELECT 1 FROM submissions WHERE request_id=?",(request_id,)).fetchone()
                if existing:
                    yield
                    return
            queued, own_queued, own_total = 0,0,0
            for account,_,workspace in self.worklist(members()):
                with workspace.tx(False) as cx:
                    total,count=cx.execute("""SELECT count(*),
                      count(CASE WHEN state IN ('queued','running') THEN 1 END) FROM runs""").fetchone()
                queued+=count
                if account==member:
                    own_queued+=count
                    own_total+=total
            if own_queued:
                raise Conflict("Finish your active Short before queueing another.")
            if queued>=MAX_HOSTED_PENDING:
                raise Conflict("The studio is at its generation limit. Try again later.")
            if new_run and own_total>=MAX_ACCOUNT_RUNS:
                raise Conflict("This account has reached its saved-run limit.")
            yield

