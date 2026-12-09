"""Account-wide budget coordination for separate SQLite workspace files."""
from contextlib import closing, contextmanager
import fcntl
import os
from pathlib import Path
import re
import sqlite3

from .db import Conflict
from . import budget_contract

_WORKSPACE = re.compile(r"[a-f0-9]{32}")
_LEDGER_UNAVAILABLE = "The account spending ledger is unavailable. Restore the workspace database before trying again."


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
    def require_local_path(path):
        try:
            if path.resolve() != path:
                raise Conflict(_LEDGER_UNAVAILABLE)
        except (OSError, RuntimeError) as exc:
            raise Conflict(_LEDGER_UNAVAILABLE) from exc

    @classmethod
    def require_database(cls, path):
        cls.require_local_path(path)
        if not path.is_file():
            raise Conflict(_LEDGER_UNAVAILABLE)

    @staticmethod
    @contextmanager
    def _read(path):
        try:
            AccountBudget.require_database(path)
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=10)) as db:
                # Pin schema validation and every subsequent ledger query to
                # one snapshot; an old Store can otherwise replace the view
                # between the two reads even while we hold the account lock.
                db.execute("BEGIN")
                budget_contract.validate(db, path.parent, allow_legacy=True)
                yield db
        except (sqlite3.Error, budget_contract.BudgetContractError) as exc:
            raise Conflict(_LEDGER_UNAVAILABLE) from exc

    def validate_database(self, path):
        with self._read(path) as db:
            db.execute("SELECT ceiling,created,disposition FROM all_exposure LIMIT 0")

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
                raise Conflict(_LEDGER_UNAVAILABLE)
            if path == current:
                continue
            # The catalog only publishes an initialized database. A missing old
            # entry is indistinguishable from a lost ledger, so it also blocks.
            with self._read(path) as other:
                # Older workspaces may not have a V3 table yet; an initialized
                # V3 discrepancy is an account-wide dispatch hold, not just a
                # local UI warning. Never bypass it by selecting another queue.
                if other.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                 "AND name='v3_spend_holds'").fetchone():
                    if other.execute("SELECT 1 FROM v3_spend_holds LIMIT 1").fetchone():
                        raise Conflict("Account spending is held for an audited billing discrepancy.")
                total += other.execute(
                    "SELECT coalesce(sum(ceiling),0) FROM all_exposure "
                    "WHERE created>=? OR disposition='reserved'", (window,)
                ).fetchone()[0]
        return total

    def suggestion_exposure(self, current, cx, window):
        account = self.root/"studio.sqlite3"
        sql = ("SELECT coalesce(sum(ceiling),0) FROM account_suggestion_spend "
               "WHERE created>=? OR disposition='reserved'")
        if account == current:
            return cx.execute(sql, (window,)).fetchone()[0]
        with self._read(account) as catalog:
            return catalog.execute(sql, (window,)).fetchone()[0]
