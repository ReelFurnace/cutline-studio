"""Explicitly enrolled, initialized-only owner/default Director draft history.

This is a digest-only Freeze, not duration adoption, import or provider authority.
Ordinary startup and requests never install this ledger.
"""
from hashlib import sha256
from pathlib import Path
import json
import re
import sqlite3

from ..db import Conflict, Store
from ..google_accounts import SESSION_COOKIE
from ..workspaces import COOKIE as WORKSPACE_COOKIE
from . import api as request_api, director_draft_witness as witness, director_duration_proposal as proposal
from .api import API_VERSION, MAX_BODY, APIError, fields, read_json, read_wsgi_json, request_size_error
from .director_journal import JournalError, _pins
from .duration_intent import DurationIntent
from .execution import TrustedScope, canonical, digest_json

PATH = "/api/v3/director/draft-freeze"
READ_PATH = PATH + "/receipt"
COMMAND = "freeze-v2"
RECEIPT_QUERY = "cutline.director-draft-freeze-receipt-query.v2"
_COMMAND_HEADER = "HTTP_X_CUTLINE_DRAFT_COMMAND"
_NATIVE_EPOCH_HEADER = "HTTP_X_CUTLINE_DURATION_AUTHORITY"
_COMMAND_LIMIT = 315
_COMMAND = re.compile(
    r"freeze-v2\.([a-f0-9]{32})\.([a-f0-9]{32})\.(0|[1-9][0-9]{0,15})\."
    r"(-|[a-f0-9]{64})\.([a-f0-9]{64})\.([a-f0-9]{64})\.save-digest-only"
)
_SCOPE = TrustedScope("owner", "default")
_ID = re.compile(r"[a-f0-9]{32}")
_SHA = re.compile(r"[a-f0-9]{64}")
_MAX_HISTORY = 128
# Stock DirectorJournal owns the disjoint v3_director_* identity namespace.
# Its existing strict roster is not loosened for this separate opt-in ledger.
_META = "v3_private_duration_freeze_policy"
_TABLE = "v3_private_duration_freeze_history"
_SCHEMA = {
    _META: ("table", """CREATE TABLE v3_private_duration_freeze_policy (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), owner_identity TEXT NOT NULL,
        policy_sha256 TEXT NOT NULL, enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))"""),
    _TABLE: ("table", """CREATE TABLE v3_private_duration_freeze_history (
        request_id TEXT PRIMARY KEY NOT NULL, draft_id TEXT NOT NULL, generation INTEGER NOT NULL,
        preview_sha256 TEXT NOT NULL, body_sha256 TEXT NOT NULL, witness_sha256 TEXT NOT NULL,
        document_json TEXT NOT NULL CHECK(length(CAST(document_json AS BLOB)) <= 8192),
        UNIQUE(draft_id,generation))"""),
    "v3_private_duration_freeze_policy_disable_only": ("trigger", """CREATE TRIGGER v3_private_duration_freeze_policy_disable_only
        BEFORE UPDATE ON v3_private_duration_freeze_policy WHEN NOT (
        OLD.enabled=1 AND NEW.enabled=0 AND OLD.singleton=NEW.singleton
        AND OLD.owner_identity=NEW.owner_identity AND OLD.policy_sha256=NEW.policy_sha256)
        BEGIN SELECT RAISE(ABORT,'Director Freeze policy can only be disabled'); END"""),
    "v3_private_duration_freeze_policy_no_delete": ("trigger", """CREATE TRIGGER v3_private_duration_freeze_policy_no_delete
        BEFORE DELETE ON v3_private_duration_freeze_policy
        BEGIN SELECT RAISE(ABORT,'Director Freeze policy cannot be removed'); END"""),
    "v3_private_duration_freeze_policy_no_replace": ("trigger", """CREATE TRIGGER v3_private_duration_freeze_policy_no_replace
        BEFORE INSERT ON v3_private_duration_freeze_policy WHEN EXISTS(SELECT 1 FROM v3_private_duration_freeze_policy)
        BEGIN SELECT RAISE(ABORT,'Director Freeze policy cannot be replaced'); END"""),
    "v3_private_duration_freeze_history_no_update": ("trigger", """CREATE TRIGGER v3_private_duration_freeze_history_no_update
        BEFORE UPDATE ON v3_private_duration_freeze_history
        BEGIN SELECT RAISE(ABORT,'Director Freeze history is immutable'); END"""),
    "v3_private_duration_freeze_history_no_delete": ("trigger", """CREATE TRIGGER v3_private_duration_freeze_history_no_delete
        BEFORE DELETE ON v3_private_duration_freeze_history
        BEGIN SELECT RAISE(ABORT,'Director Freeze history is immutable'); END"""),
    "v3_private_duration_freeze_history_no_replace": ("trigger", """CREATE TRIGGER v3_private_duration_freeze_history_no_replace
        BEFORE INSERT ON v3_private_duration_freeze_history WHEN EXISTS(
        SELECT 1 FROM v3_private_duration_freeze_history WHERE request_id=NEW.request_id
        OR (draft_id=NEW.draft_id AND generation=NEW.generation))
        BEGIN SELECT RAISE(ABORT,'Director Freeze history cannot be replaced'); END"""),
}
_SCOPE_HEADERS = [("X-Cutline-Workspace", "default"), ("X-Cutline-Review-Scope", "owner/default")]


def _held():
    return APIError(409, "DIRECTOR_FREEZE_HELD", "The saved draft history is unavailable. Nothing was changed.")


def _unavailable():
    return APIError(404, "DIRECTOR_FREEZE_UNAVAILABLE", "Private offline draft saving is unavailable.")


def _same_scope(studio):
    store, accounts = studio.store, studio.accounts
    if (getattr(studio, "v3_private_duration_freeze_enabled", False) is not True or studio.v3_director_journal_enabled is not True
            or studio.v3_export_technical_status_enabled is not True or studio.live.deployment_enabled
            or accounts.public_signup or not accounts.login_enabled or not accounts.origin
            or type(store) is not Store or store._allow_create or accounts.store is not store
            or studio.workspaces.root is not store or store.workspace_id != "default"):
        raise _unavailable()
    return store, accounts


def _policy():
    versions = {}
    here = Path(__file__).resolve().parent
    for name, file in (("ingress", __file__), ("studio", here.parent / "server.py"),
                       ("proposal", proposal.__file__), ("witness", witness.__file__),
                       ("request_parser", request_api.__file__),
                       ("native_adoption_ingress", here / "director_duration_adopt_frozen.py"),
                       ("native_adoption_wsgi", here / "director_duration_wsgi.py"),
                       ("integration", here / "integration.py"),
                       ("native_adoption_compiler", here / "director_duration_adoption.py"),
                       ("native_adoption_store", here / "director_duration_adoption_store.py")):
        f = Path(file)
        if not 0 < f.stat().st_size <= 256 * 1024:
            raise _held()
        versions[name] = sha256(f.read_bytes()).hexdigest()
    return digest_json({"binding": COMMAND, "receipt_query": RECEIPT_QUERY,
                        "offline": _pins(), "implementation_sha256": versions})


def _schema(cx):
    # An earlier, unshipped pilot used stock Director's prefix. Never create a
    # fresh ledger over those rows nor silently migrate/delete them. The
    # qualified new pilot accepts a pristine disjoint namespace only.
    retired = cx.execute("SELECT 1 FROM sqlite_master WHERE "
                         "name GLOB 'v3_director_freeze_*' OR tbl_name GLOB 'v3_director_freeze_*' OR "
                         "name GLOB 'v3_director_native_adopt_*' OR tbl_name GLOB 'v3_director_native_adopt_*' "
                         "LIMIT 1").fetchone()
    if retired is not None:
        raise _held()
    rows = cx.execute("SELECT name,type,sql FROM sqlite_master WHERE sql IS NOT NULL AND "
                      "(name GLOB 'v3_private_duration_freeze_*' OR tbl_name IN (?,?)) LIMIT ?",
                      (_META, _TABLE, len(_SCHEMA) + 1)).fetchall()
    if not rows:
        return False
    normalize = lambda sql: " ".join(sql.split())
    if {r["name"]: (r["type"], normalize(r["sql"])) for r in rows} != {
            name: (kind, normalize(sql)) for name, (kind, sql) in _SCHEMA.items()}:
        raise _held()
    return True


def _workspace(cx):
    if cx.execute("SELECT 1 FROM owner_workspaces WHERE id='default'").fetchone() is None:
        raise _held()
    registration = cx.execute("SELECT account_id,workspace_id,schema_version FROM v3_workspace "
                              "WHERE singleton=1").fetchone()
    if registration is None or tuple(registration) != ("owner", "default", 1):
        raise _held()


def enroll_for_operator(studio):
    """Explicit trusted offline opt-in; never invoked by Studio or HTTP.

    Only initialize a pristine namespaced ledger on an already initialized
    owner/default studio. Existing or incompatible policy is not migrated.
    """
    store, accounts = _same_scope(studio)
    with store.tx() as cx:
        _workspace(cx)
        if _schema(cx):
            raise _held()
        for _, sql in _SCHEMA.values():
            cx.execute(sql)
        cx.execute(f"INSERT INTO {_META} VALUES (1,?,?,1)", (accounts._identity, _policy()))


def disable_for_operator(studio):
    """Permanent fail-closed tombstone; no deleting or rewriting saved evidence."""
    store, accounts = _same_scope(studio)
    with store.tx() as cx:
        _workspace(cx)
        if not _schema(cx):
            raise _unavailable()
        if cx.execute(f"UPDATE {_META} SET enabled=0 WHERE singleton=1 AND owner_identity=? AND enabled=1",
                      (accounts._identity,)).rowcount != 1:
            raise _held()


def _guard(cx, accounts, cookie, policy):
    if accounts._session(cx, cookie, accounts._now()) is None:
        raise APIError(401, "DIRECTOR_FREEZE_SESSION", "Sign in as the current Google owner.")
    _workspace(cx)
    if not _schema(cx):
        raise _unavailable()
    rows = cx.execute(f"SELECT singleton,owner_identity,policy_sha256,enabled FROM {_META} LIMIT 2").fetchall()
    if len(rows) != 1 or tuple(rows[0]) != (1, accounts._identity, policy, 1):
        raise _held()


def _safe_id(x):
    return type(x) is str and _ID.fullmatch(x) is not None


def _safe_sha(x):
    return type(x) is str and _SHA.fullmatch(x) is not None


def _decode_row(row, head):
    try:
        doc = json.loads(row["document_json"])
        d = doc["result"]["witness"]
        pins = d["input_digests"]
        evidence = witness.DraftWitnessEvidence(
            _SCOPE, DurationIntent.from_document(d["original_intent"]), d["maximum_frames"],
            d["proposed_preferred_frames"], d["planned_frames"], pins["draft_sha256"], pins["source_sha256"],
            pins["response_sha256"], pins["manifest_sha256"], pins["compiled_revision_sha256"],
            pins["evaluator_policy_sha256"], pins["capability_sha256"])
        rebuilt = witness.compile_draft_witness(_SCOPE, {
            "schema_version": witness.COMMAND_VERSION, "request_id": row["request_id"],
            "draft_id": row["draft_id"], "expected_generation": row["generation"] - 1,
            "expected_head_sha256": head.witness_sha256 if head else None,
            "evidence_sha256": d["evidence_sha256"], "confirmed_freeze_digest_only": True}, head, evidence)
        if (canonical({"result": rebuilt, "preview_digest": row["preview_sha256"],
                       "snapshot_sha256": row["body_sha256"]}) != row["document_json"]
                or rebuilt["witness_sha256"] != row["witness_sha256"]
                or not _safe_sha(row["preview_sha256"]) or not _safe_sha(row["body_sha256"])):
            raise _held()
        return rebuilt
    except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
        raise _held() from None


def _draft(cx, draft_id):
    head, history = None, {}
    rows = cx.execute(f"SELECT request_id,draft_id,generation,preview_sha256,body_sha256,witness_sha256,"
                      f"CASE WHEN length(CAST(document_json AS BLOB)) <= 8192 THEN document_json END AS document_json "
                      f"FROM {_TABLE} WHERE draft_id=? ORDER BY generation LIMIT ?",
                      (draft_id, _MAX_HISTORY + 1)).fetchall()
    if len(rows) > _MAX_HISTORY:
        raise _held()
    for row in rows:
        value = _decode_row(row, head)
        d = value["witness"]
        head = witness.VerifiedDraftHead(_SCOPE, draft_id, d["generation"], value["witness_sha256"])
        history[row["request_id"]] = (row["preview_sha256"], row["body_sha256"], value)
    return head, history


def _input(environ):
    if (environ.get("QUERY_STRING", "") != "" or "HTTP_AUTHORIZATION" in environ
            or environ.get("HTTP_X_CUTLINE_INTENT") != "studio"
            or environ.get("CONTENT_TYPE", "").split(";", 1)[0] != "application/json"
            or any(environ.get("HTTP_" + key.upper().replace("-", "_")) != value
                   for key, value in _SCOPE_HEADERS)):
        raise _unavailable()
    cookie = environ.get("HTTP_COOKIE", "")
    if type(cookie) is not str or len(cookie) > 16384:
        raise _unavailable()
    keys = [part.split("=", 1)[0].strip() for part in cookie.split(";")]
    if keys.count(SESSION_COOKIE) != 1 or WORKSPACE_COOKIE in keys:
        raise _unavailable()
    return cookie


def _bounded_command(environ):
    # Strict ASCII grammar intentionally rejects joined/repeated values,
    # noncanonical integers, whitespace, unknown fields and extra versions.
    value = environ.get(_COMMAND_HEADER)
    if type(value) is not str or not 1 <= len(value) <= _COMMAND_LIMIT or not value.isascii():
        raise APIError(400, "DIRECTOR_FREEZE_PACKET", "Use the exact versioned draft request.")
    matched = _COMMAND.fullmatch(value)
    if not matched:
        raise APIError(400, "DIRECTOR_FREEZE_PACKET", "Use the exact versioned draft request.")
    request_id, draft_id, generation, head, preview_sha, body_sha = matched.groups()
    n = int(generation)
    if n >= witness.MAX_GENERATION or (n == 0) != (head == "-"):
        raise APIError(400, "DIRECTOR_FREEZE_PACKET", "Use both the exact generation and draft head.")
    return {"request_id": request_id, "draft_id": draft_id, "expected_generation": n,
            "expected_head_sha256": None if head == "-" else head, "preview_digest": preview_sha,
            "snapshot_sha256": body_sha, "confirmed_freeze_digest_only": True}


def _receipt_query(environ):
    if _COMMAND_HEADER in environ:
        raise APIError(400, "DIRECTOR_FREEZE_PACKET", "Use the exact saved-receipt query.")
    length = environ.get("CONTENT_LENGTH")
    if type(length) is not str or len(length) > 4 or not length.isascii() or not length.isdecimal() or not 1 <= int(length) <= 1024:
        raise APIError(400, "DIRECTOR_FREEZE_PACKET", "Use the bounded saved-receipt query.")
    packet = read_wsgi_json(environ)
    fields(packet, {"api_version", "schema_version", "request_id", "draft_id",
                    "preview_digest", "snapshot_sha256"})
    if (packet["schema_version"] != RECEIPT_QUERY or not _safe_id(packet["request_id"])
            or not _safe_id(packet["draft_id"]) or not _safe_sha(packet["preview_digest"])
            or not _safe_sha(packet["snapshot_sha256"])):
        raise APIError(400, "DIRECTOR_FREEZE_PACKET", "Use the exact saved-receipt query.")
    return packet


def _read_exact_body(environ):
    try:
        size = int(environ.get("CONTENT_LENGTH") or 0)
    except (TypeError, ValueError, OverflowError):
        raise request_size_error() from None
    if not 1 <= size <= MAX_BODY:
        raise request_size_error()
    raw = environ["wsgi.input"].read(size)
    if not isinstance(raw, bytes) or len(raw) != size:
        raise request_size_error()
    return raw


def handle(studio, environ):
    """Called only from the fixed stock WSGI endpoints before catalog selection."""
    store, accounts = _same_scope(studio)
    if environ["REQUEST_METHOD"] != "POST":
        raise APIError(405, "DIRECTOR_FREEZE_METHOD", "Use the studio's explicit draft controls.")
    if environ.get("HTTP_ORIGIN") != accounts.origin:
        raise _unavailable()
    cookie = _input(environ)
    path = environ["PATH_INFO"]
    if path not in (PATH, READ_PATH):
        raise _unavailable()
    read = path == READ_PATH
    native_epoch = environ.get(_NATIVE_EPOCH_HEADER)
    native_guard = None
    if _NATIVE_EPOCH_HEADER in environ:
        if read or not _safe_id(native_epoch):
            raise _unavailable()
        from . import director_duration_adopt_frozen as native
        def native_guard(cx):
            _, _, adapter = native._adapter(studio)
            native._guard(cx, accounts, cookie, adapter, read=False, epoch=native_epoch)
    try:
        policy = _policy()
        # Cheap verified scope/session before parsing or evaluating the draft.
        with store.tx(False) as cx:
            _guard(cx, accounts, cookie, policy)
            if native_guard is not None:
                native_guard(cx)
        if read:
            packet = _receipt_query(environ)
        else:
            # The exact already-checked API request is the *entire* request
            # body. No wrapper overhead or secondary payload limit applies.
            packet = _bounded_command(environ)
            raw = _read_exact_body(environ)
            if sha256(raw).hexdigest() != packet["snapshot_sha256"]:
                raise APIError(409, "DIRECTOR_FREEZE_CHANGED", "Check the current draft again before saving.")
            approved, evidence = proposal.evaluate(_SCOPE, read_json(raw))
            if approved["preview_digest"] != packet["preview_digest"]:
                raise APIError(409, "DIRECTOR_FREEZE_CHANGED", "Check the current draft again before saving.")
        request_id, draft_id, expected, exact_body = (
            packet[k] for k in ("request_id", "draft_id", "preview_digest", "snapshot_sha256"))
        with store.tx(not read) as cx:
            current_policy = _policy()
            _guard(cx, accounts, cookie, current_policy)
            if native_guard is not None:
                native_guard(cx)
            if current_policy != policy:
                raise _held()
            head, history = _draft(cx, draft_id)
            prior = history.get(request_id)
            if prior is not None:
                if prior[:2] != (expected, exact_body):
                    raise APIError(409, "DIRECTOR_FREEZE_REPLAY", "The request belongs to a different checked draft.")
                if not read:
                    d = prior[2]["witness"]
                    if (packet["expected_generation"], packet["expected_head_sha256"]) != (
                            d["generation"] - 1, d["previous_witness_sha256"]):
                        raise APIError(409, "DIRECTOR_FREEZE_REPLAY", "The request belongs to a different checked draft.")
                return 200, {"api_version": API_VERSION, "replayed": True, "preview_digest": expected,
                             "snapshot_sha256": exact_body, **prior[2]}
            if read:
                raise APIError(404, "DIRECTOR_FREEZE_EMPTY", "No matching saved draft was found.")
            if cx.execute(f"SELECT 1 FROM {_TABLE} WHERE request_id=?", (request_id,)).fetchone():
                raise APIError(409, "DIRECTOR_FREEZE_REPLAY", "The request belongs to a different checked draft.")
            if cx.execute(f"SELECT count(*) FROM (SELECT 1 FROM {_TABLE} LIMIT ?)", (_MAX_HISTORY,)).fetchone()[0] >= _MAX_HISTORY:
                raise _held()
            command = {k: packet[k] for k in ("request_id", "draft_id", "expected_generation",
                                             "expected_head_sha256", "confirmed_freeze_digest_only")}
            command.update(schema_version=witness.COMMAND_VERSION,
                           evidence_sha256=witness.draft_evidence_digest(_SCOPE, evidence))
            result = witness.compile_draft_witness(_SCOPE, command, head, evidence)
            cx.execute(f"INSERT INTO {_TABLE} VALUES (?,?,?,?,?,?,?)", (
                request_id, draft_id, result["witness"]["generation"], expected, exact_body,
                result["witness_sha256"], canonical({"result": result, "preview_digest": expected,
                                                     "snapshot_sha256": exact_body})))
            if accounts._session(cx, cookie, accounts._now()) is None:
                raise APIError(401, "DIRECTOR_FREEZE_SESSION", "Sign in as the current Google owner.")
            return 201, {"api_version": API_VERSION, "replayed": False, "preview_digest": expected,
                         "snapshot_sha256": exact_body, **result}
    except witness.DraftWitnessError as error:
        raise APIError(409, error.code, str(error)) from None
    except (Conflict, JournalError, sqlite3.Error, OSError):
        raise _held() from None
