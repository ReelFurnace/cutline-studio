"""Versioned asset-row immutability and an explicit offline additive upgrade.

Normal construction never repairs an existing graph. The opt-in upgrade only
adds its known INSERT collision guard after checking the exact predecessor
schema, quiescence, scoped rows, and bounded artifact bytes against a reviewed
inventory digest. It does not rewrite historical records or media.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from ..db import Conflict
from .execution import TrustedScope, canonical

GRAPH_TABLES = frozenset(("v3_workspace", "v3_execution_revisions", "v3_runs", "v3_nodes",
                          "v3_attempts", "v3_assets", "v3_events"))
GUARD_NAME = "v3_assets_no_replace_v1"
GUARD_SQL = ("CREATE TRIGGER " + GUARD_NAME + " BEFORE INSERT ON v3_assets "
    "WHEN EXISTS (SELECT 1 FROM v3_assets WHERE rowid=NEW.rowid OR revision_id=NEW.revision_id "
    "OR relative_path=NEW.relative_path OR (NEW.producer_attempt_id IS NOT NULL "
    "AND producer_attempt_id=NEW.producer_attempt_id)) "
    "BEGIN SELECT RAISE(ABORT,'V3 asset history cannot be replaced'); END")
HOLD = "The saved V3 asset-history contract is unavailable or incompatible. Preserve history and use a reviewed offline upgrade."
MAX_INVENTORY_ASSETS = 4096
MAX_INVENTORY_BYTES = 8 * 1024 * 1024 * 1024
MAX_GRAPH_ROWS = 50000
MAX_ROW_BYTES = 2 * 1024 * 1024


def _require(value):
    if not value:
        raise Conflict(HOLD)


def _sql(value):
    return " ".join(value.replace("IF NOT EXISTS ", "").strip().rstrip(";").split()) if value else None


def _expected_graph():
    # Resolve lazily to avoid a module cycle during V3Store construction. These
    # are the exact published predecessor statements, not a permissive parser.
    from .store import _DDL, _GRAPH_GUARDS
    result = {}
    for statement in (*_DDL, *_GRAPH_GUARDS):
        normalized = _sql(statement)
        match = re.match(r"CREATE (?:UNIQUE )?(TABLE|INDEX|TRIGGER) ([a-z0-9_]+) ", normalized)
        _require(match is not None)
        result[match[2]] = (match[1].lower(), normalized)
    for table, count in (("v3_execution_revisions", 1), ("v3_runs", 2), ("v3_nodes", 1),
                         ("v3_attempts", 1), ("v3_assets", 2)):
        for number in range(1, count + 1):
            result[f"sqlite_autoindex_{table}_{number}"] = ("index", None)
    return result


def _objects(cx, *, graph=False):
    names = GRAPH_TABLES if graph else {"v3_assets"}
    placeholders = ",".join("?" for _ in names)
    return {row["name"]: (row["type"], _sql(row["sql"])) for row in cx.execute(
        "SELECT name,type,sql FROM sqlite_master WHERE tbl_name IN (" + placeholders + ") "
        "OR name GLOB 'v3_assets*' OR name='v3_asset_attempt'", tuple(sorted(names)))}


def _asset_expected():
    names = {"v3_assets", "v3_asset_attempt", "v3_assets_no_update", "v3_assets_no_delete",
             "sqlite_autoindex_v3_assets_1", "sqlite_autoindex_v3_assets_2"}
    expected = {name: value for name, value in _expected_graph().items() if name in names}
    expected[GUARD_NAME] = ("trigger", _sql(GUARD_SQL))
    return expected


def existing_graph(cx):
    """Return fresh/complete; partial graph objects are never bootstrapped."""
    objects = {row["name"]: row["type"] for row in cx.execute("SELECT name,type FROM sqlite_master")}
    if not GRAPH_TABLES & objects.keys():
        _require(not any(name.startswith("v3_assets") or name == "v3_asset_attempt" for name in objects))
        return False
    _require(all(objects.get(name) == "table" for name in GRAPH_TABLES))
    return True


def validate(cx):
    try:
        _require(existing_graph(cx) and _objects(cx) == _asset_expected())
    except sqlite3.Error:
        raise Conflict(HOLD) from None


def install_fresh(cx):
    """Only called inside the transaction that creates an absent graph."""
    cx.execute(GUARD_SQL)
    validate(cx)


def _predecessor(cx, scope):
    _require(isinstance(scope, TrustedScope) and existing_graph(cx))
    expected = _expected_graph()
    found = _objects(cx, graph=True)
    current = {**expected, GUARD_NAME: ("trigger", _sql(GUARD_SQL))}
    _require(found == expected or found == current)
    _require([tuple(row) for row in cx.execute(
        "SELECT singleton,account_id,workspace_id,schema_version FROM v3_workspace")] ==
        [(1, scope.account_id, scope.workspace_id, 1)])
    _require(not cx.execute("PRAGMA foreign_key_check").fetchone())
    return found == current


def validate_constructor(cx, scope):
    """Reopening a graph validates its known shape without running any DDL."""
    try:
        _require(_predecessor(cx, scope))
    except sqlite3.Error:
        raise Conflict(HOLD) from None


def _states(cx, table, column, allowed, busy):
    values = {row[0] for row in cx.execute("SELECT DISTINCT " + column + " FROM " + table)}
    _require(values <= allowed and not values & busy)


def _quiescent(cx):
    _states(cx, "runs", "state", {"queued", "running", "hold", "review", "approved"}, {"queued", "running"})
    _states(cx, "steps", "state", {"ready", "dispatching", "accepted", "done", "uncertain", "retryable", "rejected"},
            {"dispatching", "accepted", "uncertain"})
    _states(cx, "v3_runs", "state", {"queued", "running", "hold", "review", "cancelled"}, {"queued", "running"})
    _states(cx, "v3_nodes", "state", {"pending", "running", "dispatching", "accepted", "uncertain", "done", "failed", "cancelled"},
            {"running", "dispatching", "accepted", "uncertain"})
    _states(cx, "v3_attempts", "state", {"running", "dispatching", "accepted", "uncertain", "completed", "failed", "interrupted"},
            {"running", "dispatching", "accepted", "uncertain"})
    _require(not cx.execute("SELECT 1 FROM v3_attempts WHERE receipt IS NOT NULL AND state!='completed' LIMIT 1").fetchone())
    tables = {row[0] for row in cx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "v3_spend_reservations" in tables:
        _states(cx, "v3_spend_reservations", "state",
                {"prepared", "dispatching", "accepted", "uncertain", "settled", "released", "corrected"},
                {"prepared", "dispatching", "accepted", "uncertain"})
    if "v3_provider_attempts" in tables:
        _states(cx, "v3_provider_attempts", "phase",
                {"prepared", "dispatching", "accepted", "completed", "failed", "cancelled", "uncertain", "hold", "downloaded", "rejected"},
                {"prepared", "dispatching", "accepted", "completed", "failed", "cancelled", "uncertain", "hold"})


@contextmanager
def _offline_locks(root):
    descriptors = []
    try:
        for relative in ("v3-worker.lock", "v3-provider.lock", "v3/work/continuity-review.lock"):
            path = Path(root) / relative
            if not os.path.lexists(path):
                continue
            _require(path.resolve() == path)
            fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
            descriptors.append(fd)
            _require(stat.S_ISREG(os.fstat(fd).st_mode))
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def _file_digest(root, row):
    from .assets import AssetStore, MAX_ASSET_BYTES, _ASSET_ID, _EXTENSIONS, _PROVENANCE, _REVISION
    _require(type(row["revision_id"]) is str and _REVISION.fullmatch(row["revision_id"])
             and type(row["asset_id"]) is str and _ASSET_ID.fullmatch(row["asset_id"])
             and row["kind"] in _EXTENSIONS and row["provenance"] in _PROVENANCE
             and type(row["sha256"]) is str and re.fullmatch(r"[a-f0-9]{64}", row["sha256"])
             and type(row["size_bytes"]) is int and 0 < row["size_bytes"] <= MAX_ASSET_BYTES
             and type(row["metadata_json"]) is str and len(row["metadata_json"]) <= 262144)
    metadata = json.loads(row["metadata_json"])
    _require(AssetStore._metadata(row["kind"], metadata) == row["metadata_json"])
    relative = "v3/assets/" + row["revision_id"] + _EXTENSIONS[row["kind"]]
    path = Path(root) / relative
    _require(row["relative_path"] == relative and path.resolve() == path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        before = os.fstat(source.fileno())
        _require(stat.S_ISREG(before.st_mode) and before.st_size == row["size_bytes"])
        digest, size = hashlib.sha256(), 0
        while chunk := source.read(min(1024 * 1024, row["size_bytes"] - size + 1)):
            size += len(chunk)
            _require(size <= row["size_bytes"])
            digest.update(chunk)
        after = os.fstat(source.fileno())
        _require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
                 (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                 and size == row["size_bytes"] and digest.hexdigest() == row["sha256"])
    return digest.hexdigest()


def _inventory(cx, root, scope):
    current = _predecessor(cx, scope)
    _quiescent(cx)
    digest = hashlib.sha256()
    header = {"contract": "cutline.asset-history.v1", "scope": scope.to_dict(), "graph_schema": _expected_graph()}
    digest.update(canonical(header).encode("utf-8"))
    assets, total_bytes = 0, 0
    for table in sorted(GRAPH_TABLES):
        digest.update(("\n" + table + "\n").encode())
        for index, row in enumerate(cx.execute("SELECT rowid AS physical_rowid,* FROM " + table +
                                               " ORDER BY rowid LIMIT ?", (MAX_GRAPH_ROWS + 1,))):
            _require(index < MAX_GRAPH_ROWS)
            raw = canonical(dict(row)).encode("utf-8")
            _require(len(raw) <= MAX_ROW_BYTES)
            digest.update(str(len(raw)).encode() + b":" + raw)
            if table == "v3_assets":
                assets += 1
                total_bytes += row["size_bytes"]
                _require(assets <= MAX_INVENTORY_ASSETS and total_bytes <= MAX_INVENTORY_BYTES)
                digest.update(_file_digest(root, row).encode())
    return {"schema_version": "cutline.asset-history-inventory.v1", "scope": scope.to_dict(),
            "inventory_sha256": digest.hexdigest(), "asset_count": assets, "asset_bytes": total_bytes,
            "contract_installed": current}


def inspect_offline(legacy_store, scope):
    """Read-only preflight; callers retain/review the returned exact digest."""
    try:
        with _offline_locks(legacy_store.root), legacy_store.tx(False) as cx:
            return _inventory(cx, legacy_store.root, scope)
    except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError):
        raise Conflict(HOLD) from None


def upgrade_offline(legacy_store, scope, *, expected_inventory_sha256):
    """Opt-in local upgrade; never called by V3Store or AssetStore initialization."""
    _require(type(expected_inventory_sha256) is str and re.fullmatch(r"[a-f0-9]{64}", expected_inventory_sha256))
    try:
        with _offline_locks(legacy_store.root), legacy_store.tx() as cx:
            before = _inventory(cx, legacy_store.root, scope)
            _require(before["inventory_sha256"] == expected_inventory_sha256)
            if not before["contract_installed"]:
                cx.execute(GUARD_SQL)
            validate(cx)
            after = _inventory(cx, legacy_store.root, scope)
            _require(after["inventory_sha256"] == expected_inventory_sha256)
            return {**after, "replayed": before["contract_installed"]}
    except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError):
        raise Conflict(HOLD) from None
