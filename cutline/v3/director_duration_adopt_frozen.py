"""Explicit private offline duration adoption bound to the latest verified Freeze.

Never called on Preview, Freeze, Import or provider execution. A historical
receipt is display evidence, not authority for another adoption or an import.
"""
from hashlib import sha256
from pathlib import Path
import sqlite3
from uuid import uuid4

from ..db import Conflict
from . import director_draft_freeze as freeze, director_duration_adoption as compiler, director_duration_adoption_store as receipt_store, director_duration_proposal as proposal
from . import duration_intent
from .api import API_VERSION, APIError, fields, read_wsgi_json
from .director_duration_adoption_store import DirectorDurationAdoptionStore, _TABLE, _held as _storage_held
from .director_journal import JournalError
from .duration_intent import DurationIntent
from .execution import canonical, digest_json
from .director_draft_witness import MAX_GENERATION
from .store import V3Store

PATH = "/api/v3/director/duration-adoption"
READ_PATH = PATH + "/receipt"
ACTION_SCHEMA = "cutline.director-duration-adopt-frozen.v2"
TERMINAL_SCHEMA = "cutline.director-duration-adoption-nonadmission.v1"
# Native duration rows cannot occupy the stock Director journal namespace.
_POLICY = "v3_private_duration_adopt_policy"
_BINDING = "v3_private_duration_adopt_binding"
_AUTHORITY_SCHEMA = {
    _POLICY: ("table", """CREATE TABLE v3_private_duration_adopt_policy(
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), owner_identity TEXT NOT NULL,
        epoch TEXT NOT NULL, exact_policy_sha256 TEXT NOT NULL, freeze_policy_sha256 TEXT NOT NULL,
        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))"""),
    _BINDING: ("table", """CREATE TABLE v3_private_duration_adopt_binding(
        request_id TEXT PRIMARY KEY NOT NULL, freeze_request_id TEXT NOT NULL UNIQUE, epoch TEXT NOT NULL,
        packet_sha256 TEXT NOT NULL, receipt_sha256 TEXT NOT NULL)"""),
    "v3_private_duration_adopt_policy_disable_only": ("trigger", """CREATE TRIGGER v3_private_duration_adopt_policy_disable_only
        BEFORE UPDATE ON v3_private_duration_adopt_policy WHEN NOT (
        OLD.enabled=1 AND NEW.enabled=0 AND OLD.singleton=NEW.singleton
        AND OLD.owner_identity=NEW.owner_identity AND OLD.epoch=NEW.epoch
        AND OLD.exact_policy_sha256=NEW.exact_policy_sha256 AND OLD.freeze_policy_sha256=NEW.freeze_policy_sha256)
        BEGIN SELECT RAISE(ABORT,'Native duration authority can only be disabled'); END"""),
}
for _name, _table, _action, _when in (
        ("policy_no_delete", _POLICY, "DELETE", ""),
        ("policy_no_replace", _POLICY, "INSERT", f" WHEN EXISTS(SELECT 1 FROM {_POLICY})"),
        ("binding_no_update", _BINDING, "UPDATE", ""),
        ("binding_no_delete", _BINDING, "DELETE", ""),
        ("binding_no_replace", _BINDING, "INSERT", f" WHEN EXISTS(SELECT 1 FROM {_BINDING}"
          " WHERE request_id=NEW.request_id OR freeze_request_id=NEW.freeze_request_id)")):
    _key = "v3_private_duration_adopt_" + _name
    _AUTHORITY_SCHEMA[_key] = ("trigger", f"CREATE TRIGGER {_key} BEFORE {_action} ON {_table}"
                               f"{_when} BEGIN SELECT RAISE(ABORT,'Native duration history is immutable'); END")

_FIELDS = {"api_version", "schema_version", "request_id", "draft_id", "freeze_request_id",
           "preview_digest", "snapshot_sha256", "witness_sha256", "generation", "authority_epoch"}


def _adapter(studio, environ=None):
    legacy, accounts = freeze._same_scope(studio)
    if getattr(studio, "v3_director_duration_adopt_enabled", False) is not True:
        raise freeze._unavailable()
    if environ is not None:
        if environ["REQUEST_METHOD"] != "POST":
            raise APIError(405, "DIRECTOR_ADOPTION_METHOD", "Use the studio's explicit duration controls.")
        if (environ.get("HTTP_ORIGIN") != accounts.origin or freeze._COMMAND_HEADER in environ
                or freeze._NATIVE_EPOCH_HEADER in environ):
            raise freeze._unavailable()
    workspace = V3Store(legacy, freeze._SCOPE, initialize=False)
    return legacy, accounts, DirectorDurationAdoptionStore(workspace, owner_offline_eligible=True, clock=accounts._now)


def _authority_schema(cx):
    rows = cx.execute("SELECT name,type,sql FROM sqlite_master WHERE sql IS NOT NULL AND "
                      "(name GLOB 'v3_private_duration_adopt_*' OR tbl_name IN (?,?)) LIMIT ?",
                      (_POLICY, _BINDING, len(_AUTHORITY_SCHEMA) + 1)).fetchall()
    if not rows:
        return False
    if {r["name"]: (r["type"], " ".join(r["sql"].split())) for r in rows} != {
            n: (kind, " ".join(sql.split())) for n, (kind, sql) in _AUTHORITY_SCHEMA.items()}:
        raise _storage_held()
    return True


def _exact_policy():
    # Trust the enrolled implementation itself, not just the workspace or
    # generic receipt schema. Include the normal Studio route plus auth, parser,
    # exact Freeze/witness implementation, proposal, adoption compiler & store.
    from .. import db, google_accounts, server
    from . import api, execution
    modules = (api, compiler, db, duration_intent, execution, freeze, freeze.witness,
               google_accounts, proposal, receipt_store, server)
    web = Path(server.WEB)
    return digest_json({"action_schema": ACTION_SCHEMA, "terminal_schema": TERMINAL_SCHEMA,
                        "native_ui": {name: _digest_file(web / name) for name in ("director.html", "director.js")},
                        "freeze_authority": freeze._policy(), "native_ingress": _digest_file(Path(__file__)),
                        "implementation": {m.__name__: _digest_file(m) for m in modules}})


def _policy_row(cx, accounts):
    if not _authority_schema(cx):
        raise freeze._unavailable()
    rows = cx.execute(f"SELECT singleton,owner_identity,epoch,exact_policy_sha256,freeze_policy_sha256,enabled "
                      f"FROM {_POLICY} LIMIT 2").fetchall()
    if len(rows) != 1:
        raise _storage_held()
    row = rows[0]
    if (row["singleton"] != 1 or row["owner_identity"] != accounts._identity
            or not freeze._safe_id(row["epoch"]) or not freeze._safe_sha(row["exact_policy_sha256"])
            or not freeze._safe_sha(row["freeze_policy_sha256"]) or row["enabled"] not in (0, 1)):
        raise _storage_held()
    return row


def _guard(cx, accounts, cookie, adapter, *, read, epoch=None):
    if accounts._session(cx, cookie, accounts._now()) is None:
        raise APIError(401, "DIRECTOR_ADOPTION_SESSION", "Sign in as the current Google owner.")
    freeze._workspace(cx)
    if not freeze._schema(cx) or not adapter._schema(cx):
        raise freeze._unavailable()
    policy = _policy_row(cx, accounts)
    if epoch is not None and epoch != policy["epoch"]:
        raise freeze._unavailable()
    f = cx.execute(f"SELECT singleton,owner_identity,policy_sha256,enabled FROM {freeze._META} LIMIT 2").fetchall()
    if (len(f) != 1 or tuple(f[0])[:3] != (1, accounts._identity, policy["freeze_policy_sha256"])
            or f[0]["enabled"] not in (0, 1)):
        raise _storage_held()
    if not read and (policy["enabled"] != 1 or f[0]["enabled"] != 1
                     or policy["freeze_policy_sha256"] != freeze._policy()
                     or policy["exact_policy_sha256"] != _exact_policy()):
        raise _storage_held()
    return policy


def enroll_for_operator(studio):
    """Exact private adoption opt-in; no generic Freeze/schema defaults confer authority."""
    legacy, accounts, adapter = _adapter(studio)
    with legacy.tx() as cx:
        freeze._workspace(cx)
        if not freeze._schema(cx):
            raise freeze._unavailable()
        freeze_pin = freeze._policy()
        rows = cx.execute(f"SELECT singleton,owner_identity,policy_sha256,enabled FROM {freeze._META} LIMIT 2").fetchall()
        if len(rows) != 1 or tuple(rows[0]) != (1, accounts._identity, freeze_pin, 1):
            raise _storage_held()
        if _authority_schema(cx) or adapter._schema(cx):
            raise _storage_held()
        adapter._schema(cx, install=True)
        for _, ddl in _AUTHORITY_SCHEMA.values():
            cx.execute(ddl)
        epoch = uuid4().hex
        cx.execute(f"INSERT INTO {_POLICY} VALUES (1,?,?,?,?,1)",
                   (accounts._identity, epoch, _exact_policy(), freeze_pin))
        return epoch


def disable_for_operator(studio):
    """Permanently remove write authority without deleting historical proofs."""
    legacy, accounts, _ = _adapter(studio)
    with legacy.tx() as cx:
        freeze._workspace(cx)
        _policy_row(cx, accounts)
        if cx.execute(f"UPDATE {_POLICY} SET enabled=0 WHERE singleton=1 AND owner_identity=? AND enabled=1",
                      (accounts._identity,)).rowcount != 1:
            raise _storage_held()


def available(studio, cookie, *, read=False):
    """Return only the current writer epoch, or the accessible historical epoch."""
    try:
        legacy, accounts, adapter = _adapter(studio)
        freeze._input({"HTTP_COOKIE": cookie, "HTTP_X_CUTLINE_INTENT": "studio", "CONTENT_TYPE": "application/json",
                      "HTTP_X_CUTLINE_WORKSPACE": "default", "HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/default"})
        with legacy.tx(False) as cx:
            return _guard(cx, accounts, cookie, adapter, read=read)["epoch"]
    except (APIError, compiler.DurationAdoptionError, Conflict, JournalError, sqlite3.Error, OSError):
        return None


def _input(environ, read):
    length = environ.get("CONTENT_LENGTH", "")
    if type(length) is not str or not (1 <= len(length) <= 4) or not length.isascii() or not length.isdecimal() or not 1 <= int(length) <= 1024:
        raise APIError(400, "DIRECTOR_ADOPTION_PACKET", "Use the exact checked draft and bounded duration action.")
    packet = read_wsgi_json(environ)
    fields(packet, _FIELDS if read else _FIELDS | {"confirmed_use_proposed_length"})
    if (packet["schema_version"] != ACTION_SCHEMA
            or not all(freeze._safe_id(packet[k]) for k in ("request_id", "draft_id", "freeze_request_id", "authority_epoch"))
            or not all(freeze._safe_sha(packet[k]) for k in ("preview_digest", "snapshot_sha256", "witness_sha256"))
            or type(packet["generation"]) is not int or not 1 <= packet["generation"] <= MAX_GENERATION
            or (not read and packet["confirmed_use_proposed_length"] is not True)):
        raise APIError(400, "DIRECTOR_ADOPTION_PACKET", "Use the exact checked draft and explicitly confirm its suggested duration.")
    return packet


def _digest_file(module):
    p = module if isinstance(module, Path) else Path(module.__file__)
    if not 0 < p.stat().st_size <= 256 * 1024:
        raise _storage_held()
    return sha256(p.read_bytes()).hexdigest()


def _evidence(value, preview_sha, *, historical=None):
    d = value["witness"]
    hashes = d["input_digests"]
    if historical is None:
        current_pins = freeze._pins()
        expected_policy, expected_capability = digest_json(current_pins), digest_json(current_pins["capabilities"])
        if hashes["evaluator_policy_sha256"] != expected_policy or hashes["capability_sha256"] != expected_capability:
            raise APIError(409, "DIRECTOR_ADOPTION_STALE", "Check and save the current draft evidence again first.")
        pins = compiler.DurationAdoptionPins(
            _digest_file(proposal), _digest_file(duration_intent), _digest_file(compiler), expected_policy)
    else:
        pins = compiler.DurationAdoptionPins(**historical)
        if pins.director_policy_sha256 != hashes["evaluator_policy_sha256"]:
            raise _storage_held()
    return compiler.DurationAdoptionEvidence(
        freeze._SCOPE, DurationIntent.from_document(d["original_intent"]), d["maximum_frames"],
        d["proposed_preferred_frames"], d["planned_frames"], preview_sha, hashes["draft_sha256"],
        hashes["source_sha256"], hashes["response_sha256"], hashes["manifest_sha256"],
        hashes["compiled_revision_sha256"], pins)


def _check_binding(stored, exact, command, adapter):
    existing = stored["receipt"]
    replay = compiler.compile_adoption_receipt(adapter.scope, command, exact, receipt_id=existing["receipt_id"],
                                              issued_at=existing["issued_at"])
    if canonical(replay) != canonical(stored):
        raise APIError(409, "DIRECTOR_ADOPTION_REPLAY", "The request belongs to another checked duration.")
    return stored


def _packet_hash(packet):
    return digest_json({key: packet[key] for key in _FIELDS})


def _native_binding(cx, request_id):
    return cx.execute(f"SELECT request_id,freeze_request_id,epoch,packet_sha256,receipt_sha256 FROM {_BINDING}"
                      " WHERE request_id=?", (request_id,)).fetchone()


def _terminal(packet):
    # Only used after verifying an immutable competing receipt for this
    # exact Freeze under the current adopted epoch. Its unique key precludes
    # this request ID from ever committing there, even after a lost response.
    return {"api_version": API_VERSION, "schema_version": TERMINAL_SCHEMA,
            "outcome": "different_request_permanently_owns_frozen_revision",
            "request_id": packet["request_id"], "draft_id": packet["draft_id"],
            "freeze_request_id": packet["freeze_request_id"], "authority_epoch": packet["authority_epoch"],
            "witness_sha256": packet["witness_sha256"], "preview_digest": packet["preview_digest"],
            "snapshot_sha256": packet["snapshot_sha256"], "generation": packet["generation"]}


def handle(studio, environ):
    path = environ["PATH_INFO"]
    if path not in (PATH, READ_PATH):
        raise freeze._unavailable()
    read = path == READ_PATH
    cookie = freeze._input(environ)
    try:
        legacy, accounts, adapter = _adapter(studio, environ)
        with legacy.tx(False) as cx:
            _guard(cx, accounts, cookie, adapter, read=read)
        packet = _input(environ, read)
        with legacy.tx(not read) as cx:
            authority = _guard(cx, accounts, cookie, adapter, read=read, epoch=packet["authority_epoch"])
            head, history = freeze._draft(cx, packet["draft_id"])
            selected = history.get(packet["freeze_request_id"])
            if (selected is None or selected[:2] != (packet["preview_digest"], packet["snapshot_sha256"])
                    or selected[2]["witness_sha256"] != packet["witness_sha256"]
                    or selected[2]["witness"]["generation"] != packet["generation"]):
                raise APIError(409, "DIRECTOR_ADOPTION_STALE", "Check and save the exact draft evidence again first.")
            scope, draft_revision_id, request_id = adapter.scope, packet["freeze_request_id"], packet["request_id"]
            native = _native_binding(cx, request_id)
            prior = adapter._lookup(cx, request_id)
            if native is not None or prior is not None:
                if (native is None or prior is None or tuple(native) != (request_id, draft_revision_id,
                        authority["epoch"], _packet_hash(packet), prior["receipt_sha256"])):
                    raise APIError(409, "DIRECTOR_ADOPTION_REPLAY", "The request belongs to another checked duration.")
                exact = _evidence(selected[2], selected[0],
                                  historical=prior["receipt"]["binding"]["policy_pins"])
            else:
                other = cx.execute(f"SELECT request_id FROM {_BINDING} WHERE freeze_request_id=?",
                                   (draft_revision_id,)).fetchone()
                if other is not None:
                    competing_id = other["request_id"]
                    competing = _native_binding(cx, competing_id)
                    proof = adapter._lookup(cx, competing_id)
                    bound = {**packet, "request_id": competing_id}
                    if (not freeze._safe_id(competing_id) or proof is None
                            or tuple(competing) != (competing_id, draft_revision_id, authority["epoch"],
                                                    _packet_hash(bound), proof["receipt_sha256"])):
                        raise _storage_held()
                    pins = proof["receipt"]["binding"]["policy_pins"]
                    evidence = _evidence(selected[2], selected[0], historical=pins)
                    binding = evidence.to_binding(scope, draft_revision_id)
                    if canonical(binding) != canonical(proof["receipt"]["binding"]):
                        raise _storage_held()
                    return 200, _terminal(packet)
                if read:
                    raise APIError(404, "DIRECTOR_ADOPTION_EMPTY", "No matching saved duration receipt was found.")
                if head is None or (head.generation, head.witness_sha256) != (packet["generation"], packet["witness_sha256"]):
                    raise APIError(409, "DIRECTOR_ADOPTION_STALE", "Only the latest saved draft can adopt a duration.")
                if cx.execute(f"SELECT 1 FROM {_TABLE} WHERE draft_revision_id=?", (draft_revision_id,)).fetchone():
                    raise _storage_held()
                if len(cx.execute(f"SELECT 1 FROM {_TABLE} LIMIT 128").fetchall()) >= 128:
                    raise _storage_held()
                exact = _evidence(selected[2], selected[0])
            command = {"schema_version": compiler.COMMAND_SCHEMA, "request_id": request_id,
                       "draft_revision_id": draft_revision_id, "confirmed_use_proposed_length": True,
                       "confirmation_sha256": compiler.confirmation_digest(scope, draft_revision_id, exact)}
            if prior is not None:
                result = _check_binding(prior, exact, command, adapter)
                status, replayed = 200, True
            else:
                receipt_id = uuid4().hex
                result = compiler.compile_adoption_receipt(scope, command, exact, receipt_id=receipt_id, issued_at=accounts._now())
                cx.execute(f"INSERT INTO {_TABLE} VALUES (?,?,?,?,?,?)",
                           (receipt_id, request_id, draft_revision_id, digest_json(command),
                            result["receipt_sha256"], canonical(result["receipt"])))
                cx.execute(f"INSERT INTO {_BINDING} VALUES (?,?,?,?,?)",
                           (request_id, draft_revision_id, authority["epoch"], _packet_hash(packet), result["receipt_sha256"]))
                if accounts._session(cx, cookie, accounts._now()) is None:
                    raise APIError(401, "DIRECTOR_ADOPTION_SESSION", "Sign in as the current Google owner.")
                status, replayed = 201, False
            return status, {"api_version": API_VERSION, "replayed": replayed, "draft_id": packet["draft_id"],
                            "authority_epoch": authority["epoch"], "witness_sha256": packet["witness_sha256"], **result}
    except compiler.DurationAdoptionError as error:
        raise APIError(409, error.code, str(error)) from None
    except (Conflict, JournalError, sqlite3.Error, OSError):
        raise freeze._held() from None
