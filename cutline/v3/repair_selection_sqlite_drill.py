"""Unwired SQLite drill for #90's synthetic, externally provisioned journal.

This is not workspace storage, authentication, current-edit selection,
review validation, or executable authority. It never opens a database path,
installs a schema, calls the projection, or runs a provider operation.
"""
from contextlib import contextmanager
from dataclasses import asdict
import json
import sqlite3

from .continuity import ContinuityError
from .continuity_review_projection import HistoricalReviewPin, SelectedRepairReview
from .execution import TrustedScope, canonical
from .repair_selection_journal import (
    EMPTY_SELECTION_VERSION,
    RepairSelectionEvent,
    RepairSelectionKey,
    RepairSelectionVersion,
    _verify_key,
    _verify_version,
    event_document,
    verify_successor,
)

# A separate, inert fixture layout. Only the hosted fixture provisions it.
APPLICATION_ID = 0x43524431
MAX_EVENTS = 256
MAX_DOCUMENT_BYTES = 4096
_MAX_IDENTITY_BYTES = 1024
_MAX_SCHEMA_SQL_BYTES = 4096
_IDENTITY = "repair_drill_identity"
_HEAD = "repair_drill_head"
_EVENTS = "repair_drill_events"
_SCHEMA = {
    _IDENTITY: """CREATE TABLE repair_drill_identity (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), key_json TEXT NOT NULL)""",
    _HEAD: """CREATE TABLE repair_drill_head (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), generation INTEGER NOT NULL CHECK(generation>=0),
        event_sha256 TEXT, CHECK((generation=0 AND event_sha256 IS NULL) OR
                                 (generation>0 AND event_sha256 IS NOT NULL)))""",
    _EVENTS: """CREATE TABLE repair_drill_events (
        generation INTEGER PRIMARY KEY CHECK(generation>0), event_sha256 TEXT NOT NULL UNIQUE,
        document_json TEXT NOT NULL)""",
}
_SCHEMA_TARGET = {name: name for name in _SCHEMA}
for _table, _collision in (
    (_IDENTITY, "singleton=NEW.singleton"),
    (_HEAD, "singleton=NEW.singleton"),
    (_EVENTS, "generation=NEW.generation OR event_sha256=NEW.event_sha256"),
):
    for _action in ("UPDATE", "DELETE"):
        if _table == _HEAD and _action == "UPDATE":
            continue
        _name = f"{_table}_no_{_action.lower()}"
        _SCHEMA_TARGET[_name] = _table
        _SCHEMA[_name] = (f"CREATE TRIGGER {_name} BEFORE {_action} ON {_table} "
                         "BEGIN SELECT RAISE(ABORT,'synthetic repair journal history is immutable'); END")
    _name = f"{_table}_no_replace"
    _SCHEMA_TARGET[_name] = _table
    _SCHEMA[_name] = (f"CREATE TRIGGER {_name} BEFORE INSERT ON {_table} "
                     f"WHEN EXISTS (SELECT 1 FROM {_table} WHERE {_collision}) "
                     "BEGIN SELECT RAISE(ABORT,'synthetic repair journal history cannot be replaced'); END")


def _require(condition, code="REPAIR_DRILL_HISTORY_HOLD"):
    if not condition:
        raise ContinuityError(code)


def _sql(sql):
    return " ".join(sql.split())


def _bounded_text(column, max_bytes, *, missing="NULL"):
    # Callers use only fixed internal identifiers. Inspect types/byte lengths
    # in SQLite before a corrupt large value could be materialized in Python.
    return (f"CASE WHEN typeof({column})='text' "
            f"AND length(CAST({column} AS BLOB))<={max_bytes} THEN {column} ELSE {missing} END")


def _expected_layout():
    manifest = {name: ("trigger" if sql.startswith("CREATE TRIGGER") else "table", _SCHEMA_TARGET[name], _sql(sql))
                for name, sql in _SCHEMA.items()}
    # The only actual index is the UNIQUE event digest. INTEGER PRIMARY KEY
    # columns alias rowid and do not get a separate constraint index.
    manifest["sqlite_autoindex_repair_drill_events_1"] = ("index", _EVENTS, None)
    return manifest


def _decode(encoded, generation, sha):
    _require(type(encoded) is str and len(encoded.encode("utf-8")) <= MAX_DOCUMENT_BYTES)
    try:
        value = json.loads(encoded)
        record_key = value["key"]
        key = RepairSelectionKey(TrustedScope(**record_key["scope"]),
                                 record_key["principal_id"], record_key["edit_id"])
        chosen = value["selected"]
        selected = None if chosen is None else SelectedRepairReview(
            chosen["repair_revision"], chosen["repair_set_digest"], chosen["proposed_binding_revision"],
            chosen["proposed_lineage_revision"], HistoricalReviewPin(**chosen["previous"]))
        event = RepairSelectionEvent(key, RepairSelectionVersion(**value["previous"]),
                                     RepairSelectionVersion(generation, sha), selected)
        # Round-trip exact text: rejects duplicate or extra fields, mismatched
        # SQL pins, forged digest, and any unsupported action/schema.
        _require(canonical(event_document(event)) == encoded)
        return event
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
        raise ContinuityError("REPAIR_DRILL_HISTORY_HOLD") from None


class SyntheticRepairSelectionJournal:
    """Use an exclusive connection to one preprovisioned throwaway journal.

    Each cooperating writer uses a separate autocommit connection, with
    default text/row factories and no caller-owned transaction. No production
    storage integration or ownership/active-edit identity is created here.
    """

    def __init__(self, connection, *, key):
        _verify_key(key)
        self._connection = connection
        self._key = key
        self._check_connection()

    def _check_connection(self):
        cx = self._connection
        _require(type(cx) is sqlite3.Connection and cx.isolation_level is None
                 and cx.row_factory is None and cx.text_factory is str and not cx.in_transaction,
                 "REPAIR_DRILL_CONNECTION")

    @staticmethod
    def _fixture_marker(cx):
        _require(cx.execute("PRAGMA writable_schema").fetchone() == (0,)
                 and cx.execute("PRAGMA ignore_check_constraints").fetchone() == (0,),
                 "REPAIR_DRILL_CONNECTION")
        _require(cx.execute("PRAGMA main.application_id").fetchone() == (APPLICATION_ID,),
                 "REPAIR_DRILL_SCHEMA")
        _require([row[1] for row in cx.execute("PRAGMA database_list")] == ["main"],
                 "REPAIR_DRILL_SCHEMA")

    @contextmanager
    def _transaction(self, *, write):
        self._check_connection()
        cx = self._connection
        started = False
        try:
            self._fixture_marker(cx)
            cx.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            started = True
            self._fixture_marker(cx)
            required = _expected_layout()
            bounded_sql = _bounded_text("sql", _MAX_SCHEMA_SQL_BYTES, missing="''")
            fields = [_bounded_text("name", 128), _bounded_text("type", 16),
                      _bounded_text("tbl_name", 128), f"CASE WHEN sql IS NULL THEN NULL ELSE {bounded_sql} END"]
            rows = cx.execute(f"SELECT {','.join(fields)} FROM main.sqlite_schema LIMIT ?",
                              (len(required) + 1,)).fetchall()
            actual = {name: (kind, target, None if sql is None else _sql(sql))
                      for name, kind, target, sql in rows}
            _require(len(rows) == len(required) and actual == required, "REPAIR_DRILL_SCHEMA")
            bounded_key = _bounded_text("key_json", _MAX_IDENTITY_BYTES)
            identity = cx.execute(
                f"SELECT singleton,{bounded_key} FROM main.repair_drill_identity LIMIT 2").fetchall()
            _require(identity == [(1, canonical(asdict(self._key)))], "REPAIR_DRILL_SCOPE")
            yield cx
            cx.execute("COMMIT")
        except BaseException as error:
            if started and cx.in_transaction:
                cx.execute("ROLLBACK")
            if isinstance(error, sqlite3.Error):
                primary = getattr(error, "sqlite_errorcode", 0) & 0xFF
                code = ("REPAIR_DRILL_BUSY" if primary in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}
                        else "REPAIR_DRILL_STORAGE_HOLD")
                raise ContinuityError(code) from None
            raise

    def _read_head(self, cx):
        bounded_sha = _bounded_text("event_sha256", 64, missing="''")
        heads = cx.execute(
            "SELECT singleton,CASE WHEN typeof(generation)='integer' THEN generation END,"
            f"CASE WHEN event_sha256 IS NULL THEN NULL ELSE {bounded_sha} END "
            "FROM main.repair_drill_head LIMIT 2").fetchall()
        _require(len(heads) == 1 and heads[0][0] == 1)
        saved_version = RepairSelectionVersion(*heads[0][1:])
        try:
            _verify_version(saved_version)
        except ContinuityError:
            raise ContinuityError("REPAIR_DRILL_HISTORY_HOLD") from None
        _require(saved_version.generation <= MAX_EVENTS)
        bounded_doc = _bounded_text("document_json", MAX_DOCUMENT_BYTES)
        rows = cx.execute(
            f"SELECT generation,{bounded_sha},{bounded_doc} FROM main.repair_drill_events "
            "ORDER BY generation LIMIT ?", (MAX_EVENTS + 1,)).fetchall()
        _require(len(rows) == saved_version.generation)
        active = None
        for generation, sha, encoded in rows:
            event = _decode(encoded, generation, sha)
            try:
                verify_successor(self._key, head=active, event=event)
            except ContinuityError:
                raise ContinuityError("REPAIR_DRILL_HISTORY_HOLD") from None
            active = event
        _require(saved_version == (EMPTY_SELECTION_VERSION if active is None else active.version))
        return active

    def load_head(self, *, expected=None):
        """Observe the verified chain; optionally require an exact previously known head."""
        if expected is not None:
            _verify_version(expected)
        with self._transaction(write=False) as cx:
            head = self._read_head(cx)
            current = EMPTY_SELECTION_VERSION if head is None else head.version
            if expected is not None:
                _require(current == expected, "REPAIR_SELECTION_STALE")
            return head

    def append(self, event):
        """Commit one exact successor and head together, or leave both unchanged."""
        with self._transaction(write=True) as cx:
            head = self._read_head(cx)
            new_version = verify_successor(self._key, head=head, event=event)
            _require(new_version.generation <= MAX_EVENTS, "REPAIR_DRILL_HISTORY_LIMIT")
            encoded = canonical(event_document(event))
            _require(len(encoded.encode("utf-8")) <= MAX_DOCUMENT_BYTES)
            cx.execute("INSERT INTO main.repair_drill_events VALUES (?,?,?)",
                       (new_version.generation, new_version.event_sha256, encoded))
            updated = cx.execute(
                "UPDATE main.repair_drill_head SET generation=?,event_sha256=? "
                "WHERE singleton=1 AND generation=? AND event_sha256 IS ?",
                (new_version.generation, new_version.event_sha256,
                 event.previous.generation, event.previous.event_sha256))
            _require(updated.rowcount == 1, "REPAIR_SELECTION_STALE")
            return new_version
