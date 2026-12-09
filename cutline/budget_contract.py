"""Versioned purchase boundaries that incompatible SQLite writers cannot use.

The file epoch survives a database-only restore. It is not a provider receipt
journal or permission to restore a complete older data volume. Deployment keeps
its own protected epoch outside that volume.
"""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import sqlite3
import stat

VERSION = 1
TABLE = "cutline_budget_contract"
MARKER = "budget-contract-v1"
MARKER_CONTENT = b"1\n"
UNAVAILABLE = "The spending writer contract is unavailable or incompatible. New purchases are held; restore compatible evidence."

LEGACY_EXPOSURE_SQL = """CREATE VIEW all_exposure AS
 SELECT run_id,step,ceiling,disposition,created FROM budget_records
 UNION ALL
 SELECT run_id,step,ceiling,'exposure' AS disposition,created FROM replaced_attempts
 UNION ALL
 SELECT run_id,step,ceiling,'exposure' AS disposition,created FROM replaced_narration_attempts
 UNION ALL
 SELECT run_id,step,ceiling,'exposure' AS disposition,created FROM replaced_script_attempts"""
EXPOSURE_SQL = LEGACY_EXPOSURE_SQL + """
 UNION ALL
 SELECT run_id,attempt_id AS step,ceiling,disposition,
        coalesce(billing_at,created) AS created FROM v3_spend_reservations"""

_BASE_TABLES = frozenset(("runs", "steps", "submissions", "budget_records", "events",
    "replaced_attempts", "replaced_narration_attempts", "replaced_script_attempts", "workspace_settings"))
_V3_TABLES = frozenset(("v3_spend_reservations", "v3_spend_events", "v3_spend_evidence", "v3_spend_holds"))


class BudgetContractError(Exception):
    pass


def _sql(value):
    # Only compare known SQL authored here; never accept a substring match that
    # could hide a WHERE 0 clause or a changed accounting union.
    return re.sub(r"\s+", " ", value.strip().rstrip(";")).strip() if isinstance(value, str) else None


def _trigger(name, event, table, when=""):
    return (f"CREATE TRIGGER {name} BEFORE {event} ON {table} "
            + (f"WHEN {when} " if when else "")
            + "BEGIN SELECT CASE WHEN coalesce(cutline_writer_contract(),0)!=1 OR "
              "NOT EXISTS(SELECT 1 FROM cutline_budget_contract WHERE singleton=1 AND version=1) "
              "THEN RAISE(ABORT,'A compatible spending writer is required') END; END")


TRIGGERS = {
    "cutline_budget_contract_no_insert": "CREATE TRIGGER cutline_budget_contract_no_insert BEFORE INSERT ON cutline_budget_contract BEGIN SELECT RAISE(ABORT,'The spending contract is immutable'); END",
    "cutline_budget_contract_no_update": "CREATE TRIGGER cutline_budget_contract_no_update BEFORE UPDATE ON cutline_budget_contract BEGIN SELECT RAISE(ABORT,'The spending contract is immutable'); END",
    "cutline_budget_contract_no_delete": "CREATE TRIGGER cutline_budget_contract_no_delete BEFORE DELETE ON cutline_budget_contract BEGIN SELECT RAISE(ABORT,'The spending contract is immutable'); END",
    "cutline_budget_legacy_reserve": _trigger("cutline_budget_legacy_reserve", "INSERT", "budget_records"),
    "cutline_budget_suggestion_reserve": _trigger("cutline_budget_suggestion_reserve", "INSERT", "account_suggestion_spend"),
    "cutline_budget_v3_reserve": _trigger("cutline_budget_v3_reserve", "INSERT", "v3_spend_reservations"),
    # SQLite resolves functions even when a trigger's WHEN is false. Keep the
    # connection-local function at the purchase INSERT above: every supported
    # historical paid dispatch reserves there in the same transaction. A
    # function on UPDATE state would also break accepted -> done recovery in
    # the old Engine. This structural guard also rejects unpriced paid work.
    "cutline_budget_legacy_dispatch": "CREATE TRIGGER cutline_budget_legacy_dispatch BEFORE UPDATE OF state ON steps "
        "WHEN NEW.state='dispatching' AND OLD.state!='dispatching' AND NEW.provider IS NOT NULL "
        "BEGIN SELECT CASE WHEN NEW.ceiling<=0 OR NOT EXISTS "
        "(SELECT 1 FROM budget_records WHERE run_id=NEW.run_id AND step=NEW.name "
        "AND ceiling=NEW.ceiling AND disposition='reserved') "
        "THEN RAISE(ABORT,'A paid step cannot dispatch without a positive reserved purchase') END; END",
    "cutline_budget_legacy_insert_dispatch": "CREATE TRIGGER cutline_budget_legacy_insert_dispatch BEFORE INSERT ON steps "
        "WHEN NEW.state='dispatching' BEGIN SELECT RAISE(ABORT,'Dispatch must reserve an existing step'); END",
    "cutline_budget_v3_dispatch": _trigger("cutline_budget_v3_dispatch", "UPDATE OF state", "v3_spend_reservations", "NEW.state='dispatching' AND OLD.state!='dispatching'"),
}


def register_writer(cx):
    # Connection local: an older process does not acquire this ability merely
    # by opening a database that a newer application has migrated.
    cx.create_function("cutline_writer_contract", 0, lambda: VERSION, deterministic=True)


def _marker(root):
    path = Path(root) / MARKER
    try:
        if not os.path.lexists(path):
            return False
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode) or os.read(fd, 16) != MARKER_CONTENT:
                raise BudgetContractError(UNAVAILABLE)
        finally:
            os.close(fd)
        return True
    except OSError:
        raise BudgetContractError(UNAVAILABLE) from None


@contextmanager
def installation_lock(root):
    fd = None
    try:
        fd = os.open(Path(root) / "budget-contract.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Invalid installation lock")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    except OSError:
        raise BudgetContractError(UNAVAILABLE) from None
    finally:
        if fd is not None:
            os.close(fd)


def _tables(cx):
    return {row[0] for row in cx.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _view(cx):
    row = cx.execute("SELECT sql FROM sqlite_master WHERE type='view' AND name='all_exposure'").fetchone()
    return _sql(row[0]) if row else None


def validate(cx, root, *, allow_legacy=False):
    """Validate inside the same SQLite snapshot as the subsequent ledger read.

    `allow_legacy` is only for complete, genuinely pre-contract sibling stores
    while their catalog is being upgraded. A retained file epoch never permits
    that fallback, and V3 history cannot be hidden in a legacy exposure view.
    """
    try:
        tables = _tables(cx)
        marked = _marker(root)
        if TABLE not in tables:
            if marked or not allow_legacy:
                raise BudgetContractError(UNAVAILABLE)
            validate_legacy(cx, tables=tables)
            return False
        if not marked:
            raise BudgetContractError(UNAVAILABLE)
        rows = list(cx.execute("SELECT singleton,version FROM cutline_budget_contract"))
        if [tuple(row) for row in rows] != [(1, VERSION)] or _view(cx) != _sql(EXPOSURE_SQL):
            raise BudgetContractError(UNAVAILABLE)
        if not (_BASE_TABLES | _V3_TABLES) <= tables:
            raise BudgetContractError(UNAVAILABLE)
        cx.execute("SELECT ceiling,created,disposition FROM all_exposure LIMIT 0")
        try:
            cx.execute("SELECT ceiling,created,disposition FROM account_suggestion_spend LIMIT 0")
        except sqlite3.Error:
            raise BudgetContractError("The saved Gemini suggestion ledger needs to be restored.") from None
        actual = {row[0]: _sql(row[1]) for row in cx.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger'")}
        if any(actual.get(name) != _sql(statement) for name, statement in TRIGGERS.items()):
            raise BudgetContractError(UNAVAILABLE)
        return True
    except sqlite3.Error:
        raise BudgetContractError(UNAVAILABLE) from None


def validate_legacy(cx, *, tables=None, allow_empty=False):
    tables = _tables(cx) if tables is None else tables
    if not tables and allow_empty:
        return
    if not _BASE_TABLES <= tables:
        raise BudgetContractError(UNAVAILABLE)
    present = tables & _V3_TABLES
    if present and present != _V3_TABLES:
        raise BudgetContractError(UNAVAILABLE)
    expected = EXPOSURE_SQL if present else LEGACY_EXPOSURE_SQL
    if _view(cx) != _sql(expected):
        raise BudgetContractError(UNAVAILABLE)
    cx.execute("SELECT ceiling,created,disposition FROM all_exposure LIMIT 0")
    if "suggestion_ledger_version" in tables and "account_suggestion_spend" not in tables:
        raise BudgetContractError("The saved Gemini suggestion ledger needs to be restored.")


def begin_install(cx, root):
    """Return whether a recognized pre-contract store requires installation.

    The caller holds an exclusive migration lock and BEGIN IMMEDIATE. A file
    epoch is fsynced first, so process death cannot look like an untouched empty
    authority on restart. A failed installation needs deliberate forward repair.
    """
    tables = _tables(cx)
    if TABLE in tables or _marker(root):
        validate(cx, root)
        return False
    try:
        validate_legacy(cx, tables=tables, allow_empty=True)
        path = Path(root) / MARKER
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.write(fd, MARKER_CONTENT)
            os.fsync(fd)
        finally:
            os.close(fd)
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return True
    except (OSError, sqlite3.Error):
        raise BudgetContractError(UNAVAILABLE) from None


def execute_schema(cx, text):
    """Keep the existing schema script inside the caller's one transaction."""
    statement = ""
    for line in text.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            # schema.sql no longer owns transaction boundaries.
            cx.execute(statement)
            statement = ""
    if statement.strip():
        raise BudgetContractError("The bundled schema is incomplete.")


def finish_install(cx, root):
    cx.execute("CREATE TABLE cutline_budget_contract(singleton INTEGER PRIMARY KEY CHECK(singleton=1),version INTEGER NOT NULL)")
    cx.execute("INSERT INTO cutline_budget_contract VALUES (1,?)", (VERSION,))
    for statement in TRIGGERS.values():
        cx.execute(statement)
    validate(cx, root)
