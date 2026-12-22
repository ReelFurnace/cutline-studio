"""Private claim-to-playback links. They record declarations, never factual approval."""
from hashlib import sha256
import re
import sqlite3

from ..db import Conflict
from .execution import canonical, digest_json
from .review_service import MAX_DOCUMENT_BYTES, ReviewError, _load, _request, _sql
from .timeline import validate_timeline

SCHEMA = "cutline.claim-observations.v1"
TABLE = "v3_claim_observations"  # Outside the frozen v3_review_* schema boundary.
KINDS = {"narration_heard": "audio_playback", "on_screen_seen": "temporal_segment"}
MAX_LINKS = 128
_SHA = re.compile(r"[0-9a-f]{64}")
_EVIDENCE = re.compile(r"evidence_[0-9a-f]{32}")
_FIELDS = {"request_id", "basis", "claim", "channel", "evidence_id", "start_frame", "end_frame", "confirmed"}
_OBJECTS = {TABLE: ("table", f"""CREATE TABLE {TABLE} (
    session_id TEXT NOT NULL REFERENCES v3_review_sessions(id),
    request_id TEXT NOT NULL, relation_sha256 TEXT NOT NULL,
    document TEXT NOT NULL, document_sha256 TEXT NOT NULL,
    PRIMARY KEY(session_id,request_id), UNIQUE(session_id,relation_sha256))""")}
for _verb in ("UPDATE", "DELETE"):
    _name = TABLE + "_no_" + _verb.lower()
    _OBJECTS[_name] = ("trigger", f"CREATE TRIGGER {_name} BEFORE {_verb} ON {TABLE}"
                       " BEGIN SELECT RAISE(ABORT,'Claim observation history is immutable'); END")
_OBJECTS[TABLE + "_no_replace"] = ("trigger",
    f"CREATE TRIGGER {TABLE}_no_replace BEFORE INSERT ON {TABLE} "
    f"WHEN EXISTS (SELECT 1 FROM {TABLE} WHERE rowid=NEW.rowid OR (session_id=NEW.session_id AND "
    "(request_id=NEW.request_id OR relation_sha256=NEW.relation_sha256))) "
    "BEGIN SELECT RAISE(ABORT,'Claim observation history is immutable'); END")


def unavailable():
    return ReviewError(404, "FACTUAL_OBSERVATIONS_UNAVAILABLE", "Claim observations are not available for this review.")


def held():
    return ReviewError(409, "FACTUAL_OBSERVATIONS_HELD", "The saved claim observation could not be checked.")


def _schema(cx, *, create=False):
    objects = {r["name"]: (r["type"], _sql(r["sql"] or "")) for r in cx.execute(
        "SELECT name,type,sql FROM sqlite_master WHERE name=? OR name GLOB ? "
        "OR (tbl_name=? AND name NOT GLOB 'sqlite_autoindex_*')", (TABLE, TABLE + "_*", TABLE))}
    if not objects:
        if create:
            for _, sql in _OBJECTS.values():
                cx.execute(sql)
        return create
    if objects != {name: (kind, _sql(sql)) for name, (kind, sql) in _OBJECTS.items()}:
        raise held()
    return True


def _validate(data):
    if type(data) is not dict or set(data) != _FIELDS:
        raise ReviewError(400, "FACTUAL_OBSERVATION_FIELDS", "Choose a declared claim, saved observation and exact interval.")
    _request(data["request_id"])
    if (type(data["basis"]) is not str or not _SHA.fullmatch(data["basis"])
            or type(data["claim"]) is not int or not 1 <= data["claim"] <= MAX_LINKS
            or type(data["channel"]) is not str or data["channel"] not in KINDS
            or type(data["evidence_id"]) is not str or not _EVIDENCE.fullmatch(data["evidence_id"])
            or type(data["start_frame"]) is not int or type(data["end_frame"]) is not int
            or data["confirmed"] is not True):
        raise ReviewError(400, "FACTUAL_OBSERVATION_FIELDS", "Choose a saved interval and explicitly confirm what you heard or saw.")


def _inputs(reader, view, lineage):
    plan = lineage["binding"]
    claims = plan["review"]["claims"]
    saved = view["binding"]
    if (not 1 <= len(claims) <= MAX_LINKS
            or sum(len(c["statement"].encode("utf-8")) for c in claims) > MAX_DOCUMENT_BYTES):
        raise held()
    key = {"schema_version": SCHEMA, "scope": saved["scope"], "principal_id": reader.principal_id,
           "run_id": view["run_id"], "session_id": view["session_id"], "review_sha256": digest_json(saved),
           "plan_sha256": lineage["plan_sha256"], "admission_sha256": lineage["admission"]["admission_sha256"],
           "source_context_revision_id": plan["source_context_revision_id"],
           "source_context_sha256": plan["source_context_sha256"], "claims_sha256": plan["claims_sha256"]}
    return digest_json(key), claims


def _timeline(reader, view):
    pinned = view["binding"]["artifacts"]["_timeline"]
    asset = reader.assets.get(pinned["revision_id"])
    if (asset.sha256 != pinned["sha256"] or asset.size_bytes != pinned["size_bytes"]
            or not 0 < asset.size_bytes <= MAX_DOCUMENT_BYTES):
        raise held()
    with reader.assets.path(asset, verify=True).open("rb") as stream:
        raw = stream.read(MAX_DOCUMENT_BYTES + 1)
    if len(raw) != asset.size_bytes or sha256(raw).hexdigest() != asset.sha256:
        raise held()
    value = validate_timeline(_load(raw))
    if value["duration_frames"] != view["binding"]["context"]["frames"]:
        raise held()
    return value


def _relation(view, claims, timeline, data):
    if not 1 <= data["claim"] <= len(claims):
        raise ReviewError(400, "FACTUAL_OBSERVATION_CLAIM", "Choose a claim declared for this exact export.")
    found = next((item for item in view["evidence"] if item["id"] == data["evidence_id"]), None)
    start, end = data["start_frame"], data["end_frame"]
    if (found is None or found["kind"] != KINDS[data["channel"]]
            or not 0 <= found["start_frame"] <= start < end <= found["end_frame"] <= timeline["duration_frames"]):
        raise ReviewError(400, "FACTUAL_OBSERVATION_INTERVAL", "Use an observation of the matching kind and a range inside it. Captions are not heard or on-screen evidence.")
    if data["channel"] == "narration_heard" and not any(
            e["kind"] == "narration" and e["start_frame"] <= start
            and end <= e["start_frame"] + e["sample_count"] * 30 // e["sample_rate"] for e in timeline["audio"]):
        raise ReviewError(400, "FACTUAL_OBSERVATION_INTERVAL", "The spoken interval must be within one measured narration placement, not silence.")
    return {"basis": data["basis"], "claim_sha256": digest_json(claims[data["claim"] - 1]),
            "claim": data["claim"], "channel": data["channel"], "evidence_id": found["id"],
            "evidence_sha256": digest_json(found), "start_frame": start, "end_frame": end}


def _records(cx, view, basis, claims, timeline):
    if not _schema(cx):
        return []
    rows = cx.execute(f"SELECT * FROM {TABLE} WHERE session_id=? ORDER BY rowid LIMIT ?",
                      (view["session_id"], MAX_LINKS + 1)).fetchall()
    if len(rows) > MAX_LINKS:
        raise held()
    if not rows:
        return []
    records = []
    for row in rows:
        try:
            doc = _load(row["document"])
            data = doc["request"]
            _validate(data)
            if (data["basis"] != basis or row["request_id"] != data["request_id"]
                    or doc["relation"] != _relation(view, claims, timeline, data)
                    or digest_json(doc) != row["document_sha256"]
                    or digest_json(doc["relation"]) != row["relation_sha256"]
                    or set(doc) != {"schema_version", "request", "relation", "linked_at"}
                    or doc["schema_version"] != SCHEMA
                    or type(doc["linked_at"]) is not int or not view["created_at"] <= doc["linked_at"] < view["expires_at"]):
                raise held()
            records.append(doc)
        except (ReviewError, ValueError, TypeError, KeyError, IndexError):
            raise held() from None
    return records


def _panel(basis, claims, records, timeline):
    return {"schema_version": SCHEMA, "basis": basis,
            "source_support": "inconclusive", "review_basis": "personal_declaration",
            "narration_windows": [[e["start_frame"], e["start_frame"] + e["sample_count"] * 30 // e["sample_rate"]]
                                  for e in timeline["audio"] if e["kind"] == "narration"
                                  and e["sample_count"] * 30 >= e["sample_rate"]],
            "claims": [{"ordinal": i, "statement": claim["statement"]} for i, claim in enumerate(claims, 1)],
            "links": [{k: record["relation"][k] for k in ("claim", "channel", "evidence_id", "start_frame", "end_frame")}
                      for record in records]}


def _declared(view, lineage):
    plan = lineage["binding"]["review"]
    return {**view, "declared_factual_context": {"claims_count": len(plan["claims"]), "sources_count": len(plan["sources"])}}


def _receipt(data):
    return {**data, "status": "recorded"}


def session_panel(reader, cx, run_id, session_id, *, strict=False, request_id=None):
    reader._schema(cx)
    session = reader._session(cx, run_id, session_id)
    view = reader._view(cx, session)
    snapshot = view
    if request_id is not None and view["hold_reason"] == "REVIEW_SESSION_EXPIRED":
        reader._current(cx, session, writable=False)
        snapshot = {**view, "current_binding": True}
    lineage = reader._declared_factual_lineage(cx, snapshot)
    if lineage is None:
        if strict:
            raise unavailable()
        return view
    view = _declared(view, lineage)
    try:
        basis, claims = _inputs(reader, view, lineage)
        timeline = _timeline(reader, view)
        records = _records(cx, view, basis, claims, timeline)
        response = {**view, "factual_observations": _panel(basis, claims, records, timeline)}
        if request_id is not None:
            prior = next((r["request"] for r in records if r["request"]["request_id"] == request_id), None)
            response["factual_observation_receipt"] = (_receipt(prior) if prior is not None else
                {"status": "not_found", "request_id": request_id})
        return response
    except (Conflict, ReviewError, sqlite3.Error, OSError, ValueError, TypeError, KeyError, IndexError):
        # Stay fail-closed and preserve existing session detail/ratings.
        if strict:
            raise held() from None
        return view


def attach(reader, cx, run_id, session_id, data):
    """Caller owns the current authenticated workspace writer/rollback boundary."""
    _validate(data)
    session = reader._session(cx, run_id, session_id)
    view = reader._view(cx, session)
    # Expiration blocks new links, not receipt of an exact already-saved request.
    snapshot = view
    if view["hold_reason"] == "REVIEW_SESSION_EXPIRED":
        reader._current(cx, session, writable=False)
        snapshot = {**view, "current_binding": True}
    lineage = reader._declared_factual_lineage(cx, snapshot)
    if lineage is None:
        raise unavailable()
    try:
        basis, claims = _inputs(reader, view, lineage)
        if data["basis"] != basis:
            raise ReviewError(409, "FACTUAL_OBSERVATION_STALE", "The saved claim source or video changed. Refresh before linking an observation.")
        timeline = _timeline(reader, view)
        records = _records(cx, view, basis, claims, timeline)
        prior = next((r for r in records if r["request"]["request_id"] == data["request_id"]), None)
        if prior is not None:
            if prior["request"] != data:
                raise ReviewError(409, "REVIEW_REPLAY_CONFLICT", "This request identifier already links different evidence.")
            return {**_declared(view, lineage), "factual_observations": _panel(basis, claims, records, timeline),
                    "factual_observation_receipt": _receipt(prior["request"])}, True
        if view["state"] != "open":
            raise ReviewError(409, "FACTUAL_OBSERVATION_CLOSED", "Start a current open review before linking new observations.")
        relation = _relation(view, claims, timeline, data)
        if any(r["relation"] == relation for r in records):
            raise ReviewError(409, "FACTUAL_OBSERVATION_DUPLICATE", "That observation already links this exact claim and interval.")
        if len(records) >= MAX_LINKS:
            raise ReviewError(429, "FACTUAL_OBSERVATION_LIMIT", "This review reached its claim observation limit.")
        _schema(cx, create=True)
        linked_at = reader._now()
        if not view["created_at"] <= linked_at < view["expires_at"]:
            raise ReviewError(409, "FACTUAL_OBSERVATION_CLOSED", "Start a current open review before linking new observations.")
        doc = {"schema_version": SCHEMA, "request": data, "relation": relation, "linked_at": linked_at}
        cx.execute(f"INSERT INTO {TABLE} VALUES (?,?,?,?,?)", (session_id, data["request_id"], digest_json(relation),
                                                           canonical(doc), digest_json(doc)))
        # No side-effecting read after commit; the client can replay these same bytes.
        return {**_declared(view, lineage), "factual_observations": _panel(basis, claims, [*records, doc], timeline),
                "factual_observation_receipt": _receipt(data)}, False
    except (Conflict, sqlite3.Error, OSError, ValueError, TypeError, KeyError, IndexError):
        raise held() from None
