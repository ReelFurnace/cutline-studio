"""Account-local workspaces and deliberately bounded hosted beta admission."""
from contextlib import contextmanager, nullcontext
import re
import threading

from .db import Conflict, Store
from .workspaces import DEFAULT, Workspaces

MAX_MEMBER_WORKSPACES = 3
MAX_MEMBER_RUNS = 24
MAX_HOSTED_PENDING = 6


class Tenants:
    def __init__(self, root, owner_workspaces):
        self.root, self.owner_workspaces = root, owner_workspaces
        self._catalogs = {}
        self._cache_lock = threading.Lock()
        self._admission = threading.Lock()

    def workspaces(self, member):
        if member is None:
            return self.owner_workspaces
        if not re.fullmatch(r"[0-9a-f]{32}",member):
            raise ValueError("The account session is invalid.")
        with self._cache_lock:
            if member not in self._catalogs:
                root=Store(self.root.root/"members"/member,allow_legacy_key=False)
                self._catalogs[member]=Workspaces(root,max_workspaces=MAX_MEMBER_WORKSPACES)
            return self._catalogs[member]

    def worklist(self, members):
        for member in (None,*members):
            catalog=self.workspaces(member)
            for row in catalog.list():
                yield member,row["id"],catalog.store(row["id"])

    @staticmethod
    def needs_onboarding(catalog):
        with catalog.store(DEFAULT).tx(False) as cx:
            return cx.execute("SELECT 1 FROM workspace_settings WHERE singleton=1 AND trim(brief)<>''").fetchone() is None

    @contextmanager
    def admit(self, member, members, store, *, request_id=None, new_run=False):
        with (self._admission if member is not None else nullcontext()):
            if member is None:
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
                if account is None:
                    continue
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
            if new_run and own_total>=MAX_MEMBER_RUNS:
                raise Conflict("This account has reached the hosted beta’s saved-run limit.")
            yield
