"""Account-wide budget coordination for separate SQLite workspace files."""
from contextlib import closing, contextmanager
import fcntl
import os
from pathlib import Path
import re
import sqlite3

_WORKSPACE = re.compile(r"[a-f0-9]{32}")


class AccountBudget:
    def __init__(self, account_root):
        self.root = Path(account_root).resolve()

    @contextmanager
    def guard(self):
        # Acquire before BEGIN IMMEDIATE. No provider call is held under this lock.
        fd = os.open(self.root / "account-budget.lock",
                     os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    @staticmethod
    def _read(path):
        return closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=10))

    def _ids(self, current, cx):
        account = self.root/"studio.sqlite3"
        if account == current:
            return [row[0] for row in cx.execute("SELECT id FROM owner_workspaces")]
        with self._read(account) as catalog:
            return [row[0] for row in catalog.execute("SELECT id FROM owner_workspaces")]

    def other_exposure(self, current, cx, window):
        total = 0
        for work in self._ids(current,cx):
            if work == "default":
                path = self.root/"studio.sqlite3"
            elif _WORKSPACE.fullmatch(work):
                path = self.root/"owner-workspaces"/work/"studio.sqlite3"
            else:
                raise RuntimeError("Unrecognized workspace in the account budget catalog.")
            if path == current or not path.exists():
                # A newly created catalog entry has no exposure until its DB exists.
                continue
            if path.resolve() != path:
                raise RuntimeError("Workspace budget database must not be a symlink.")
            with self._read(path) as other:
                total += other.execute(
                    "SELECT coalesce(sum(ceiling),0) FROM all_exposure "
                    "WHERE created>=? OR disposition='reserved'", (window,)
                ).fetchone()[0]
        return total
