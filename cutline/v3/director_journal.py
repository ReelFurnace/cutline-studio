"""Authenticated durable director evidence for explicit offline imports.

Only the fixed local response source below is callable from this service. It
does not own a model transport, credentials, purchase permit or queue admission.
Source text and imported responses remain unverified caller-supplied data.
"""
from contextlib import closing, contextmanager
from dataclasses import asdict
from decimal import Decimal
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
import uuid

from . import audio, director, execution, manifest, plan_assessment
from .execution import canonical, compile_execution, digest_json
from .manifest import Limits, ValidationIssue
from .registry import REGISTRY_VERSION, offline_profiles
from .store import V3Store

SCHEMA = "cutline.director-journal.v1"
SOURCE_SCHEMA = "cutline.director-source-context.v1"
POLICY = "offline-import-journal-2"
MAX_CONTEXTS, MAX_JOBS, MAX_ANCESTRY = 128, 64, 32
MAX_INPUT_BYTES, MAX_DOCUMENT_BYTES = 262144, 2 * 1024 * 1024
_REQUEST = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_CONTEXT = re.compile(r"source_context_[a-f0-9]{32}\Z")
_JOB = re.compile(r"director_job_[a-f0-9]{32}\Z")


class JournalError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class _IncompleteHistory(Exception):
    """A read may validate the recorded prefix without inventing its next step."""


_TABLES = {
    "v3_director_schema": """CREATE TABLE v3_director_schema (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL CHECK(version=1),
        contract TEXT NOT NULL, scope TEXT NOT NULL)""",
    "v3_director_contexts": """CREATE TABLE v3_director_contexts (
        id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, request_digest TEXT NOT NULL,
        parent_id TEXT REFERENCES v3_director_contexts(id), document_json TEXT NOT NULL,
        document_sha256 TEXT NOT NULL, created INTEGER NOT NULL)""",
    "v3_director_jobs": """CREATE TABLE v3_director_jobs (
        id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, request_digest TEXT NOT NULL,
        context_id TEXT NOT NULL REFERENCES v3_director_contexts(id), document_json TEXT NOT NULL,
        document_sha256 TEXT NOT NULL, created INTEGER NOT NULL)""",
    "v3_director_intents": """CREATE TABLE v3_director_intents (
        id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES v3_director_jobs(id),
        ordinal INTEGER NOT NULL CHECK(ordinal BETWEEN 1 AND 3), document_json TEXT NOT NULL,
        document_sha256 TEXT NOT NULL, created INTEGER NOT NULL, UNIQUE(job_id,ordinal))""",
    "v3_director_responses": """CREATE TABLE v3_director_responses (
        attempt_id TEXT PRIMARY KEY REFERENCES v3_director_intents(id),
        document_json TEXT NOT NULL, document_sha256 TEXT NOT NULL, created INTEGER NOT NULL)""",
    "v3_director_assessments": """CREATE TABLE v3_director_assessments (
        attempt_id TEXT PRIMARY KEY REFERENCES v3_director_intents(id),
        document_json TEXT NOT NULL, document_sha256 TEXT NOT NULL, created INTEGER NOT NULL)""",
    "v3_director_results": """CREATE TABLE v3_director_results (
        job_id TEXT PRIMARY KEY REFERENCES v3_director_jobs(id),
        document_json TEXT NOT NULL, document_sha256 TEXT NOT NULL, created INTEGER NOT NULL)""",
}
_COLLISIONS = {
    "v3_director_schema": "singleton=NEW.singleton",
    "v3_director_contexts": "id=NEW.id OR request_id=NEW.request_id",
    "v3_director_jobs": "id=NEW.id OR request_id=NEW.request_id",
    "v3_director_intents": "id=NEW.id OR (job_id=NEW.job_id AND ordinal=NEW.ordinal)",
    "v3_director_responses": "attempt_id=NEW.attempt_id",
    "v3_director_assessments": "attempt_id=NEW.attempt_id",
    "v3_director_results": "job_id=NEW.job_id",
}
_OBJECTS = {name: ("table", sql) for name, sql in _TABLES.items()}
for _table in _TABLES:
    for _action in ("UPDATE", "DELETE"):
        _name = _table + "_no_" + _action.lower()
        _OBJECTS[_name] = ("trigger", f"CREATE TRIGGER {_name} BEFORE {_action} ON {_table} "
            "BEGIN SELECT RAISE(ABORT,'Director history is immutable'); END")
    _name = _table + "_no_replace"
    _OBJECTS[_name] = ("trigger", f"CREATE TRIGGER {_name} BEFORE INSERT ON {_table} "
        f"WHEN EXISTS (SELECT 1 FROM {_table} WHERE rowid=NEW.rowid OR {_COLLISIONS[_table]}) "
        "BEGIN SELECT RAISE(ABORT,'Director history cannot be replaced'); END")


def _schema_objects(cx):
    # Include attached objects even when their names use another prefix, and
    # SQLite's automatic primary/unique indexes. These are part of the contract.
    return {name: (kind, table, " ".join(sql.strip().rstrip(";").split()) if sql else None)
        for name, kind, table, sql in cx.execute(
            "SELECT name,type,tbl_name,sql FROM sqlite_master "
            "WHERE name GLOB 'v3_director_*' OR tbl_name GLOB 'v3_director_*'")}


@lru_cache(maxsize=1)
def _expected_schema():
    # Derive automatic index identities only from trusted, fixed local DDL,
    # never from the workspace being inspected. The host separately pins its
    # reviewed literal fingerprint and does not import this module.
    with closing(sqlite3.connect(":memory:")) as cx:
        for kind, sql in _OBJECTS.values():
            cx.execute(sql)
        return _schema_objects(cx)


def _hold():
    raise JournalError(409, "DIRECTOR_HISTORY_HOLD", "The saved director evidence is incomplete or inconsistent. Restore compatible history; no new attempt was started.")


def _fields(data, required, optional=()):
    if type(data) is not dict or not set(required) <= data.keys() or data.keys() - set(required) - set(optional):
        raise JournalError(400, "DIRECTOR_FIELDS", "This director request has missing or unsupported fields.")


def _request(value):
    if not isinstance(value, str) or not _REQUEST.fullmatch(value):
        raise JournalError(400, "DIRECTOR_REQUEST_ID", "Use a bounded director request identifier.")


def _load(raw, limit=MAX_DOCUMENT_BYTES):
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError()
            value[key] = item
        return value
    def invalid(_):
        raise ValueError()
    if type(raw) is not str or not 0 < len(raw) <= limit:
        raise ValueError()
    result = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)
    if len(canonical(result).encode("utf-8")) > limit:
        raise ValueError()
    return result


def _bounded_input(value):
    def depth(item, level=0):
        if level > 32:
            raise ValueError()
        if isinstance(item, dict):
            for child in item.values():
                depth(child, level + 1)
        elif isinstance(item, list):
            for child in item:
                depth(child, level + 1)
    try:
        clean = _load(canonical(value), MAX_INPUT_BYTES)
        depth(clean)
        return clean
    except (ValueError, TypeError, RecursionError, UnicodeError, OverflowError):
        raise JournalError(400, "DIRECTOR_INPUT_LIMIT", "Use a bounded, finite JSON director input.") from None


def _document(row):
    try:
        value = _load(row["document_json"])
        if type(value) is not dict or digest_json(value) != row["document_sha256"]:
            _hold()
        return value
    except (ValueError, TypeError, KeyError, RecursionError, UnicodeError, OverflowError):
        _hold()


def _same(left, right):
    # JSON identity is stricter than Python equality (True must not equal 1).
    return canonical(left) == canonical(right)


def _pins():
    # Version labels plus exact local implementation bytes prevent silent reuse
    # of validation semantics after a changed build with an unchanged label.
    sources = {}
    modules = [(module.__name__, Path(module.__file__)) for module in (director, execution, manifest, plan_assessment, audio)]
    for name, path in (*modules, (__name__, Path(__file__))):
        if not 0 < path.stat().st_size <= 2 * 1024 * 1024:
            raise JournalError(503, "DIRECTOR_POLICY_UNAVAILABLE", "The director policy cannot be pinned.")
        sources[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"policy": POLICY, "prompt_version": director.PROMPT_VERSION,
        "response_version": director.RESPONSE_VERSION, "compiler_version": execution.COMPILER_VERSION,
        "registry_version": REGISTRY_VERSION, "capabilities": director._capability_data(offline_profiles()),
        "limits": asdict(Limits()), "implementation_sha256": sources,
        "offline_assessment": plan_assessment.policy_pin(REGISTRY_VERSION, plan_assessment.ENVELOPE),
        "response_provenance": "caller_supplied", "response_source": "offline_import",
        "provider_requests": 0, "newly_model_generated": False}


def _repairable_candidate_findings(validation):
    """Reuse the same service-owned policies as local preview, without admitting work.

    Compiler-held edits (including ordering or trims) already have an explicit
    author-review path: retain those creative drafts rather than consuming
    another response. Account, source, price and media holds aren't attempts.
    """
    if execution.offline_placement_issues(validation.manifest):
        return ()
    assessment = plan_assessment.assess(validation, offline=True, envelope=plan_assessment.ENVELOPE)
    repairable = {"UTTERANCE_LIMIT", "SPEECH_TEXT", "PLAN_NARRATION_BYTES_LIMIT", "PLAN_SOURCE_WORK_LIMIT"}
    return tuple(ValidationIssue(**item) for item in assessment["issues"]
                 if item["code"] in repairable)


class OfflineImportedResponses:
    """Fixed local data source. A request cannot install a callable or transport."""
    def __init__(self, responses):
        self.responses = tuple(responses)

    def __call__(self, request):
        return self.responses[request.attempt - 1]


class DirectorJournal:
    def __init__(self, store: V3Store, *, clock=time.time, initialize=True):
        if type(store) is not V3Store:
            raise TypeError("A trusted authenticated V3Store is required.")
        self.store, self.scope, self.clock = store, store.scope.to_dict(), clock
        with self.store.tx(initialize) as cx:
            self._schema(cx, initialize=initialize)

    def _schema(self, cx, *, initialize=False):
        found = _schema_objects(cx)
        if not found and initialize:
            for kind, sql in _OBJECTS.values():
                cx.execute(sql)
            cx.execute("INSERT INTO v3_director_schema VALUES (1,1,?,?)", (SCHEMA, canonical(self.scope)))
        elif found != _expected_schema():
            raise JournalError(409, "DIRECTOR_SCHEMA_HOLD", "The saved director schema is incomplete or unsupported. No automatic repair is allowed.")
        rows = cx.execute("SELECT singleton,version,contract,scope FROM v3_director_schema").fetchall()
        if len(rows) != 1 or tuple(rows[0]) != (1, 1, SCHEMA, canonical(self.scope)):
            raise JournalError(409, "DIRECTOR_SCHEMA_HOLD", "The director journal belongs to another workspace or version.")

    @contextmanager
    def _tx(self, write=False):
        with self.store.tx(write) as cx:
            self._schema(cx)
            yield cx

    def _now(self):
        value = self.clock()
        if type(value) not in (int, float) or not 0 <= value < 10**12:
            raise JournalError(503, "DIRECTOR_CLOCK", "The director clock is unavailable.")
        return int(value)

    @staticmethod
    def _sources(sources):
        check = {"brief": "Source-context validation", "genre": "validation", "audience": "owner",
            "narration": "none", "factual_mode": "fiction", "duration_policy": {
                "minimum_frames": None, "target_frames": 450, "maximum_frames": 1800},
            "sources": sources, "required_video_modes": []}
        try:
            return director._validate_brief(check)["sources"]
        except director.RequestRejected:
            raise JournalError(400, "DIRECTOR_SOURCES", "Use at most eight bounded source excerpts with unique IDs, titles and supplied HTTPS URLs or null. No URL is fetched.") from None

    def _context(self, cx, revision_id, seen=()):
        if not isinstance(revision_id, str) or not _CONTEXT.fullmatch(revision_id):
            raise JournalError(404, "DIRECTOR_CONTEXT_UNAVAILABLE", "The source-context revision is unavailable in this workspace.")
        row = cx.execute("SELECT * FROM v3_director_contexts WHERE id=?", (revision_id,)).fetchone()
        if row is None:
            raise JournalError(404, "DIRECTOR_CONTEXT_UNAVAILABLE", "The source-context revision is unavailable in this workspace.")
        value = _document(row)
        try:
            if (set(value) != {"schema_version", "revision_id", "scope", "principal_id", "input", "parent_sha256", "source_status"}
                    or value["schema_version"] != SOURCE_SCHEMA or value["revision_id"] != revision_id
                    or value["scope"] != self.scope or value["principal_id"] != self.scope["account_id"]
                    or value["source_status"] != "supplied_unverified" or value["input"]["request_id"] != row["request_id"]
                    or digest_json(value["input"]) != row["request_digest"] or value["input"]["parent_revision_id"] != row["parent_id"]
                    or self._sources(value["input"]["sources"]) != value["input"]["sources"]):
                _hold()
            if revision_id in seen or len(seen) >= MAX_ANCESTRY:
                _hold()
            if row["parent_id"]:
                parent = self._context(cx, row["parent_id"], (*seen, revision_id))
                if value["parent_sha256"] != digest_json(parent):
                    _hold()
            elif value["parent_sha256"] is not None:
                _hold()
            return value
        except (ValueError, TypeError, KeyError, RecursionError, JournalError):
            _hold()

    def create_context(self, data):
        _fields(data, {"request_id", "sources"}, {"parent_revision_id"})
        _request(data["request_id"])
        data = _bounded_input({**data, "parent_revision_id": data.get("parent_revision_id")})
        sources = self._sources(data["sources"])
        with self._tx(True) as cx:
            previous = cx.execute("SELECT * FROM v3_director_contexts WHERE request_id=?", (data["request_id"],)).fetchone()
            if previous:
                if previous["request_digest"] != digest_json(data):
                    raise JournalError(409, "DIRECTOR_REPLAY_CONFLICT", "This source request identifier belongs to different input.")
                return {**self._context(cx, previous["id"]), "replayed": True}
            parent = self._context(cx, data["parent_revision_id"]) if data["parent_revision_id"] is not None else None
            if parent:
                # Check the new link too, before committing an unreadable chain.
                depth, ancestor_id = 1, parent["input"]["parent_revision_id"]
                while ancestor_id:
                    depth += 1
                    ancestor_id = cx.execute("SELECT parent_id FROM v3_director_contexts WHERE id=?", (ancestor_id,)).fetchone()[0]
                if depth >= MAX_ANCESTRY:
                    raise JournalError(409, "DIRECTOR_CONTEXT_LIMIT", "The source-context lineage reached its bounded revision limit.")
            if cx.execute("SELECT count(*) FROM v3_director_contexts").fetchone()[0] >= MAX_CONTEXTS:
                raise JournalError(429, "DIRECTOR_CONTEXT_LIMIT", "The retained source-context limit was reached. Preserve history before a reviewed capacity change.")
            revision_id = "source_context_" + uuid.uuid4().hex
            value = {"schema_version": SOURCE_SCHEMA, "revision_id": revision_id, "scope": self.scope,
                "principal_id": self.scope["account_id"], "input": {**data, "sources": sources},
                "parent_sha256": digest_json(parent) if parent else None, "source_status": "supplied_unverified"}
            cx.execute("INSERT INTO v3_director_contexts VALUES (?,?,?,?,?,?,?)", (revision_id, data["request_id"],
                digest_json(data), data["parent_revision_id"], canonical(value), digest_json(value), self._now()))
            return {**value, "replayed": False}

    def context(self, revision_id):
        with self._tx() as cx:
            return self._context(cx, revision_id)

    def _job(self, cx, job_id):
        if not isinstance(job_id, str) or not _JOB.fullmatch(job_id):
            raise JournalError(404, "DIRECTOR_JOB_UNAVAILABLE", "The director request is unavailable in this workspace.")
        row = cx.execute("SELECT * FROM v3_director_jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise JournalError(404, "DIRECTOR_JOB_UNAVAILABLE", "The director request is unavailable in this workspace.")
        value = _document(row)
        try:
            context = self._context(cx, row["context_id"])
            if (set(value) != {"schema_version", "job_id", "scope", "principal_id", "input", "context_sha256", "pins"}
                    or value["schema_version"] != SCHEMA or value["job_id"] != job_id or value["scope"] != self.scope
                    or value["principal_id"] != self.scope["account_id"] or value["input"]["request_id"] != row["request_id"]
                    or digest_json(value["input"]) != row["request_digest"] or value["input"]["source_context_revision_id"] != row["context_id"]
                    or value["context_sha256"] != digest_json(context) or value["input"]["mode"] != "offline_import"):
                _hold()
            return value, context
        except (ValueError, TypeError, KeyError, RecursionError):
            _hold()

    def create_job(self, data):
        _fields(data, {"request_id", "mode", "brief", "source_context_revision_id", "responses"}, {"quote_ceiling_cents"})
        _request(data["request_id"])
        data = _bounded_input({**data, "quote_ceiling_cents": data.get("quote_ceiling_cents")})
        if data["mode"] != "offline_import":
            raise JournalError(409, "DIRECTOR_LIVE_DISABLED", "This journal accepts explicit offline imported responses only; model transport and purchases are not enabled.")
        if type(data["brief"]) is not dict or "sources" in data["brief"]:
            raise JournalError(400, "DIRECTOR_BRIEF", "Supply the brief separately from its saved source-context revision.")
        responses = data["responses"]
        if (type(responses) is not list or not 1 <= len(responses) <= 3
                or any(type(raw) is not str or not 0 < len(raw.encode("utf-8")) <= director.MAX_RESPONSE_BYTES for raw in responses)):
            raise JournalError(400, "DIRECTOR_RESPONSES", "Supply one to three bounded response texts, in their intended correction order. They remain unverified imports.")
        ceiling = data["quote_ceiling_cents"]
        if ceiling is not None and (type(ceiling) is not int or not 1 <= ceiling <= 1000000):
            raise JournalError(400, "DIRECTOR_QUOTE_CONSTRAINT", "Use a bounded positive quote constraint in cents or null. It is not spending authority.")
        pins = _pins()
        with self._tx(True) as cx:
            previous = cx.execute("SELECT * FROM v3_director_jobs WHERE request_id=?", (data["request_id"],)).fetchone()
            if previous:
                if previous["request_digest"] != digest_json(data):
                    raise JournalError(409, "DIRECTOR_REPLAY_CONFLICT", "This director request identifier belongs to different input.")
                job, _ = self._job(cx, previous["id"])
                return {"job_id": job["job_id"], "replayed": True}
            context = self._context(cx, data["source_context_revision_id"])
            if cx.execute("SELECT count(*) FROM v3_director_jobs").fetchone()[0] >= MAX_JOBS:
                raise JournalError(429, "DIRECTOR_JOB_LIMIT", "The retained director request limit was reached. Preserve history before a reviewed capacity change.")
            job_id = "director_job_" + uuid.uuid4().hex
            job = {"schema_version": SCHEMA, "job_id": job_id, "scope": self.scope,
                "principal_id": self.scope["account_id"], "input": data, "context_sha256": digest_json(context), "pins": pins}
            cx.execute("INSERT INTO v3_director_jobs VALUES (?,?,?,?,?,?,?)", (job_id, data["request_id"],
                digest_json(data), data["source_context_revision_id"], canonical(job), digest_json(job), self._now()))
            return {"job_id": job_id, "replayed": False}

    @staticmethod
    def _intent_document(job, request):
        return {"schema_version": SCHEMA, "job_id": job["job_id"], "scope": job["scope"],
            "job_sha256": digest_json(job), "source_context_sha256": job["context_sha256"],
            "source_response_sha256": hashlib.sha256(job["input"]["responses"][request.attempt-1].encode()).hexdigest(),
            "request": asdict(request)}

    def _intent(self, cx, job, request):
        row = cx.execute("SELECT * FROM v3_director_intents WHERE job_id=? AND ordinal=?", (job["job_id"], request.attempt)).fetchone()
        if row is not None and not _same(_document(row), self._intent_document(job, request)):
            _hold()
        return row

    def _response(self, cx, job, request, intent):
        row = cx.execute("SELECT * FROM v3_director_responses WHERE attempt_id=?", (intent["id"],)).fetchone()
        if row is None:
            raise JournalError(409, "DIRECTOR_ATTEMPT_UNCERTAIN", "An attempt intent has no recorded response. Inspect its original evidence; automatic repetition is prohibited.")
        value = _document(row)
        expected = {"schema_version": SCHEMA, "attempt_id": intent["id"], "intent_sha256": intent["document_sha256"], "kind": value.get("kind")}
        if value.get("kind") == "received":
            raw = job["input"]["responses"][request.attempt - 1]
            expected.update(text=raw, sha256=hashlib.sha256(raw.encode()).hexdigest(), size_bytes=len(raw.encode()))
        elif value.get("kind") != "unknown":
            _hold()
        if not _same(value, expected):
            _hold()
        return value

    @staticmethod
    def _result(job, result, scope):
        value = {"schema_version": SCHEMA, "job_id": job["job_id"], "scope": job["scope"],
            "job_sha256": digest_json(job), "source_context_revision_id": job["input"]["source_context_revision_id"],
            "source_context_sha256": job["context_sha256"], "factual_intent": job["input"]["brief"].get("factual_mode"),
            "source_support": "unverified", "director_result": result.to_dict(include_content=True),
            "execution_binding": None, "provider_requests": 0, "newly_model_generated": False,
            "provider_dispatch_authorized": False, "production_qualified": False,
            "holds": ["OFFLINE_IMPORTED_RESPONSE", "SOURCE_REVIEW_REQUIRED", "COMPLETE_PAID_QUOTE_UNAVAILABLE", "ACTUAL_MEDIA_REVIEW_REQUIRED"]}
        if result.manifest is not None:
            compiled = compile_execution(canonical(result.manifest), capabilities=offline_profiles(), scope=scope)
            value["execution_binding"] = {"valid_offline_structure": compiled.valid,
                "issues": [issue.to_dict() for issue in compiled.issues],
                "revision": compiled.revision.to_dict() if compiled.valid else None,
                "source_context_sha256": job["context_sha256"], "claims_sha256": digest_json([claim.to_dict(include_content=True) for claim in result.claims]),
                "timing": "measured_media_resolution_required", "admitted": False,
                "complete_paid_feasibility": False, "source_reviewed": False}
        return value

    def _evaluate(self, job, context, *, write, partial=False):
        imported = OfflineImportedResponses(job["input"]["responses"])
        deferred = []

        def callback(request):
            created = False
            with self._tx(write) as cx:
                intent = self._intent(cx, job, request)
                if intent is None:
                    if not write:
                        if partial:
                            deferred.append(_IncompleteHistory())
                            raise deferred[-1]
                        _hold()
                    document = self._intent_document(job, request)
                    attempt_id = "director_attempt_" + uuid.uuid4().hex
                    cx.execute("INSERT INTO v3_director_intents VALUES (?,?,?,?,?,?)", (attempt_id, job["job_id"], request.attempt,
                        canonical(document), digest_json(document), self._now()))
                    intent = self._intent(cx, job, request)
                    created = True
                else:
                    try:
                        response = self._response(cx, job, request, intent)
                    except JournalError as error:
                        deferred.append(_IncompleteHistory() if partial and error.code == "DIRECTOR_ATTEMPT_UNCERTAIN" else error)
                        raise
            if not created:
                if response["kind"] == "unknown":
                    raise RuntimeError("Original local callback outcome unknown")
                return response["text"]
            # The immutable intent transaction commits before the local callback.
            try:
                raw = imported(request)
                if type(raw) is not str or raw != job["input"]["responses"][request.attempt-1]:
                    raise ValueError()
                response = {"schema_version": SCHEMA, "attempt_id": intent["id"], "intent_sha256": intent["document_sha256"],
                    "kind": "received", "text": raw, "sha256": hashlib.sha256(raw.encode()).hexdigest(), "size_bytes": len(raw.encode())}
            except Exception:
                response = {"schema_version": SCHEMA, "attempt_id": intent["id"], "intent_sha256": intent["document_sha256"], "kind": "unknown"}
            with self._tx(True) as cx:
                self._intent(cx, job, request)
                cx.execute("INSERT INTO v3_director_responses VALUES (?,?,?,?)", (intent["id"], canonical(response), digest_json(response), self._now()))
            if response["kind"] == "unknown":
                raise RuntimeError("Original local callback outcome unknown")
            return response["text"]

        def observe(request, attempt):
            if deferred:
                raise deferred[0]
            with self._tx(write) as cx:
                intent = self._intent(cx, job, request)
                if intent is None:
                    _hold()
                response = self._response(cx, job, request, intent)
                value = {"schema_version": SCHEMA, "attempt_id": intent["id"], "intent_sha256": intent["document_sha256"],
                    "response_sha256": digest_json(response), "assessment": attempt.to_dict()}
                row = cx.execute("SELECT * FROM v3_director_assessments WHERE attempt_id=?", (intent["id"],)).fetchone()
                if row:
                    if not _same(_document(row), value):
                        _hold()
                elif write:
                    cx.execute("INSERT INTO v3_director_assessments VALUES (?,?,?,?)", (intent["id"], canonical(value), digest_json(value), self._now()))
                else:
                    if partial:
                        raise _IncompleteHistory()
                    _hold()

        ceiling = job["input"]["quote_ceiling_cents"]
        result = director.plan_draft({**job["input"]["brief"], "sources": context["input"]["sources"]},
            model=callback, capabilities=offline_profiles(), limits=Limits(),
            authorized_budget_usd=Decimal(f"{ceiling // 100}.{ceiling % 100:02d}") if ceiling is not None else None,
            max_model_calls=len(job["input"]["responses"]), correction_limit=len(job["input"]["responses"])-1,
            provenance="caller_supplied", attempt_observer=observe,
            candidate_findings=_repairable_candidate_findings)
        return self._result(job, result, self.store.scope)

    def execute(self, job_id):
        with self._tx() as cx:
            job, context = self._job(cx, job_id)
            terminal = cx.execute("SELECT * FROM v3_director_results WHERE job_id=?", (job_id,)).fetchone()
        if terminal is not None or not _same(job["pins"], _pins()):
            return self.view(job_id)
        try:
            result = self._evaluate(job, context, write=True)
        except JournalError as error:
            if error.code == "DIRECTOR_ATTEMPT_UNCERTAIN":
                return self.view(job_id)
            raise
        # Re-derive exclusively from durable inputs/receipts before publishing.
        if not _same(result, self._evaluate(job, context, write=False)):
            _hold()
        with self._tx(True) as cx:
            existing = cx.execute("SELECT * FROM v3_director_results WHERE job_id=?", (job_id,)).fetchone()
            if existing:
                if not _same(_document(existing), result):
                    _hold()
            else:
                encoded = canonical(result)
                if len(encoded.encode()) > MAX_DOCUMENT_BYTES:
                    raise JournalError(409, "DIRECTOR_RESULT_LIMIT", "The retained director result exceeds the bounded evidence envelope.")
                cx.execute("INSERT INTO v3_director_results VALUES (?,?,?,?)", (job_id, encoded, digest_json(result), self._now()))
        return self.view(job_id)

    def view(self, job_id, *, include_evidence=False):
        with self._tx() as cx:
            job, context = self._job(cx, job_id)
            intents = cx.execute("SELECT * FROM v3_director_intents WHERE job_id=? ORDER BY ordinal", (job_id,)).fetchall()
            if len(intents) > len(job["input"]["responses"]) or [r["ordinal"] for r in intents] != list(range(1, len(intents)+1)):
                _hold()
            entries, pending = [], False
            for intent in intents:
                request = _document(intent)
                try:
                    model_request = director.ModelRequest(**request["request"])
                    if (type(model_request.attempt) is not int or model_request.attempt != intent["ordinal"]
                            or model_request.max_output_bytes != director.MAX_RESPONSE_BYTES
                            or not _same(request, self._intent_document(job, model_request))
                            or model_request.brief_digest != digest_json({**job["input"]["brief"], "sources": context["input"]["sources"]})
                            or model_request.prompt_digest != digest_json({"system": model_request.system_message,
                                "user": model_request.user_message, "response_schema": model_request.response_schema_json})):
                        _hold()
                except (KeyError, TypeError, ValueError, RecursionError):
                    _hold()
                response = cx.execute("SELECT * FROM v3_director_responses WHERE attempt_id=?", (intent["id"],)).fetchone()
                assessment = cx.execute("SELECT * FROM v3_director_assessments WHERE attempt_id=?", (intent["id"],)).fetchone()
                response_value = self._response(cx, job, model_request, intent) if response else None
                pending |= response is None or response_value["kind"] == "unknown"
                assessment_value = _document(assessment) if assessment else None
                if assessment_value is not None:
                    expected_assessment = {"schema_version": SCHEMA, "attempt_id": intent["id"],
                        "intent_sha256": intent["document_sha256"], "response_sha256": digest_json(response_value),
                        "assessment": assessment_value.get("assessment")}
                    if (not _same(assessment_value, expected_assessment) or type(assessment_value.get("assessment")) is not dict):
                        _hold()
                if (assessment is not None and response is None
                        or (intent["ordinal"] != len(intents) and (response is None or assessment is None
                            or response_value.get("kind") == "unknown"))):
                    _hold()
                entry = {"attempt_id": intent["id"], "number": intent["ordinal"], "intent_sha256": intent["document_sha256"],
                    "response_recorded": response is not None, "assessment": assessment_value["assessment"] if assessment_value else None}
                if include_evidence:
                    entry.update(intent=request, response=response_value)
                entries.append(entry)
            row = cx.execute("SELECT * FROM v3_director_results WHERE job_id=?", (job_id,)).fetchone()
            recorded = _document(row) if row else None
            if recorded is not None and (recorded.get("schema_version") != SCHEMA
                    or recorded.get("job_id") != job_id or recorded.get("scope") != self.scope
                    or recorded.get("job_sha256") != digest_json(job) or recorded.get("source_support") != "unverified"
                    or recorded.get("provider_requests") != 0 or recorded.get("newly_model_generated") is not False
                    or recorded.get("provider_dispatch_authorized") is not False or recorded.get("production_qualified") is not False
                    or type(recorded.get("director_result")) is not dict
                    or recorded["director_result"].get("outcome") not in ("valid_draft", "rejected", "invalid_request", "model_error")
                    or type(recorded["director_result"].get("attempts")) is not list
                    or len(recorded["director_result"]["attempts"]) != len(intents)):
                _hold()
        policy_current = _same(job["pins"], _pins())
        result = None
        if recorded is not None and policy_current:
            result = self._evaluate(job, context, write=False)
            if not _same(recorded, result):
                _hold()
        elif policy_current:
            try:
                prefix = self._evaluate(job, context, write=False, partial=True)
                if len(prefix["director_result"]["attempts"]) != len(intents):
                    _hold()
            except _IncompleteHistory:
                pass
        state = ("policy_hold" if not policy_current else "uncertain" if pending else
                 result["director_result"]["outcome"] if result is not None else "ready_to_resume" if intents else "queued")
        if state == "model_error":
            state = "uncertain"
        value = {"schema_version": SCHEMA, "job_id": job_id, "scope": self.scope, "state": state,
            "source_context_revision_id": job["input"]["source_context_revision_id"], "source_context_sha256": job["context_sha256"],
            "request_digest": digest_json(job["input"]), "pins": job["pins"], "attempts": entries, "result": result,
            "recorded_outcome": recorded["director_result"]["outcome"] if recorded else None,
            "response_source": "offline_import", "response_provenance": "caller_supplied", "provider_requests": 0,
            "newly_model_generated": False, "provider_dispatch_authorized": False, "production_qualified": False}
        if include_evidence:
            value.update(request=job, source_context=context, recorded_result=recorded)
        return value

    def history(self):
        with self._tx() as cx:
            rows = cx.execute("SELECT id,request_id,created FROM v3_director_jobs ORDER BY created,id LIMIT ?", (MAX_JOBS,)).fetchall()
        return {"schema_version": SCHEMA, "scope": self.scope, "jobs": [dict(row) for row in rows],
                "provider_requests": 0, "provider_dispatch_authorized": False, "production_qualified": False}
