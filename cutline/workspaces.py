"""Single-owner workspace catalog. Each workspace gets a separate SQLite/artifact tree."""
from http.cookies import CookieError, SimpleCookie
import json
import re
import sqlite3
import threading
import unicodedata
import uuid

from .account_budget import AccountBudget
from .db import Conflict, Store

DEFAULT="default"
COOKIE="reelfurnace-workspace"
MAX_WORKSPACES=12
ID=re.compile(r"[a-f0-9]{32}")


def normalized_name(value):
    """Human display is NFC; account uniqueness additionally uses Unicode casefold."""
    if not isinstance(value,str):
        raise ValueError("Enter a workspace name of up to 80 characters.")
    display=unicodedata.normalize("NFC"," ".join(value.split()))
    if not 1<=len(display)<=80 or any(unicodedata.category(c).startswith("C") for c in display):
        raise ValueError("Enter a workspace name of up to 80 visible characters.")
    return display,unicodedata.normalize("NFC",display.casefold())


class Workspaces:
    def __init__(self, root, *, max_workspaces=MAX_WORKSPACES):
        self.max_workspaces=max_workspaces
        self.root=root
        self.budget=AccountBudget(root.root)
        root.account_budget=self.budget
        self._cached={DEFAULT:root}
        self._lock=threading.Lock()
        root.workspace_catalog=self
        root.workspace_id=DEFAULT
        with root.tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS owner_workspaces(
                id TEXT PRIMARY KEY,name TEXT NOT NULL COLLATE NOCASE UNIQUE)""")
            db.execute("INSERT OR IGNORE INTO owner_workspaces(id,name) VALUES ('default','ReelFurnace')")
        self._migrate_names()

    def _migrate_names(self):
        # Only the account database becomes authoritative. Local names remain a
        # derived compatibility cache; migration never rewrites an asset tree.
        with self.budget.guard(), self.root.tx() as db:
            db.execute("CREATE TABLE IF NOT EXISTS workspace_name_version (singleton INTEGER PRIMARY KEY CHECK(singleton=1),version INTEGER NOT NULL)")
            if db.execute("SELECT 1 FROM workspace_name_version WHERE singleton=1").fetchone():
                db.execute("SELECT name_key,revision FROM owner_workspaces LIMIT 0")
                db.execute("SELECT payload FROM workspace_settings_journal LIMIT 0")
                return
            db.execute("ALTER TABLE owner_workspaces ADD COLUMN name_key TEXT")
            db.execute("ALTER TABLE owner_workspaces ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
            db.execute("CREATE TABLE workspace_settings_journal (workspace_id TEXT PRIMARY KEY REFERENCES owner_workspaces(id), revision INTEGER NOT NULL,payload TEXT NOT NULL)")
            db.execute("CREATE TABLE workspace_name_migrations (workspace_id TEXT PRIMARY KEY,previous_name TEXT NOT NULL,name TEXT NOT NULL,reason TEXT NOT NULL)")
            used=set()
            candidates=[]
            rows=list(db.execute("SELECT id,name FROM owner_workspaces ORDER BY CASE WHEN id='default' THEN 0 ELSE 1 END,id"))
            for row in rows:
                old=row["name"]
                # Preserve the former visible settings name, when readable.
                if row["id"]==DEFAULT:
                    saved=db.execute("SELECT name FROM workspace_settings WHERE singleton=1").fetchone()
                else:
                    path=self.root.root/"owner-workspaces"/row["id"]/"studio.sqlite3"
                    try:
                        with self.budget._read(path) as cx:
                            saved=cx.execute("SELECT name FROM workspace_settings WHERE singleton=1").fetchone()
                    except Conflict:
                        saved=None
                candidate=saved[0] if saved else old
                reason="settings name adopted" if saved and candidate!=old else "normalized"
                try:
                    name,key=normalized_name(candidate)
                except ValueError:
                    name,key=normalized_name("Workspace "+row["id"])
                    reason="invalid legacy name"
                candidates.append((row,name,key,reason))
            # Reserve every original normalized spelling before generating a
            # suffix, including names belonging to rows visited later. A
            # generated repair must not steal another workspace's valid name.
            original_keys={key for _,_,key,_ in candidates}
            for row,name,key,reason in candidates:
                if key in used:
                    base=name
                    attempt=1
                    while True:
                        suffix=" ("+row["id"]+(" "+str(attempt) if attempt>1 else "")+")"
                        name,key=normalized_name(base[:80-len(suffix)]+suffix)
                        if key not in used and key not in original_keys:
                            break
                        attempt+=1
                    reason="normalized duplicate disambiguated"
                used.add(key)
                # A temporary unique spelling avoids old NOCASE constraints
                # when two legacy display names have exchanged positions.
                db.execute("UPDATE owner_workspaces SET name=? WHERE id=?",("migration-"+uuid.uuid4().hex,row["id"]))
                db.execute("INSERT INTO workspace_name_migrations VALUES (?,?,?,?)",(row["id"],row["name"],name,reason))
            for row in db.execute("SELECT workspace_id,name FROM workspace_name_migrations").fetchall():
                name,key=normalized_name(row["name"])
                db.execute("UPDATE owner_workspaces SET name=?,name_key=? WHERE id=?",(name,key,row["workspace_id"]))
            db.execute("CREATE UNIQUE INDEX owner_workspaces_name_key ON owner_workspaces(name_key)")
            db.execute("INSERT INTO workspace_name_version VALUES (1,1)")

    def settings(self,id_,fallback):
        with self.root.tx(False) as db:
            row=db.execute("SELECT name FROM owner_workspaces WHERE id=?",(id_,)).fetchone()
            pending=db.execute("SELECT payload FROM workspace_settings_journal WHERE workspace_id=?",(id_,)).fetchone()
        if not row:
            raise Conflict("The workspace catalog needs to be restored.")
        value=json.loads(pending[0]) if pending else dict(fallback)
        value["name"]=row["name"]
        return value

    def recover_settings(self,id_,store):
        """Caller holds account guard; replay a committed settings command exactly."""
        with self.root.tx(False) as db:
            pending=db.execute("SELECT revision,payload FROM workspace_settings_journal WHERE workspace_id=?",(id_,)).fetchone()
        if pending:
            store._save_workspace_values(json.loads(pending["payload"]))
            with self.root.tx() as db:
                db.execute("DELETE FROM workspace_settings_journal WHERE workspace_id=? AND revision=?",(id_,pending["revision"]))

    def save(self,id_,store,data):
        values=store.validate_workspace(data)
        name,key=normalized_name(values["name"])
        values["name"]=name
        with self.budget.guard():
            try:
                with self.root.tx() as db:
                    row=db.execute("SELECT revision FROM owner_workspaces WHERE id=?",(id_,)).fetchone()
                    if not row:
                        raise Conflict("Choose an existing workspace.")
                    revision=row[0]+1
                    db.execute("UPDATE owner_workspaces SET name=?,name_key=?,revision=? WHERE id=?",(name,key,revision,id_))
                    # A crash after this commit is deterministic: both reads
                    # and recovery use this command, never the stale cache.
                    db.execute("INSERT INTO workspace_settings_journal VALUES (?,?,?) ON CONFLICT(workspace_id) DO UPDATE SET revision=excluded.revision,payload=excluded.payload",(id_,revision,json.dumps(values)))
            except sqlite3.IntegrityError:
                raise ValueError("There is already a workspace with that name.") from None
            self.recover_settings(id_,store)

    def list(self,*,timeout=10):
        with self.root.tx(False,timeout=timeout) as db:
            result=[dict(row) for row in db.execute("SELECT id,name FROM owner_workspaces ORDER BY rowid")]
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
                using.workspace_catalog=self
                using.workspace_id=id_
                # A legacy store might lack custom settings; preserve explicit edits.
                with using.tx() as db:
                    db.execute("""INSERT OR IGNORE INTO workspace_settings
                                 (singleton,name,brief,voice,cap) VALUES (1,?,'','Kore',550)""",(info["name"],))
                self._cached[id_]=using
            self.budget.require_database(directory/"studio.sqlite3")
            return self._cached[id_]

    def create(self,name):
        name,key=normalized_name(name)
        id_=uuid.uuid4().hex
        directory=self.root.root/"owner-workspaces"/id_
        with self.budget.guard(), self.root.tx() as db:
            if db.execute("SELECT count(*) FROM owner_workspaces").fetchone()[0]>=self.max_workspaces:
                raise ValueError("This studio has reached its workspace limit.")
            if db.execute("SELECT 1 FROM owner_workspaces WHERE name_key=?",(key,)).fetchone():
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
            db.execute("INSERT INTO owner_workspaces(id,name,name_key) VALUES (?,?,?)",(id_,name,key))
        return id_

    @staticmethod
    def cookie(id_,secure=False):
        return f"{COOKIE}={id_}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000"+("; Secure" if secure else "")
