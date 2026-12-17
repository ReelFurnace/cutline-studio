"""Exact private #93 rehearsal. No quote or consent accepted by the spending ledger."""
from dataclasses import asdict
import re
import time
import uuid

from .continuity import _require
from .execution import canonical, digest_json
from .repair_quote_basis import RepairQuoteReader
from .repair_selection_journal import RepairSelectionVersion, _verify_version
from .review_service import _load

SCHEMA = "cutline.repair-quote-rehearsal.v1"
TERMS = "cutline.synthetic-repair-work-units.v1"
ACKNOWLEDGEMENT = "I acknowledge this exact offline rehearsal. This does not authorize a purchase."
HOLD = "REPAIR_REHEARSAL_HELD"
STALE = "REPAIR_REHEARSAL_STALE"
MAX_RECORDS = 256
LIFETIME = 120
_MAX_DOCUMENT = 262_144
_SHA = re.compile(r"[a-f0-9]{64}")
_TOKEN = re.compile(r"[a-zA-Z0-9_-]{1,96}")
_RECEIPT = re.compile(r"repair_rehearsal_[a-f0-9]{32}")
_QUOTE = "v3_repair_rehearsal_quotes"
_ACK = "v3_repair_rehearsal_acknowledgements"
_TABLES = {
    _QUOTE: f"""CREATE TABLE {_QUOTE} (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES v3_runs(id),
        request_id TEXT NOT NULL, body TEXT NOT NULL CHECK(length(CAST(body AS BLOB)) BETWEEN 1 AND {_MAX_DOCUMENT}),
        sha256 TEXT NOT NULL CHECK(length(sha256)=64), UNIQUE(run_id,request_id))""",
    _ACK: f"""CREATE TABLE {_ACK} (
        quote_id TEXT PRIMARY KEY REFERENCES {_QUOTE}(id),
        body TEXT NOT NULL CHECK(length(CAST(body AS BLOB)) BETWEEN 1 AND {_MAX_DOCUMENT}),
        sha256 TEXT NOT NULL CHECK(length(sha256)=64))""",
}
_OBJECTS = {name: ("table", definition) for name, definition in _TABLES.items()}
for table, collision in {_QUOTE: "id=NEW.id OR (run_id=NEW.run_id AND request_id=NEW.request_id)",
                         _ACK: "quote_id=NEW.quote_id"}.items():
    for action in ("UPDATE", "DELETE", "INSERT"):
        name = table + "_guard_" + action.lower()
        when = (f" WHEN EXISTS (SELECT 1 FROM {table} WHERE rowid=NEW.rowid OR {collision})"
                if action == "INSERT" else "")
        _OBJECTS[name] = ("trigger", f"CREATE TRIGGER {name} BEFORE {action} ON {table}{when} "
                                    "BEGIN SELECT RAISE(ABORT,'Repair rehearsal records are immutable'); END")


def _layout(cx, *, create=False):
    rows = cx.execute("SELECT name,type,tbl_name,sql FROM sqlite_schema "
        "WHERE name GLOB 'v3_repair_rehearsal_*' OR tbl_name GLOB 'v3_repair_rehearsal_*' LIMIT ?",
        (len(_OBJECTS) + 5,)).fetchall()
    if not rows:
        if not create:
            return False
        for _, statement in _OBJECTS.values():
            cx.execute(statement)
        return True
    expected = {name: (kind, " ".join(statement.split())) for name, (kind, statement) in _OBJECTS.items()}
    for name in (f"sqlite_autoindex_{_QUOTE}_1", f"sqlite_autoindex_{_QUOTE}_2", f"sqlite_autoindex_{_ACK}_1"):
        expected[name] = ("index", None)
    _require(len(rows) == len(expected) and {row["name"]: (row["type"], " ".join(row["sql"].split())
              if row["sql"] is not None else None) for row in rows} == expected, HOLD)
    return True


def _matches(pattern, value):
    return type(value) is str and bool(pattern.fullmatch(value))


def _verified(row):
    document = _load(row["body"], limit=_MAX_DOCUMENT)
    _require(canonical(document) == row["body"] and digest_json(document) == row["sha256"], HOLD)
    return document


class RepairQuoteRehearsal:
    def __init__(self, store, *, startup_epoch, clock=time.time):
        _require(store.scope.account_id == "owner" and _matches(_SHA, startup_epoch), HOLD)
        self.reader, self.store = RepairQuoteReader(store), store
        self.epoch, self.clock = startup_epoch, clock

    def _now(self):
        now = self.clock()
        _require(type(now) in (int, float) and 0 <= now <= 10**12 - LIFETIME, HOLD)
        return int(now)

    @staticmethod
    def _latest(cx, run_id):
        return cx.execute(f"SELECT * FROM {_QUOTE} WHERE run_id=? ORDER BY rowid DESC LIMIT 1", (run_id,)).fetchone()

    def _require_local_sources(self, cx, basis):
        value = basis.document
        run_id = value["run_id"]
        _require(not cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND kind='plan_reserved' LIMIT 1",
                                (run_id,)).fetchone(), HOLD)
        for pin in value["historical_sources"]:
            found = cx.execute(
                "SELECT t.request_digest,t.transport,t.state,t.receipt,n.asset_revision_id "
                "FROM v3_attempts t JOIN v3_nodes n ON n.run_id=t.run_id AND n.node_id=t.node_id "
                "JOIN v3_runs r ON r.id=t.run_id AND r.revision_id=t.revision_id "
                "JOIN v3_assets a ON a.revision_id=t.asset_revision_id AND a.producer_attempt_id=t.id "
                "WHERE t.id=? AND t.run_id=? AND t.node_id=? AND n.state='done' AND n.asset_revision_id=a.revision_id",
                (pin["producer_attempt_id"], run_id, "video:" + pin["shot_id"])).fetchone()
            _require(found is not None and tuple(found) == (pin["original_request_sha256"], "local",
                     "completed", None, pin["asset"]["revision_id"]), HOLD)

    def _receipt(self, basis, *, receipt_id, issued_at):
        current = basis.document
        sources = current["historical_sources"]
        _require(bool(sources) and all(source["provenance"] == "synthetic_offline" and
                 source["receipt_sha256"] is None for source in sources), HOLD)
        replacements = current["replacement_candidates"]
        _require(1 <= len(replacements) <= 96, HOLD)
        lines = []
        for candidate in replacements:
            frames = candidate["generation"]["duration_frames"]
            capability = candidate["capability"]
            _require(type(frames) is int and 1 <= frames <= 100_000 and capability["provider"] == "fixture", HOLD)
            lines.append({**candidate, "synthetic_work_units": 2 + (frames + 29) // 30})
        _require(len({line["shot_id"] for line in lines}) == len(lines), HOLD)
        body = {"schema_version": SCHEMA, "receipt_id": receipt_id, "startup_epoch": self.epoch,
                "issued_at": issued_at, "expires_at": issued_at + LIFETIME,
                "scope": current["scope"], "principal_id": current["principal_id"], "edit_id": current["edit_id"],
                "run_id": current["run_id"], "selection_version": current["selection_version"],
                "selected_repair": current["selection"], "basis_sha256": basis.digest,
                "graph_sha256": current["graph_digest"], "previous_binding": current["previous_binding"],
                "proposed_binding": current["proposed_binding"], "historical_sources": sources,
                "repair_policy": current["repair_policy"], "affected_shots": current["affected_shots"],
                "unchanged_shots": current["unchanged_shots"], "removed_shots": current["removed_shots"],
                "export_reassessment_required": current["export_reassessment_required"],
                "replacement_candidates": lines, "terms_version": TERMS,
                "synthetic_work_units": sum(line["synthetic_work_units"] for line in lines),
                "is_paid_quote": False, "maximum_provider_cost_cents": None,
                "real_consent": False, "provider_dispatch_authorized": False, "production_qualified": False}
        _require(len(canonical(body).encode("utf-8")) <= _MAX_DOCUMENT, HOLD)
        return body

    def _current(self, cx, run_id, row, now):
        _require(row is not None and row["run_id"] == run_id, STALE)
        value = _verified(row)
        _require(_matches(_RECEIPT, row["id"]) and value["receipt_id"] == row["id"]
            and value["startup_epoch"] == self.epoch and type(value["issued_at"]) is int
            and type(value["expires_at"]) is int and value["issued_at"] <= now < value["expires_at"]
            and value["expires_at"] == value["issued_at"] + LIFETIME, STALE)
        basis = self.reader._current_locked(cx, run_id, expected_selection=RepairSelectionVersion(**value["selection_version"]),
                                            expected_basis_sha256=value["basis_sha256"])
        self._require_local_sources(cx, basis)
        _require(canonical(value) == canonical(self._receipt(basis, receipt_id=row["id"], issued_at=value["issued_at"])), STALE)
        return value

    def _expected_ack(self, receipt, digest, recorded_at):
        return {"schema_version": SCHEMA, "kind": "offline_rehearsal_acknowledgement",
                "receipt_id": receipt["receipt_id"], "receipt_sha256": digest,
                "scope": receipt["scope"], "principal_id": receipt["principal_id"], "edit_id": receipt["edit_id"],
                "run_id": receipt["run_id"], "graph_sha256": receipt["graph_sha256"],
                "basis_sha256": receipt["basis_sha256"], "selection_version": receipt["selection_version"],
                "terms_version": TERMS, "synthetic_work_units": receipt["synthetic_work_units"],
                "recorded_at": recorded_at, "acknowledgement": ACKNOWLEDGEMENT, "real_consent": False,
                "provider_dispatch_authorized": False, "production_qualified": False}

    def _view(self, cx, row, receipt, *, replayed=False):
        saved = cx.execute(f"SELECT * FROM {_ACK} WHERE quote_id=?", (row["id"],)).fetchone()
        ack = _verified(saved) if saved else None
        if ack is not None:
            _require(type(ack["recorded_at"]) is int
                     and receipt["issued_at"] <= ack["recorded_at"] < receipt["expires_at"]
                     and canonical(ack) == canonical(self._expected_ack(receipt, row["sha256"], ack["recorded_at"])), HOLD)
        return {"schema_version": SCHEMA, "status": "acknowledged" if ack is not None else "prepared",
                "receipt": receipt, "receipt_sha256": row["sha256"], "acknowledgement": ack,
                "acknowledgement_text": ACKNOWLEDGEMENT, "replayed": replayed, "real_consent": False,
                "provider_dispatch_authorized": False, "production_qualified": False}

    def read(self, run_id):
        with self.reader.repair.continuity._review_lock(), self.store.tx(False, share_reads=True, timeout=.25) as cx:
            self.reader.selection._key(cx, run_id)
            row = self._latest(cx, run_id) if _layout(cx) else None
            if row is None:
                return {"schema_version": SCHEMA, "status": "empty", "receipt": None,
                        "real_consent": False, "provider_dispatch_authorized": False, "production_qualified": False}
            receipt = self._current(cx, run_id, row, self._now())
            return self._view(cx, row, receipt)

    def prepare(self, run_id, *, request_id, expected_version, basis_sha256):
        _require(_matches(_TOKEN, request_id) and _matches(_SHA, basis_sha256), HOLD)
        _verify_version(expected_version)
        with self.reader.repair.continuity._review_lock(), self.store.tx(share_reads=True, timeout=.25) as cx:
            basis = self.reader._current_locked(cx, run_id, expected_selection=expected_version,
                                                expected_basis_sha256=basis_sha256)
            self._require_local_sources(cx, basis)
            now = self._now()
            _layout(cx, create=True)
            existing = cx.execute(f"SELECT * FROM {_QUOTE} WHERE run_id=? AND request_id=?",
                                   (run_id, request_id)).fetchone()
            if existing:
                latest = self._latest(cx, run_id)
                _require(latest is not None and latest["id"] == existing["id"], STALE)
                value = self._current(cx, run_id, existing, now)
                _require(value["basis_sha256"] == basis_sha256 and
                         value["selection_version"] == asdict(expected_version), STALE)
                return self._view(cx, existing, value, replayed=True)
            _require(cx.execute(f"SELECT count(*) FROM {_QUOTE}").fetchone()[0] < MAX_RECORDS, HOLD)
            value = self._receipt(basis, receipt_id="repair_rehearsal_" + uuid.uuid4().hex, issued_at=now)
            row = {"id": value["receipt_id"], "sha256": digest_json(value)}
            cx.execute(f"INSERT INTO {_QUOTE} VALUES (?,?,?,?,?)",
                       (row["id"], run_id, request_id, canonical(value), row["sha256"]))
            return self._view(cx, row, value)

    def acknowledge(self, run_id, *, receipt_id, receipt_sha256, synthetic_work_units, acknowledgement, confirmed):
        _require(_matches(_RECEIPT, receipt_id) and _matches(_SHA, receipt_sha256)
                 and type(synthetic_work_units) is int and synthetic_work_units > 0
                 and confirmed is True and acknowledgement == ACKNOWLEDGEMENT, HOLD)
        with self.reader.repair.continuity._review_lock(), self.store.tx(share_reads=True, timeout=.25) as cx:
            self.reader.selection._key(cx, run_id)
            _require(_layout(cx), STALE)
            row, now = self._latest(cx, run_id), self._now()
            _require(row is not None and row["id"] == receipt_id and row["sha256"] == receipt_sha256, STALE)
            receipt = self._current(cx, run_id, row, now)
            now = self._now()
            _require(receipt["issued_at"] <= now < receipt["expires_at"], STALE)
            _require(receipt["synthetic_work_units"] == synthetic_work_units, HOLD)
            prior = self._view(cx, row, receipt, replayed=True)
            if prior["acknowledgement"] is not None:
                return prior
            ack = self._expected_ack(receipt, receipt_sha256, now)
            cx.execute(f"INSERT INTO {_ACK} VALUES (?,?,?)", (receipt_id, canonical(ack), digest_json(ack)))
            return self._view(cx, row, receipt)
