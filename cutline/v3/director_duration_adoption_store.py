"""Unwired local adoption receipts; no import, authority grant or provider."""
import json
import re
import time
from uuid import uuid4

from .director_duration_adoption import (
    COMMAND_SCHEMA, DurationAdoptionError, DurationAdoptionEvidence, DurationAdoptionPins,
    compile_adoption_receipt,
)
from .duration_intent import DurationIntent
from .execution import canonical, digest_json
from .store import V3Store

_SCHEMA = "cutline.director-duration-adoption-store.v1"
_META = "v3_duration_adoption_schema"
_TABLE = "v3_duration_adoption_receipts"
_ID = re.compile(r"[a-f0-9]{32}")
_SHA = re.compile(r"[a-f0-9]{64}")
_KEYS = {"schema_version", "request_id", "draft_revision_id", "confirmation_sha256",
         "confirmed_use_proposed_length"}
_OBJECTS = {
    _META: ("table", """CREATE TABLE v3_duration_adoption_schema(
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), scope TEXT NOT NULL, contract TEXT NOT NULL)"""),
    _TABLE: ("table", """CREATE TABLE v3_duration_adoption_receipts(
        receipt_id TEXT PRIMARY KEY NOT NULL, request_id TEXT NOT NULL UNIQUE,
        draft_revision_id TEXT NOT NULL UNIQUE, command_sha256 TEXT NOT NULL CHECK(length(command_sha256)=64),
        receipt_sha256 TEXT NOT NULL CHECK(length(receipt_sha256)=64), document_json TEXT NOT NULL
        CHECK(length(CAST(document_json AS BLOB))<=8192))"""),
}
for _table in (_META, _TABLE):
    for _action in ("UPDATE", "DELETE"):
        _name = _table + "_no_" + _action.lower()
        _OBJECTS[_name] = ("trigger", f"CREATE TRIGGER {_name} BEFORE {_action} ON {_table} "
                                    "BEGIN SELECT RAISE(ABORT,'Duration adoption is immutable'); END")
for _table, _condition in (
    (_META, ""), (_TABLE, " WHERE receipt_id=NEW.receipt_id OR request_id=NEW.request_id "
                          "OR draft_revision_id=NEW.draft_revision_id")):
    _name = _table + "_no_replace"
    _OBJECTS[_name] = ("trigger", f"CREATE TRIGGER {_name} BEFORE INSERT ON {_table} "
        f"WHEN EXISTS(SELECT 1 FROM {_table}{_condition}) "
        "BEGIN SELECT RAISE(ABORT,'Duration adoption cannot be replaced'); END")


def _held():
    return DurationAdoptionError("ADOPTION_STORAGE_HELD", "Saved adoption history is unavailable or incompatible.")


def _id(value):
    return type(value) is str and _ID.fullmatch(value) is not None


def _command(value):
    if (type(value) is not dict or value.keys() != _KEYS or value["schema_version"] != COMMAND_SCHEMA
            or value["confirmed_use_proposed_length"] is not True
            or not _id(value["request_id"]) or not _id(value["draft_revision_id"])
            or type(value["confirmation_sha256"]) is not str or _SHA.fullmatch(value["confirmation_sha256"]) is None):
        raise DurationAdoptionError("ADOPTION_COMMAND", "Use only the exact explicit adoption command.")
    return dict(value)


class DirectorDurationAdoptionStore:
    """Enrolled warm owner workspace only. Constructor and lookup never install tables."""

    def __init__(self, store, *, owner_offline_eligible=False, clock=time.time):
        if (type(store) is not V3Store or store.scope.account_id != "owner"
                or owner_offline_eligible is not True):
            raise DurationAdoptionError("ADOPTION_UNAVAILABLE", "Private offline duration adoption is unavailable.")
        self.store, self.scope, self.clock = store, store.scope, clock

    def _schema(self, cx, *, install=False):
        expected = {name: (kind, " ".join(ddl.split())) for name, (kind, ddl) in _OBJECTS.items()}
        rows = cx.execute("SELECT name,type,sql FROM sqlite_master WHERE sql IS NOT NULL "
                          "AND (name GLOB 'v3_duration_adoption_*' OR tbl_name IN (?,?)) LIMIT ?",
                          (_META, _TABLE, len(expected) + 1)).fetchall()
        actual = {r["name"]: (r["type"], " ".join(r["sql"].split())) for r in rows}
        if not actual:
            if not install:
                return False
            for _, ddl in _OBJECTS.values():
                cx.execute(ddl)
            cx.execute(f"INSERT INTO {_META} VALUES (1,?,?)", (canonical(self.scope.to_dict()), _SCHEMA))
            return self._schema(cx)
        if actual != expected:
            raise _held()
        record = cx.execute(f"SELECT singleton,scope,contract FROM {_META} LIMIT 2").fetchall()
        if len(record) != 1 or tuple(record[0]) != (1, canonical(self.scope.to_dict()), _SCHEMA):
            raise _held()
        return True

    def _lookup(self, cx, request_id):
        row = cx.execute(f"SELECT receipt_id,request_id,draft_revision_id,command_sha256,receipt_sha256,"
                         f"CASE WHEN length(CAST(document_json AS BLOB))<=8192 THEN document_json END AS doc "
                         f"FROM {_TABLE} WHERE request_id=?", (request_id,)).fetchone()
        if row is None:
            return None
        try:
            doc = json.loads(row["doc"])
            binding = doc["binding"]
            if canonical(doc) != row["doc"] or binding["scope"] != self.scope.to_dict():
                raise _held()
            h = binding["input_digests"]
            evidence = DurationAdoptionEvidence(
                self.scope, DurationIntent.from_document(binding["original_intent"]), binding["maximum_frames"],
                binding["proposed_preferred_frames"], binding["planned_frames"], h["preview_sha256"],
                h["draft_sha256"], h["source_context_sha256"], h["supplied_response_sha256"],
                h["validated_manifest_sha256"], h["compiled_revision_sha256"],
                DurationAdoptionPins(**binding["policy_pins"]))
            command = {"schema_version": COMMAND_SCHEMA, "request_id": row["request_id"],
                       "draft_revision_id": row["draft_revision_id"], "confirmation_sha256": doc["confirmation_sha256"],
                       "confirmed_use_proposed_length": True}
            rebuilt = compile_adoption_receipt(self.scope, command, evidence, receipt_id=row["receipt_id"],
                                               issued_at=doc["issued_at"])
            if (digest_json(command) != row["command_sha256"]
                    or canonical(rebuilt) != canonical({"receipt": doc, "receipt_sha256": row["receipt_sha256"]})):
                raise _held()
            return rebuilt
        except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
            raise _held() from None

    def read(self, request_id):
        """Exact scoped history, including after expiry; never validates a fresh action."""
        if not _id(request_id):
            raise DurationAdoptionError("ADOPTION_COMMAND", "Use the exact saved adoption request identifier.")
        with self.store.tx(False) as cx:
            return self._lookup(cx, request_id) if self._schema(cx) else None

    @staticmethod
    def _replay(prior, packet):
        r = prior["receipt"]
        if (r["confirmation_sha256"] != packet["confirmation_sha256"]
                or r["binding"]["draft_revision_id"] != packet["draft_revision_id"]):
            raise DurationAdoptionError("ADOPTION_REPLAY_CONFLICT", "The request belongs to a different adoption.")
        return {"replayed": True, **prior}

    def adopt(self, command, current_evidence=None):
        packet = _command(command)
        prior = self.read(packet["request_id"])
        if prior is not None:
            return self._replay(prior, packet)
        receipt_id = uuid4().hex
        # Check shape/current evidence before any writer or additive schema.
        compile_adoption_receipt(self.scope, packet, current_evidence, receipt_id=receipt_id, issued_at=1)
        with self.store.tx() as cx:
            self._schema(cx, install=True)
            prior = self._lookup(cx, packet["request_id"])
            if prior is not None:
                return self._replay(prior, packet)
            if cx.execute(f"SELECT 1 FROM {_TABLE} WHERE draft_revision_id=?",
                          (packet["draft_revision_id"],)).fetchone():
                raise DurationAdoptionError("ADOPTION_DRAFT_USED", "This draft revision already has an adoption.")
            if len(cx.execute(f"SELECT 1 FROM {_TABLE} LIMIT 128").fetchall()) >= 128:
                raise _held()
            now = self.clock()
            if type(now) not in (float, int) or not 1 <= now < 10**12:
                raise _held()
            result = compile_adoption_receipt(self.scope, packet, current_evidence, receipt_id=receipt_id,
                                               issued_at=int(now))
            cx.execute(f"INSERT INTO {_TABLE} VALUES (?,?,?,?,?,?)",
                       (receipt_id, packet["request_id"], packet["draft_revision_id"], digest_json(packet),
                        result["receipt_sha256"], canonical(result["receipt"])))
            return {"replayed": False, **result}
