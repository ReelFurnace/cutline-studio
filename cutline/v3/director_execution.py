"""Explicit local execution of one server-resolved durable director result.

Imported responses are unverified caller evidence. This bridge adds no model,
credential, factual approval, price, or paid-dispatch authority.
"""
from contextlib import closing, contextmanager
from functools import lru_cache
import json
import re
import sqlite3
import time
import uuid

from .director_journal import DirectorJournal, JournalError
from .execution import ExecutionRevision, canonical, digest_json
from .plan_assessment import ENVELOPE, assess_offline_revision, policy_pin
from .registry import REGISTRY_VERSION
from .store import V3Store
from .timing_revisions import TimingService


SCHEMA = "cutline.director-execution.v1"
POLICY = "source-bound-local-preview-1"
MAX_PLANS, MAX_PLANS_PER_JOB, MAX_DOCUMENT_BYTES = 128, 8, 2 * 1024 * 1024
PLAN_SECONDS = 900
MAX_EDIT_DEPTH = 8
_REQUEST = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_PLAN = re.compile(r"director_plan_[a-f0-9]{32}\Z")
_RUN = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")


class LineageError(Exception):
    def __init__(self, status, code, message, *, details=None):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


_TABLES = {
    "v3_plan_lineage_schema": """CREATE TABLE v3_plan_lineage_schema (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL CHECK(version=1),
        contract TEXT NOT NULL, scope TEXT NOT NULL)""",
    "v3_plan_lineage_plans": """CREATE TABLE v3_plan_lineage_plans (
        id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, request_digest TEXT NOT NULL,
        job_id TEXT NOT NULL REFERENCES v3_director_jobs(id),
        document_json TEXT NOT NULL, document_sha256 TEXT NOT NULL,
        created INTEGER NOT NULL, expires INTEGER NOT NULL)""",
    "v3_plan_lineage_admissions": """CREATE TABLE v3_plan_lineage_admissions (
        request_id TEXT PRIMARY KEY REFERENCES v3_runs(request_id) DEFERRABLE INITIALLY DEFERRED,
        plan_id TEXT NOT NULL UNIQUE REFERENCES v3_plan_lineage_plans(id),
        document_json TEXT NOT NULL, document_sha256 TEXT NOT NULL, created INTEGER NOT NULL)""",
    "v3_plan_lineage_edits": """CREATE TABLE v3_plan_lineage_edits (
        request_id TEXT PRIMARY KEY REFERENCES v3_runs(request_id) DEFERRABLE INITIALLY DEFERRED,
        timing_plan_id TEXT NOT NULL UNIQUE REFERENCES v3_timing_plans(id),
        parent_run_id TEXT NOT NULL REFERENCES v3_runs(id),
        root_plan_id TEXT NOT NULL REFERENCES v3_plan_lineage_plans(id),
        document_json TEXT NOT NULL, document_sha256 TEXT NOT NULL, created INTEGER NOT NULL)""",
}
_COLLISIONS = {
    "v3_plan_lineage_schema": "singleton=NEW.singleton",
    "v3_plan_lineage_plans": "id=NEW.id OR request_id=NEW.request_id",
    "v3_plan_lineage_admissions": "request_id=NEW.request_id OR plan_id=NEW.plan_id",
    "v3_plan_lineage_edits": "request_id=NEW.request_id OR timing_plan_id=NEW.timing_plan_id",
}
_OBJECTS = {name: ("table", sql) for name, sql in _TABLES.items()}
for _table in _TABLES:
    for _action in ("UPDATE", "DELETE"):
        _name = _table + "_no_" + _action.lower()
        _OBJECTS[_name] = ("trigger", f"CREATE TRIGGER {_name} BEFORE {_action} ON {_table} "
                           "BEGIN SELECT RAISE(ABORT,'Director execution history is immutable'); END")
    _name = _table + "_no_replace"
    _OBJECTS[_name] = ("trigger", f"CREATE TRIGGER {_name} BEFORE INSERT ON {_table} "
        f"WHEN EXISTS (SELECT 1 FROM {_table} WHERE rowid=NEW.rowid OR {_COLLISIONS[_table]}) "
        "BEGIN SELECT RAISE(ABORT,'Director execution history cannot be replaced'); END")


def _schema_objects(cx):
    return {name: (kind, table, " ".join(sql.strip().rstrip(";").split()) if sql else None)
            for name, kind, table, sql in cx.execute(
                "SELECT name,type,tbl_name,sql FROM sqlite_master "
                "WHERE lower(name) GLOB 'v3_plan_lineage_*' OR lower(tbl_name) GLOB 'v3_plan_lineage_*'")}


@lru_cache(maxsize=1)
def _expected_schema():
    with closing(sqlite3.connect(":memory:")) as cx:
        for _, sql in _OBJECTS.values():
            cx.execute(sql)
        return _schema_objects(cx)


def _fail(code="LINEAGE_HISTORY_HOLD", message="The saved director execution history is inconsistent. Restore its original evidence."):
    raise LineageError(409, code, message)


def _load(raw):
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError()
            value[key] = item
        return value
    if not isinstance(raw, str) or not 0 < len(raw) <= MAX_DOCUMENT_BYTES:
        raise ValueError()
    value = json.loads(raw, object_pairs_hook=pairs,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    if len(canonical(value).encode()) > MAX_DOCUMENT_BYTES:
        raise ValueError()
    return value


def _document(row):
    try:
        value = _load(row["document_json"])
        if digest_json(value) != row["document_sha256"]:
            raise ValueError()
        return value
    except (ValueError, TypeError, KeyError, IndexError, RecursionError):
        _fail()


def _request(data):
    if type(data) is not dict or set(data) != {"request_id", "confirmed_offline"}:
        raise LineageError(400, "LINEAGE_FIELDS", "Supply only a request identifier and explicit local-preview confirmation. The saved director result selects the plan.")
    if not isinstance(data["request_id"], str) or not _REQUEST.fullmatch(data["request_id"]):
        raise LineageError(400, "LINEAGE_REQUEST_ID", "Use a bounded request identifier.")
    if data["confirmed_offline"] is not True:
        _fail("LINEAGE_OFFLINE_CONFIRMATION", "Confirm the local calibration preview; it is not AI-generated scene footage or factual approval.")
    return dict(data)


class DirectorExecution:
    def __init__(self, store: V3Store, *, admission=None, clock=time.time, initialize=True):
        if type(store) is not V3Store:
            raise TypeError("A trusted authenticated V3Store is required.")
        self.store, self.scope, self.admission, self.clock = store, store.scope.to_dict(), admission, clock
        self._existing_direct_only = initialize is False
        self.journal = DirectorJournal(store, initialize=initialize)
        # Existing direct Review lineage never reads a measured-edit plan.
        # Do not construct the timing service (it can create asset directories).
        self.timing = None if self._existing_direct_only else TimingService(
            store, admission=self._admission if admission else None)
        with store.tx(initialize) as cx:
            self._schema(cx, initialize=initialize)

    def _schema(self, cx, *, initialize=False):
        found = _schema_objects(cx)
        if not found and initialize:
            for _, sql in _OBJECTS.values():
                cx.execute(sql)
            cx.execute("INSERT INTO v3_plan_lineage_schema VALUES (1,1,?,?)", (SCHEMA, canonical(self.scope)))
        elif found != _expected_schema():
            _fail("LINEAGE_SCHEMA_HOLD", "Saved director execution history is incomplete or unsupported. No automatic schema repair is allowed.")
        rows = cx.execute("SELECT singleton,version,contract,scope FROM v3_plan_lineage_schema").fetchall()
        if len(rows) != 1 or tuple(rows[0]) != (1, 1, SCHEMA, canonical(self.scope)):
            _fail("LINEAGE_SCHEMA_HOLD", "Saved director execution history has a different scope or version.")

    @contextmanager
    def _tx(self, write=False):
        if write and self._existing_direct_only:
            raise LineageError(409, "LINEAGE_READ_ONLY", "Only an existing direct lineage can be read here.")
        with self.store.tx(write) as cx:
            self._schema(cx)
            yield cx

    def _now(self):
        value = self.clock()
        if type(value) not in (int, float) or not 0 < value < 10**12:
            raise LineageError(503, "LINEAGE_CLOCK", "The local preview clock is unavailable.")
        return int(value)

    @contextmanager
    def _admission(self, request_id, digest, **kwargs):
        def rejection_check(cx):
            self._schema(cx)
            self.journal._schema(cx)
            self.timing._schema(cx)
            if (cx.execute("SELECT 1 FROM v3_plan_lineage_admissions WHERE request_id=?", (request_id,)).fetchone()
                    or cx.execute("SELECT 1 FROM v3_plan_lineage_edits WHERE request_id=?", (request_id,)).fetchone()):
                _fail()
        with self.admission(request_id, digest, rejection_check=rejection_check, **kwargs) as ticket:
            yield ticket

    @staticmethod
    def _projection(view):
        result = view.get("result")
        director = result["director_result"] if result else None
        return {"brief": view["request"]["input"]["brief"],
                "sources": view["source_context"]["input"]["sources"],
                "claims": director["claims"] if director else [],
                "manifest": director.get("manifest") if director else None,
                "issues": director["issues"] if director else [],
                "attempts": [{"number": a["number"], "response_recorded": a["response_recorded"],
                              "issues": a["assessment"]["issues"] if a["assessment"] else []} for a in view["attempts"]],
                "source_support": "unverified", "response_source": "offline_import",
                "response_provenance": "caller_supplied", "newly_model_generated": False}

    def _snapshot(self, cx, job_id):
        """Database-only identity snapshot for the final admission transaction."""
        self.journal._schema(cx)
        job, context = self.journal._job(cx, job_id)
        rows = {}
        for table, query in (
            ("job", "SELECT * FROM v3_director_jobs WHERE id=?"),
            ("result", "SELECT * FROM v3_director_results WHERE job_id=?"),
            ("intents", "SELECT * FROM v3_director_intents WHERE job_id=? ORDER BY ordinal"),
            ("responses", "SELECT r.* FROM v3_director_responses r JOIN v3_director_intents i ON i.id=r.attempt_id WHERE i.job_id=? ORDER BY i.ordinal"),
            ("assessments", "SELECT r.* FROM v3_director_assessments r JOIN v3_director_intents i ON i.id=r.attempt_id WHERE i.job_id=? ORDER BY i.ordinal"),
        ):
            found = cx.execute(query, (job_id,)).fetchall()
            if len(found) > 3 or (table in ("job", "result") and len(found) != 1):
                _fail()
            rows[table] = []
            for row in found:
                _document(row)
                rows[table].append(digest_json(dict(row)))
        return digest_json({"records": rows, "job": job, "source_context": context})

    def _current(self, job_id):
        view = self.journal.view(job_id, include_evidence=True)
        if view["state"] != "valid_draft":
            _fail("LINEAGE_RESULT_NOT_READY", "This imported plan is rejected, uncertain, incomplete or held by its policy. Resolve the saved director findings before a local preview.")
        result = view["result"]
        binding = result.get("execution_binding")
        if not binding or binding.get("valid_offline_structure") is not True:
            _fail("LINEAGE_EXECUTION_HOLD", "The saved plan has no feasible current offline execution. Review the original constraint findings.")
        try:
            revision = ExecutionRevision.from_dict(binding["revision"])
            claims = result["director_result"]["claims"]
            if (revision.scope != self.store.scope or binding["admitted"] is not False
                    or binding["source_reviewed"] is not False or binding["complete_paid_feasibility"] is not False
                    or binding["source_context_sha256"] != view["source_context_sha256"]
                    or binding["claims_sha256"] != digest_json(claims)
                    or result["factual_intent"] not in ("fiction", "nonfiction")
                    or result["source_support"] != "unverified"):
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            _fail()
        with self._tx() as cx:
            snapshot = self._snapshot(cx, job_id)
            saved = cx.execute("SELECT document_sha256 FROM v3_director_results WHERE job_id=?", (job_id,)).fetchone()
            if saved[0] != digest_json(result):
                _fail()
        return {"schema_version": SCHEMA, "policy": POLICY, "scope": self.scope,
                "job_id": job_id, "job_request_digest": view["request_digest"],
                "journal_snapshot_sha256": snapshot, "result_sha256": digest_json(result),
                "source_context_revision_id": view["source_context_revision_id"],
                "source_context_sha256": view["source_context_sha256"],
                "claims_sha256": binding["claims_sha256"], "director_policy": view["pins"],
                "factual_intent": result["factual_intent"], "review": self._projection(view),
                "execution": revision.to_dict(), "source_reviewed": False,
                "provider_requests": 0, "provider_dispatch_authorized": False, "production_qualified": False}

    def _assessed(self, binding):
        revision = ExecutionRevision.from_dict(binding["execution"])
        decision = assess_offline_revision(revision, ENVELOPE)
        if decision is None:
            raise LineageError(409, "LINEAGE_POLICY_CHANGED", "Prepare a decision from a draft under the current offline policy.")
        if decision["issues"]:
            raise LineageError(422, "INVALID_PLAN", "The draft exceeds the local execution envelope.",
                               details=decision["issues"])
        return policy_pin(REGISTRY_VERSION, ENVELOPE)

    def _matches_current(self, job_id, saved, *, check_envelope=False):
        current = self._current(job_id)
        if check_envelope:
            current_pin = self._assessed(current)
            if "assessment_pin" in saved and saved["assessment_pin"] != current_pin:
                raise LineageError(409, "LINEAGE_POLICY_CHANGED", "Prepare another preview under the current offline policy.")
        if "assessment_pin" in saved:
            current["assessment_pin"] = saved["assessment_pin"]
        return canonical(current) == canonical(saved)

    def _plan(self, cx, plan_id):
        if not isinstance(plan_id, str) or not _PLAN.fullmatch(plan_id):
            raise LineageError(404, "LINEAGE_PLAN_UNAVAILABLE", "This local-preview decision is unavailable in the workspace.")
        row = cx.execute("SELECT * FROM v3_plan_lineage_plans WHERE id=?", (plan_id,)).fetchone()
        if row is None:
            raise LineageError(404, "LINEAGE_PLAN_UNAVAILABLE", "This local-preview decision is unavailable in the workspace.")
        document = _document(row)
        try:
            if (set(document) != {"binding", "request"} or document["binding"]["schema_version"] != SCHEMA
                    or document["binding"]["policy"] != POLICY or document["binding"]["scope"] != self.scope
                    or document["binding"]["job_id"] != row["job_id"]
                    or document["request"]["job_id"] != row["job_id"]
                    or document["request"]["request_id"] != row["request_id"]
                    or document["request"]["confirmed_offline"] is not True
                    or set(document["request"]) != {"job_id", "request_id", "confirmed_offline"}
                    or digest_json(document["request"]) != row["request_digest"]
                    or document["binding"]["source_reviewed"] is not False
                    or document["binding"]["provider_requests"] != 0
                    or document["binding"]["provider_dispatch_authorized"] is not False
                    or document["binding"]["production_qualified"] is not False
                    or row["expires"] != row["created"] + PLAN_SECONDS):
                raise ValueError()
            revision = ExecutionRevision.from_dict(document["binding"]["execution"])
            if revision.scope != self.store.scope:
                raise ValueError()
        except (ValueError, TypeError, KeyError, RecursionError):
            _fail()
        return row, document, revision

    def _admitted(self, cx, plan_id, *, expected_request=None):
        row = cx.execute("SELECT * FROM v3_plan_lineage_admissions WHERE plan_id=?", (plan_id,)).fetchone()
        if row is None:
            return None
        plan, document, revision = self._plan(cx, plan_id)
        value = _document(row)
        expected = {"schema_version": SCHEMA, "scope": self.scope, "request_id": row["request_id"],
                    "plan_id": plan_id, "plan_sha256": plan["document_sha256"], "execution_digest": revision.digest,
                    "job_id": plan["job_id"], "source_context_sha256": document["binding"]["source_context_sha256"],
                    "confirmed_offline": True, "source_reviewed": False, "provider_dispatch_authorized": False}
        if canonical(value) != canonical(expected):
            _fail()
        run = cx.execute("SELECT id,request_id,request_digest,revision_id,state FROM v3_runs WHERE request_id=?", (row["request_id"],)).fetchone()
        if run is None or run["request_digest"] != revision.digest or run["revision_id"] != revision.revision_id:
            _fail()
        saved = cx.execute("SELECT document,digest FROM v3_execution_revisions WHERE id=?", (revision.revision_id,)).fetchone()
        if saved is None or saved["digest"] != revision.digest or saved["document"] != canonical(revision.to_dict()):
            _fail()
        if expected_request is not None and row["request_id"] != expected_request:
            _fail("LINEAGE_ALREADY_ADMITTED", "This reviewed plan already has a local preview. Open its saved run instead of creating another.")
        return {"run_id": run["id"], "request_id": row["request_id"], "state": run["state"],
                "admission_sha256": row["document_sha256"]}

    def review(self, job_id):
        view = self.journal.view(job_id, include_evidence=True)
        with self._tx() as cx:
            plans = []
            for row in cx.execute("SELECT id FROM v3_plan_lineage_plans WHERE job_id=? ORDER BY created,id", (job_id,)):
                saved, document, revision = self._plan(cx, row["id"])
                plans.append({"plan_id": saved["id"], "created_at": saved["created"], "expires_at": saved["expires"],
                              "execution_digest": revision.digest, "current_binding": "not_checked",
                              "admission": self._admitted(cx, saved["id"])})
        binding = view["result"].get("execution_binding") if view["result"] else None
        # Only project known compiler findings from this scoped, verified result.
        # The shared _projection is part of saved admission identity: do not change it.
        findings = []
        if view["state"] == "valid_draft" and binding and not binding["valid_offline_structure"]:
            known = {"VIDEO_PLACEMENT_ORDER", "AUDIO_PLACEMENT_ORDER", "SPEECH_TRIM_UNVERIFIED",
                     "OFFLINE_CONDITIONING_UNSUPPORTED"}
            for issue in binding["issues"]:
                if issue["code"] in known:
                    findings.append({key: issue[key] for key in ("code", "path", "message", "action")})
            if not findings:
                findings.append({"code": "OFFLINE_PREVIEW_UNAVAILABLE", "path": "", "message":
                    "This draft cannot be prepared by the offline renderer.", "action": "Keep the original draft for review."})
        if view["state"] == "valid_draft" and binding and binding["valid_offline_structure"]:
            try:
                self._assessed({"execution": binding["revision"]})
            except LineageError as error:
                findings = error.details or [{"code": error.code, "path": "$", "message": error.message,
                                             "action": "Prepare a new draft using the current offline policy."}]
        return {"job_id": job_id, "scope": self.scope, "state": view["state"], "preview_findings": findings,
                "source_context_revision_id": view["source_context_revision_id"],
                "source_context_sha256": view["source_context_sha256"], "review": self._projection(view),
                "can_prepare": view["state"] == "valid_draft" and not findings and bool(binding and binding["valid_offline_structure"]),
                "plans": plans, "source_reviewed": False, "provider_dispatch_authorized": False,
                "production_qualified": False}

    def prepare(self, job_id, data):
        request = {"job_id": job_id, **_request(data)}
        with self._tx() as cx:
            prior = cx.execute("SELECT id,request_digest FROM v3_plan_lineage_plans WHERE request_id=?", (request["request_id"],)).fetchone()
        if prior:
            if prior["request_digest"] != digest_json(request):
                _fail("LINEAGE_REQUEST_CONFLICT", "That request identifier already belongs to another reviewed plan.")
            return self.plan(prior["id"], replayed=True)
        binding = self._current(job_id)
        binding["assessment_pin"] = self._assessed(binding)
        document = {"binding": binding, "request": request}
        encoded = canonical(document)
        if len(encoded.encode()) > MAX_DOCUMENT_BYTES:
            raise LineageError(422, "LINEAGE_DOCUMENT_LIMIT", "This plan exceeds the supported retained evidence size.")
        plan_id, created = "director_plan_" + uuid.uuid4().hex, self._now()
        with self._tx(True) as cx:
            if self._snapshot(cx, job_id) != binding["journal_snapshot_sha256"]:
                _fail("LINEAGE_SOURCE_CHANGED", "Original director evidence changed while the plan was prepared.")
            prior = cx.execute("SELECT id,request_digest FROM v3_plan_lineage_plans WHERE request_id=?", (request["request_id"],)).fetchone()
            if prior:
                if prior["request_digest"] != digest_json(request):
                    _fail("LINEAGE_REQUEST_CONFLICT", "That request identifier already belongs to another reviewed plan.")
                plan_id = prior["id"]
            else:
                if (cx.execute("SELECT count(*) FROM v3_plan_lineage_plans").fetchone()[0] >= MAX_PLANS
                        or cx.execute("SELECT count(*) FROM v3_plan_lineage_plans WHERE job_id=?", (job_id,)).fetchone()[0] >= MAX_PLANS_PER_JOB):
                    raise LineageError(429, "LINEAGE_PLAN_LIMIT", "The retained local-preview decision limit was reached. Preserve existing history.")
                cx.execute("INSERT INTO v3_plan_lineage_plans VALUES (?,?,?,?,?,?,?,?)",
                           (plan_id, request["request_id"], digest_json(request), job_id, encoded,
                            digest_json(document), created, created + PLAN_SECONDS))
        return self.plan(plan_id, replayed=prior is not None)

    def plan(self, plan_id, *, replayed=False):
        with self._tx() as cx:
            row, document, revision = self._plan(cx, plan_id)
            admitted = self._admitted(cx, plan_id)
        hold = None
        try:
            if not self._matches_current(row["job_id"], document["binding"], check_envelope=True):
                _fail("LINEAGE_SOURCE_CHANGED", "The saved decision no longer matches its original director evidence.")
            if self._now() >= row["expires"] and admitted is None:
                _fail("LINEAGE_PLAN_EXPIRED", "Review the current plan and prepare another explicit local-preview decision.")
        except (LineageError, JournalError) as error:
            hold = error.code
        return {"schema_version": SCHEMA, "scope": self.scope, "plan_id": plan_id, "job_id": row["job_id"],
                "plan_sha256": row["document_sha256"], "created_at": row["created"], "expires_at": row["expires"],
                "current_binding": hold is None, "hold_reason": hold, "replayed": replayed,
                "binding": document["binding"], "admission": admitted,
                "source_reviewed": False, "provider_dispatch_authorized": False, "production_qualified": False}

    def admit(self, plan_id, data):
        data = _request(data)
        with self._tx() as cx:
            row, document, revision = self._plan(cx, plan_id)
            previous = self._admitted(cx, plan_id, expected_request=data["request_id"])
            other = cx.execute("SELECT plan_id FROM v3_plan_lineage_admissions WHERE request_id=?", (data["request_id"],)).fetchone()
        if other and other[0] != plan_id:
            _fail("LINEAGE_REQUEST_CONFLICT", "This admission identifier belongs to another local-preview decision.")
        if previous:
            return self._admission_result(plan_id, previous, replayed=True)
        if self.store.lookup_request(data["request_id"]):
            _fail("LINEAGE_REQUEST_CONFLICT", "This run identifier was already used outside this plan's admission. It cannot acquire a different source history.")
        if not self._matches_current(row["job_id"], document["binding"], check_envelope=True):
            _fail("LINEAGE_SOURCE_CHANGED", "The saved plan no longer matches its current director evidence.")
        if self._now() >= row["expires"]:
            _fail("LINEAGE_PLAN_EXPIRED", "Review the current plan and prepare another explicit local-preview decision.")
        if self.admission is None:
            raise LineageError(503, "ADMISSION_UNAVAILABLE", "The shared queue authority is unavailable; no local preview was queued.")
        admission = {"schema_version": SCHEMA, "scope": self.scope, "request_id": data["request_id"],
                     "plan_id": plan_id, "plan_sha256": row["document_sha256"], "execution_digest": revision.digest,
                     "job_id": row["job_id"], "source_context_sha256": document["binding"]["source_context_sha256"],
                     "confirmed_offline": True, "source_reviewed": False, "provider_dispatch_authorized": False}
        def precondition(cx):
            self._schema(cx)
            saved, current, _ = self._plan(cx, plan_id)
            if saved["document_sha256"] != row["document_sha256"] or current != document:
                _fail()
            if self._snapshot(cx, row["job_id"]) != document["binding"]["journal_snapshot_sha256"]:
                _fail("LINEAGE_SOURCE_CHANGED", "Original director evidence changed before local admission.")
            if self._now() >= saved["expires"]:
                _fail("LINEAGE_PLAN_EXPIRED", "The decision expired before admission. Prepare another explicit local preview.")
            if cx.execute("SELECT 1 FROM v3_plan_lineage_admissions WHERE request_id=? OR plan_id=?", (data["request_id"], plan_id)).fetchone():
                _fail("LINEAGE_REQUEST_CONFLICT", "This local-preview decision has already been admitted.")
            # The deferred foreign key must resolve to the run inserted by this
            # same V3Store transaction. Rollback removes both; no orphan grant.
            cx.execute("INSERT INTO v3_plan_lineage_admissions VALUES (?,?,?,?,?)",
                       (data["request_id"], plan_id, canonical(admission), digest_json(admission), self._now()))
        with self._admission(data["request_id"], revision.digest, new_run=True) as ticket:
            run_id = self.store.create(revision, request_id=data["request_id"], precondition=precondition)
            with self._tx() as cx:
                saved = self._admitted(cx, plan_id, expected_request=data["request_id"])
                if saved is None or saved["run_id"] != run_id:
                    _fail("LINEAGE_REQUEST_CONFLICT", "A different concurrent request owns this identifier; no director lineage was attached.")
            ticket.confirm(run_id=run_id, active=True)
        return self._admission_result(plan_id, saved, replayed=False)

    @staticmethod
    def _admission_result(plan_id, admission, *, replayed):
        return {"plan_id": plan_id, "id": admission["run_id"], "replayed": replayed,
                "source_reviewed": False, "provider_dispatch_authorized": False, "production_qualified": False}

    def lineage(self, run_id):
        if not isinstance(run_id, str) or not _RUN.fullmatch(run_id):
            raise LineageError(404, "LINEAGE_RUN_UNAVAILABLE", "This run is unavailable in the workspace.")
        with self._tx() as cx:
            origin = self._origin(cx, run_id)
        value = self.plan(origin["root_plan_id"])
        value.update(run_id=run_id, origin=origin, lineage_kind="measured_edit" if origin["edits"] else "direct_director_admission",
                     factual_approval=False, artifact_quality_checked=False)
        return value

    def _edit(self, cx, timing_plan_id, *, expected_request=None):
        row = cx.execute("SELECT * FROM v3_plan_lineage_edits WHERE timing_plan_id=?", (timing_plan_id,)).fetchone()
        if row is None:
            return None
        self.timing._schema(cx)
        timing, document = self.timing._record(cx, timing_plan_id)
        revision = ExecutionRevision.from_dict(document["execution"])
        root, original, _ = self._plan(cx, row["root_plan_id"])
        value = _document(row)
        expected = {"schema_version": SCHEMA, "scope": self.scope, "request_id": row["request_id"],
                    "timing_plan_id": timing_plan_id, "timing_plan_sha256": timing["document_sha256"],
                    "parent_run_id": row["parent_run_id"], "root_plan_id": root["id"],
                    "root_plan_sha256": root["document_sha256"], "execution_digest": revision.digest,
                    "source_context_sha256": original["binding"]["source_context_sha256"],
                    "confirmed_offline": True, "source_reviewed": False, "provider_dispatch_authorized": False}
        if canonical(value) != canonical(expected) or row["parent_run_id"] != document["parent"]["run_id"]:
            _fail()
        run = cx.execute("SELECT id,request_digest,revision_id FROM v3_runs WHERE request_id=?", (row["request_id"],)).fetchone()
        if run is None or run["request_digest"] != revision.digest or run["revision_id"] != revision.revision_id:
            _fail()
        saved = cx.execute("SELECT document,digest FROM v3_execution_revisions WHERE id=?", (revision.revision_id,)).fetchone()
        if saved is None or saved["digest"] != revision.digest or saved["document"] != canonical(revision.to_dict()):
            _fail()
        if expected_request is not None and row["request_id"] != expected_request:
            _fail("LINEAGE_ALREADY_ADMITTED", "This measured edit already has a local preview. Open its saved run.")
        return {"run_id": run["id"], "parent_run_id": row["parent_run_id"], "root_plan_id": root["id"],
                "timing_plan_id": timing_plan_id, "request_id": row["request_id"],
                "admission_sha256": row["document_sha256"]}

    def _origin(self, cx, run_id, seen=()):
        if run_id in seen or len(seen) > MAX_EDIT_DEPTH:
            _fail("LINEAGE_DEPTH_HOLD", "The saved edit lineage is cyclic or exceeds its supported depth.")
        root = cx.execute("SELECT a.plan_id FROM v3_runs r JOIN v3_plan_lineage_admissions a ON a.request_id=r.request_id WHERE r.id=?", (run_id,)).fetchone()
        if root:
            admitted = self._admitted(cx, root["plan_id"])
            if admitted["run_id"] != run_id:
                _fail()
            return {"root_plan_id": root["plan_id"], "root_run_id": run_id,
                    "root_admission_sha256": admitted["admission_sha256"], "edits": []}
        if self._existing_direct_only:
            raise LineageError(404, "LINEAGE_UNAVAILABLE", "This run has no direct admitted director lineage.")
        row = cx.execute("SELECT e.timing_plan_id FROM v3_runs r JOIN v3_plan_lineage_edits e ON e.request_id=r.request_id WHERE r.id=?", (run_id,)).fetchone()
        if row is None:
            raise LineageError(404, "LINEAGE_UNAVAILABLE", "This run has no admitted director lineage. No source history is inferred from a copied manifest.")
        edit = self._edit(cx, row["timing_plan_id"])
        if edit["run_id"] != run_id:
            _fail()
        origin = self._origin(cx, edit["parent_run_id"], seen + (run_id,))
        if origin["root_plan_id"] != edit["root_plan_id"]:
            _fail()
        origin["edits"].append(edit)
        return origin

    def admit_edit(self, timing_plan_id, data):
        data = _request(data)
        with self._tx() as cx:
            self.timing._schema(cx)
            timing, document = self.timing._record(cx, timing_plan_id)
            previous = self._edit(cx, timing_plan_id, expected_request=data["request_id"])
            origin = self._origin(cx, document["parent"]["run_id"])
            root, original, _ = self._plan(cx, origin["root_plan_id"])
        if previous:
            return {"id": previous["run_id"], "timing_plan_id": timing_plan_id, "root_plan_id": root["id"],
                    "replayed": True, "source_reviewed": False, "provider_dispatch_authorized": False,
                    "production_qualified": False}
        if len(origin["edits"]) >= MAX_EDIT_DEPTH:
            _fail("LINEAGE_DEPTH_HOLD", "The supported measured-edit lineage limit was reached. Preserve its history.")
        if self.store.lookup_request(data["request_id"]):
            _fail("LINEAGE_REQUEST_CONFLICT", "This request identifier already belongs to a different run; no source history was attached.")
        if not self._matches_current(root["job_id"], original["binding"]):
            _fail("LINEAGE_SOURCE_CHANGED", "The original director evidence is no longer current for this measured edit.")
        value = {"schema_version": SCHEMA, "scope": self.scope, "request_id": data["request_id"],
                 "timing_plan_id": timing_plan_id, "timing_plan_sha256": timing["document_sha256"],
                 "parent_run_id": document["parent"]["run_id"], "root_plan_id": root["id"],
                 "root_plan_sha256": root["document_sha256"], "execution_digest": document["execution"]["digest"],
                 "source_context_sha256": original["binding"]["source_context_sha256"],
                 "confirmed_offline": True, "source_reviewed": False, "provider_dispatch_authorized": False}
        def precondition(cx):
            self._schema(cx)
            current_root, _, _ = self._plan(cx, root["id"])
            if (current_root["document_sha256"] != root["document_sha256"]
                    or self._origin(cx, document["parent"]["run_id"]) != origin
                    or self._snapshot(cx, root["job_id"]) != original["binding"]["journal_snapshot_sha256"]):
                _fail("LINEAGE_SOURCE_CHANGED", "Original source lineage changed before measured-edit admission.")
            if cx.execute("SELECT 1 FROM v3_plan_lineage_edits WHERE request_id=? OR timing_plan_id=?", (data["request_id"], timing_plan_id)).fetchone():
                _fail("LINEAGE_REQUEST_CONFLICT", "This measured edit has already been admitted.")
            cx.execute("INSERT INTO v3_plan_lineage_edits VALUES (?,?,?,?,?,?,?)",
                       (data["request_id"], timing_plan_id, document["parent"]["run_id"], root["id"],
                        canonical(value), digest_json(value), self._now()))
        result = self.timing.admit(timing_plan_id, data, lineage_precondition=precondition)
        with self._tx() as cx:
            saved = self._edit(cx, timing_plan_id, expected_request=data["request_id"])
            if saved is None or saved["run_id"] != result["id"]:
                _fail("LINEAGE_REQUEST_CONFLICT", "A different concurrent request owns this run; no source history was attached.")
            self._origin(cx, saved["run_id"])
        return {"id": result["id"], "timing_plan_id": timing_plan_id, "root_plan_id": root["id"],
                "replayed": result["replayed"], "source_reviewed": False, "provider_dispatch_authorized": False,
                "production_qualified": False}
