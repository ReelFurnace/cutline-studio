"""Single-owner workspace catalog. Each workspace gets a separate SQLite/artifact tree."""
from http.cookies import CookieError, SimpleCookie
import re
import sqlite3
import threading
import uuid

from .account_budget import AccountBudget
from .db import Conflict, Store

DEFAULT="default"
COOKIE="reelfurnace-workspace"
MAX_WORKSPACES=12
ID=re.compile(r"[a-f0-9]{32}")


class Workspaces:
    def __init__(self, root, *, max_workspaces=MAX_WORKSPACES):
        self.max_workspaces=max_workspaces
        self.root=root
        self.budget=AccountBudget(root.root)
        root.account_budget=self.budget
        self._cached={DEFAULT:root}
        self._lock=threading.Lock()
        with root.tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS owner_workspaces(
                id TEXT PRIMARY KEY,name TEXT NOT NULL COLLATE NOCASE UNIQUE)""")
            db.execute("INSERT OR IGNORE INTO owner_workspaces VALUES ('default','ReelFurnace')")

    def list(self):
        with self.root.tx(False) as db:
            result=[dict(row) for row in db.execute("SELECT id,name FROM owner_workspaces ORDER BY rowid")]
        for item in result:
            item["name"]=self.store(item["id"]).workspace()["name"]
        return result

    def active(self, header):
        try:
            cookies=SimpleCookie(header if len(header)<=16384 else "")
        except CookieError:
            return DEFAULT
        item=cookies.get(COOKIE)
        if not item or not ID.fullmatch(item.value):
            return DEFAULT
        with self.root.tx(False) as db:
            return item.value if db.execute("SELECT 1 FROM owner_workspaces WHERE id=?",(item.value,)).fetchone() else DEFAULT

    def store(self,id_):
        if id_!=DEFAULT and not (isinstance(id_,str) and ID.fullmatch(id_)):
            raise ValueError("Choose an existing workspace.")
        directory=self.root.root if id_==DEFAULT else self.root.root/"owner-workspaces"/id_
        with self._lock:
            if id_ not in self._cached:
                with self.root.tx(False) as db:
                    info=db.execute("SELECT name FROM owner_workspaces WHERE id=?",(id_,)).fetchone()
                if not info:
                    raise ValueError("Choose an existing workspace.")
                # Read before running any schema install so opening a registered
                # workspace cannot silently turn a damaged ledger into an empty one.
                self.budget.validate_database(directory/"studio.sqlite3")
                try:
                    using=Store(directory,allow_legacy_key=self.root.allow_legacy_key,require_existing=True)
                except sqlite3.Error as exc:
                    raise Conflict("The workspace database is unavailable. Restore it before trying again.") from exc
                using.account_budget=self.budget
                # A legacy store might lack custom settings; preserve explicit edits.
                with using.tx() as db:
                    db.execute("""INSERT OR IGNORE INTO workspace_settings
                                 (singleton,name,brief,voice,cap) VALUES (1,?,'','Kore',550)""",(info["name"],))
                self._cached[id_]=using
            self.budget.require_database(directory/"studio.sqlite3")
            return self._cached[id_]

    def create(self,name):
        if not isinstance(name,str) or not 1<=len(name.strip())<=80:
            raise ValueError("Enter a workspace name of up to 80 characters.")
        name=name.strip()
        id_=uuid.uuid4().hex
        directory=self.root.root/"owner-workspaces"/id_
        with self.budget.guard(), self.root.tx() as db:
            if db.execute("SELECT count(*) FROM owner_workspaces").fetchone()[0]>=self.max_workspaces:
                raise ValueError("This studio has reached its workspace limit.")
            if db.execute("SELECT 1 FROM owner_workspaces WHERE name=? COLLATE NOCASE",(name,)).fetchone():
                raise ValueError("There is already a workspace with that name.")
            # A crash can leave only an unregistered directory, never an active
            # workspace with no database. The account guard orders activation
            # with paid admissions in every workspace process.
            self.budget.require_local_path(directory)
            directory.mkdir(mode=0o700,parents=True,exist_ok=False)
            using=Store(directory,allow_legacy_key=self.root.allow_legacy_key)
            with using.tx() as workspace:
                workspace.execute("""INSERT INTO workspace_settings
                                    (singleton,name,brief,voice,cap) VALUES (1,?,'','Kore',550)""",(name,))
            self.budget.validate_database(directory/"studio.sqlite3")
            db.execute("INSERT INTO owner_workspaces VALUES (?,?)",(id_,name))
        return id_

    @staticmethod
    def cookie(id_,secure=False):
        return f"{COOKIE}={id_}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000"+("; Secure" if secure else "")
