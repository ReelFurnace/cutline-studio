"""Bounded append-only repair selection in the authenticated workspace database."""
from dataclasses import asdict
import json

from .continuity import ContinuityError
from .continuity_review_projection import HistoricalReviewPin, SelectedRepairReview
from .execution import TrustedScope, canonical
from .repair_selection_journal import (
    RepairSelectionEvent, RepairSelectionKey, RepairSelectionVersion,
    _verify_version, event_document, verify_successor,
)

MAX_EVENTS = 256
_MAX_DOCUMENT = 4096
_PREFIX = "v3_repair_selection_"
_META, _HEAD, _EVENT = (_PREFIX + s for s in ("schema", "heads", "events"))
_DDL = {
    _META: ("table", _META, f"""CREATE TABLE {_META} (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        schema_version INTEGER NOT NULL CHECK(schema_version=1), scope_json TEXT NOT NULL)"""),
    _HEAD: ("table", _HEAD, f"""CREATE TABLE {_HEAD} (
        edit_id TEXT NOT NULL PRIMARY KEY, run_id TEXT NOT NULL REFERENCES v3_runs(id),
        generation INTEGER NOT NULL CHECK(generation BETWEEN 0 AND {MAX_EVENTS}),
        event_sha256 TEXT, CHECK((generation=0 AND event_sha256 IS NULL)
          OR (generation>0 AND length(event_sha256)=64 AND event_sha256 IS NOT NULL)))"""),
    _EVENT: ("table", _EVENT, f"""CREATE TABLE {_EVENT} (
        edit_id TEXT NOT NULL REFERENCES {_HEAD}(edit_id),
        generation INTEGER NOT NULL CHECK(generation BETWEEN 1 AND {MAX_EVENTS}),
        event_sha256 TEXT NOT NULL CHECK(length(event_sha256)=64),
        document_json TEXT NOT NULL, PRIMARY KEY(edit_id,generation))"""),
}
for _table, _collision, _update in (
    (_META, "singleton=NEW.singleton OR rowid=NEW.rowid", "UPDATE"),
    (_HEAD, "edit_id=NEW.edit_id OR rowid=NEW.rowid", "UPDATE OF edit_id,run_id,rowid,_rowid_,oid"),
    (_EVENT, "(edit_id=NEW.edit_id AND generation=NEW.generation) OR rowid=NEW.rowid", "UPDATE"),
):
    for _suffix, _when in (("update", f"BEFORE {_update} ON {_table}"),
                           ("delete", f"BEFORE DELETE ON {_table}"),
                           ("replace", f"BEFORE INSERT ON {_table} WHEN EXISTS "
                                       f"(SELECT 1 FROM {_table} WHERE {_collision})")):
        _name = _table + "_no_" + _suffix
        _DDL[_name] = ("trigger", _table, f"CREATE TRIGGER {_name} {_when} "
            "BEGIN SELECT RAISE(ABORT,'Repair selection history is immutable'); END")


def _require(condition, code="REPAIR_SELECTION_STORAGE_HOLD"):
    if not condition:
        raise ContinuityError(code)


def _bounded(column, limit, fallback="NULL"):
    # Fixed column names only; do not materialize corrupt/oversized SQLite values.
    return (f"CASE WHEN typeof({column})='text' AND length(CAST({column} AS BLOB))<={limit} "
            f"THEN {column} ELSE {fallback} END")


def _layout(cx, scope, *, create=False):
    schema_sql = _bounded("sql", _MAX_DOCUMENT, "''")
    rows = cx.execute(f"SELECT name,type,tbl_name,CASE WHEN sql IS NULL THEN NULL ELSE {schema_sql} END "
        "FROM main.sqlite_schema WHERE name GLOB 'v3_repair_selection_*' "
        "OR tbl_name GLOB 'v3_repair_selection_*' LIMIT ?", (len(_DDL)+3,)).fetchall()
    encoded_scope = canonical(scope.to_dict())
    if not rows:
        if not create:
            return False
        for _, _, sql in _DDL.values():
            cx.execute(sql)
        cx.execute(f"INSERT INTO {_META} VALUES (1,1,?)", (encoded_scope,))
    else:
        def normalized(sql):
            return None if sql is None else " ".join(sql.split())
        observed = {name: (kind, table, normalized(sql)) for name, kind, table, sql in rows}
        expected = {name: (kind, table, normalized(sql)) for name, (kind, table, sql) in _DDL.items()}
        for table in (_HEAD, _EVENT):
            expected[f"sqlite_autoindex_{table}_1"] = ("index", table, None)
        _require(len(rows) == len(expected) and observed == expected)
    marker = cx.execute(f"SELECT singleton,schema_version,{_bounded('scope_json', 512)} "
                        f"FROM {_META} LIMIT 2").fetchall()
    _require([tuple(r) for r in marker] == [(1, 1, encoded_scope)])
    return True


def _decode(encoded, generation, sha):
    _require(type(encoded) is str and len(encoded.encode("utf-8")) <= _MAX_DOCUMENT)
    try:
        value = json.loads(encoded)
        key = value["key"]
        pin = value["selected"]
        if pin is not None:
            pin = SelectedRepairReview(**{**pin, "previous": HistoricalReviewPin(**pin["previous"])})
        event = RepairSelectionEvent(RepairSelectionKey(TrustedScope(**key["scope"]),
            key["principal_id"], key["edit_id"]), RepairSelectionVersion(**value["previous"]),
            RepairSelectionVersion(generation, sha), pin)
        _require(encoded == canonical(event_document(event)))
        return event
    except (ContinuityError, ValueError, TypeError, KeyError, RecursionError):
        raise ContinuityError("REPAIR_SELECTION_STORAGE_HOLD") from None


def load_head(cx, key, run_id):
    if not _layout(cx, key.scope):
        return None
    bounded_sha = _bounded("event_sha256", 64, "''")
    row = cx.execute(f"SELECT run_id,generation,CASE WHEN event_sha256 IS NULL THEN NULL ELSE "
                     f"{bounded_sha} END FROM {_HEAD} WHERE edit_id=?", (key.edit_id,)).fetchone()
    documents = cx.execute(f"SELECT generation,{bounded_sha},{_bounded('document_json', _MAX_DOCUMENT)} "
                           f"FROM {_EVENT} WHERE edit_id=? ORDER BY generation LIMIT ?",
                           (key.edit_id, MAX_EVENTS + 1)).fetchall()
    if row is None:
        _require(not documents)
        return None
    try:
        version = RepairSelectionVersion(row[1], row[2])
        _verify_version(version)
        # An initialized head and its first event commit together.
        _require(row[0] == run_id and 1 <= len(documents) == version.generation <= MAX_EVENTS)
        event = None
        for generation, sha, encoded in documents:
            successor = _decode(encoded, generation, sha)
            verify_successor(key, head=event, event=successor)
            event = successor
        _require(event.version == version)
        return event
    except (ContinuityError, TypeError, ValueError):
        raise ContinuityError("REPAIR_SELECTION_STORAGE_HOLD") from None


def append(cx, key, run_id, head, event):
    version = verify_successor(key, head=head, event=event)
    # Reserve the final generation for an explicit withdrawal.
    _require(version.generation <= MAX_EVENTS - (event.selected is not None), "REPAIR_SELECTION_LIMIT")
    encoded = canonical(event_document(event))
    _require(len(encoded.encode("utf-8")) <= _MAX_DOCUMENT)
    _layout(cx, key.scope, create=True)
    if head is None:
        cx.execute(f"INSERT INTO {_HEAD} VALUES (?,?,0,NULL)", (key.edit_id, run_id))
    cx.execute(f"INSERT INTO {_EVENT} VALUES (?,?,?,?)", (key.edit_id, version.generation,
               version.event_sha256, encoded))
    updated = cx.execute(f"UPDATE {_HEAD} SET generation=?,event_sha256=? "
                         "WHERE edit_id=? AND run_id=? AND generation=? AND event_sha256 IS ?",
                         (version.generation, version.event_sha256, key.edit_id, run_id,
                          event.previous.generation, event.previous.event_sha256))
    _require(updated.rowcount == 1, "REPAIR_SELECTION_STALE")
    return asdict(version)
