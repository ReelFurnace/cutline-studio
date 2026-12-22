"""Durable authenticated review attestations; no generation or release authority.

Only the authenticated application constructs this service. Media identities,
measurements and applicability come from the completed execution, never from the
review request. An attestation records what an account declares it reviewed; it
does not prove a distinct human's identity or that a player was actually watched.
"""
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import re
import sqlite3
import time
import unicodedata
import uuid

from ..db import Conflict
from .assets import AssetRevision, AssetStore
from .caption_alignment import caption_delivery, pinned_webvtt, verify_pinned_caption_report
from .caption_audio_evidence import verify_saved_audio_timing
from .execution import canonical, digest_json
from .speech import CAPTION_COMPILER_VERSION
from .speech_execution import read_supported_revision
from . import quality_report
from .quality_report import (DIMENSIONS, MAX_REPORT_BYTES, RUBRIC, SCHEMA, Evidence,
                             ReviewContext, assess)
from .store import V3Store
from .timeline import validate_timeline, webvtt

SERVICE_SCHEMA = "cutline.review-service.v1"
ASSESSOR_VERSION = "authenticated-review-service-v1"
SESSION_SECONDS = 3600
MAX_SESSIONS = 1024
MAX_SESSIONS_PER_RUN = 64
MAX_EVIDENCE_PER_SESSION = 128
MAX_DOCUMENT_BYTES = 262144
MAX_EXECUTION_BYTES = 1048576  # Admitted manifests are repeated in compiled node requests.
PLAYBACK_ATTESTATION = "I personally reviewed the stated media and time range in this session."
RATING_ATTESTATION = "These are my own ratings of this session's exact export; unavailable checks are inconclusive."
_REQUEST = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_SESSION = re.compile(r"review_session_[a-f0-9]{32}\Z")
_RUN = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
_KINDS = frozenset(("full_playback", "temporal_segment", "audio_playback", "caption_comparison"))
_OUTPUTS = {"_render": "video", "_timeline": "json", "_captions": "captions", "_verification": "json"}
_ASSET_COLUMNS = "asset_id,revision_id,kind,sha256,size_bytes,relative_path,metadata_json,provenance,producer_node_id"


class ReviewError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


_TABLES = {
    "v3_review_schema": """CREATE TABLE v3_review_schema (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL CHECK(version=1),
        contract TEXT NOT NULL, scope TEXT NOT NULL)""",
    "v3_review_sessions": """CREATE TABLE v3_review_sessions (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES v3_runs(id), principal_id TEXT NOT NULL,
        request_id TEXT NOT NULL, binding_json TEXT NOT NULL, binding_sha256 TEXT NOT NULL,
        created INTEGER NOT NULL, expires INTEGER NOT NULL,
        UNIQUE(run_id,principal_id,request_id))""",
    "v3_review_evidence": """CREATE TABLE v3_review_evidence (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES v3_review_sessions(id),
        request_id TEXT NOT NULL, request_digest TEXT NOT NULL, document_json TEXT NOT NULL,
        document_sha256 TEXT NOT NULL, created INTEGER NOT NULL, UNIQUE(session_id,request_id))""",
    "v3_review_decisions": """CREATE TABLE v3_review_decisions (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL UNIQUE REFERENCES v3_review_sessions(id),
        request_id TEXT NOT NULL, request_digest TEXT NOT NULL, report_json TEXT NOT NULL,
        decision_json TEXT NOT NULL, decision_sha256 TEXT NOT NULL, created INTEGER NOT NULL)""",
}
_OBJECTS = {name: ("table", sql) for name, sql in _TABLES.items()}
for _table in _TABLES:
    for _action in ("UPDATE", "DELETE"):
        _name = _table + "_no_" + _action.lower()
        _OBJECTS[_name] = ("trigger", f"CREATE TRIGGER {_name} BEFORE {_action} ON {_table} "
                           "BEGIN SELECT RAISE(ABORT,'Review history is immutable'); END")
# SQLite REPLACE may delete a conflicting row without running DELETE triggers
# when recursive_triggers is off. Refuse every collision before SQLite can
# perform that delete, including explicit rowid/_rowid_/oid replacement.
_COLLISIONS = {
    "v3_review_schema": "singleton=NEW.singleton",
    "v3_review_sessions": "id=NEW.id OR (run_id=NEW.run_id AND principal_id=NEW.principal_id AND request_id=NEW.request_id)",
    "v3_review_evidence": "id=NEW.id OR (session_id=NEW.session_id AND request_id=NEW.request_id)",
    "v3_review_decisions": "id=NEW.id OR session_id=NEW.session_id",
}
for _table, _collision in _COLLISIONS.items():
    _name = _table + "_no_replace"
    _OBJECTS[_name] = ("trigger", f"CREATE TRIGGER {_name} BEFORE INSERT ON {_table} "
        f"WHEN EXISTS (SELECT 1 FROM {_table} WHERE rowid=NEW.rowid OR {_collision}) "
        "BEGIN SELECT RAISE(ABORT,'Review history cannot be replaced'); END")


def _sql(value):
    return " ".join(value.strip().rstrip(";").split())


def _fields(data, required, optional=()):
    if type(data) is not dict or not set(required) <= data.keys() or data.keys() - set(required) - set(optional):
        raise ReviewError(400, "REVIEW_FIELDS", "This review request has missing or unsupported fields.")


def _request(value):
    if not isinstance(value, str) or not _REQUEST.fullmatch(value):
        raise ReviewError(400, "REVIEW_REQUEST_ID", "Use a bounded review request identifier.")


def _text(value):
    return (isinstance(value, str) and 1 <= len(value.strip()) <= 600 and len(value) <= 600
            and not any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in value))


def _load(raw, *, limit=MAX_DOCUMENT_BYTES):
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError()
            value[key] = item
        return value
    def constant(_):
        raise ValueError()
    if not isinstance(raw, (str, bytes)) or not 0 < len(raw) <= limit:
        raise ValueError()
    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    # Canonical encoding also rejects infinities, invalid UTF-8 and huge/deep data.
    if len(canonical(value).encode("utf-8")) > limit:
        raise ValueError()
    return value


def _principal_id(scope):
    return "reviewer_" + hashlib.sha256(("cutline.reviewer.v1\0" + scope.account_id).encode()).hexdigest()


class ReviewService:
    """The principal is the server-authenticated account in V3Store.scope.

    The legacy ``owner`` principal represents one shared owner account, not an
    identifiable team member. A future multi-person reviewer role must enter via
    authenticated server code; no request can select a principal or human kind.
    """

    def __init__(self, store: V3Store, *, clock=time.time, initialize=True):
        if type(store) is not V3Store:
            raise TypeError("A trusted authenticated V3Store is required.")
        self.store, self.scope, self.clock = store, store.scope, clock
        self.assets = AssetStore(store, read_only=initialize is False)
        self.principal_id = _principal_id(self.scope)
        self.scope_json = canonical(self.scope.to_dict())
        with self.store.tx(initialize) as cx:
            self._schema(cx, initialize=initialize)

    def _schema(self, cx, *, initialize=False):
        found = {row["name"]: (row["type"], _sql(row["sql"] or "")) for row in cx.execute(
            "SELECT name,type,sql FROM sqlite_master WHERE name GLOB 'v3_review_*'")}
        if not found and initialize:
            for kind, statement in _OBJECTS.values():
                cx.execute(statement)
            cx.execute("INSERT INTO v3_review_schema VALUES (1,1,?,?)", (SERVICE_SCHEMA, self.scope_json))
        elif found != {name: (kind, _sql(statement)) for name, (kind, statement) in _OBJECTS.items()}:
            raise ReviewError(409, "REVIEW_SCHEMA_HOLD", "The saved review schema is incomplete or unsupported. Restore compatible history.")
        rows = cx.execute("SELECT singleton,version,contract,scope FROM v3_review_schema").fetchall()
        if len(rows) != 1 or tuple(rows[0]) != (1, 1, SERVICE_SCHEMA, self.scope_json):
            raise ReviewError(409, "REVIEW_SCHEMA_HOLD", "The saved review version or workspace identity is unsupported.")

    @contextmanager
    def _tx(self, write=False):
        with self.store.tx(write) as cx:
            self._schema(cx)
            yield cx

    def _now(self):
        now = self.clock()
        if type(now) not in (int, float) or not 0 <= now < 10**12:
            raise ReviewError(503, "REVIEW_CLOCK", "The review clock is unavailable.")
        return int(now)

    @staticmethod
    def _run(cx, run_id):
        if not isinstance(run_id, str) or not _RUN.fullmatch(run_id):
            raise ReviewError(404, "REVIEW_UNAVAILABLE", "The review is unavailable in this workspace.")
        run = cx.execute("SELECT * FROM v3_runs WHERE id=?", (run_id,)).fetchone()
        if run is None or V3Store._is_private_native_run(cx, run_id):
            raise ReviewError(404, "REVIEW_UNAVAILABLE", "The review is unavailable in this workspace.")
        return run

    def _binding(self, cx, run_id):
        """Resolve one current database snapshot plus checksum-verified files."""
        run = self._run(cx, run_id)
        if run["state"] != "review" or run["cancel_requested"]:
            raise ReviewError(409, "REVIEW_RUN_HOLD", "Only an uncancelled completed export can receive a current review.")
        try:
            saved = cx.execute("SELECT document FROM v3_execution_revisions WHERE id=?", (run["revision_id"],)).fetchone()
            revision = read_supported_revision(_load(saved[0], limit=MAX_EXECUTION_BYTES))
            if revision.scope != self.scope or revision.digest != run["request_digest"]:
                raise ValueError()
            rows = {row["node_id"]: row for row in cx.execute("SELECT * FROM v3_nodes WHERE run_id=?", (run_id,))}
            if set(rows) != {node.node_id for node in revision.nodes}:
                raise ValueError()
            logical = {}
            for node in revision.nodes:
                row = rows[node.node_id]
                if (row["state"] != "done" or row["kind"] != node.kind
                        or row["request_digest"] != digest_json(node.to_dict())):
                    raise ValueError()
                asset_row = cx.execute("SELECT " + _ASSET_COLUMNS + " FROM v3_assets WHERE revision_id=?",
                                       (row["asset_revision_id"],)).fetchone()
                if asset_row is None:
                    raise ValueError()
                asset = AssetRevision(**dict(asset_row))
                if asset.kind != node.artifact_kind:
                    raise ValueError()
                logical[node.asset_id] = asset
                if node.asset_id in _OUTPUTS:
                    # Final derived artifacts cannot be borrowed from a different run.
                    produced = cx.execute("SELECT t.run_id,t.node_id,t.revision_id FROM v3_assets a "
                        "JOIN v3_attempts t ON t.id=a.producer_attempt_id WHERE a.revision_id=?",
                        (asset.revision_id,)).fetchone()
                    completed = cx.execute("SELECT 1 FROM v3_attempts WHERE run_id=? AND node_id=? "
                        "AND revision_id=? AND asset_revision_id=? AND state='completed'",
                        (run_id, node.node_id, revision.revision_id, asset.revision_id)).fetchone()
                    if (produced is None or tuple(produced) != (run_id, node.node_id, revision.revision_id)
                            or asset.asset_id != node.asset_id or asset.producer_node_id != node.node_id or not completed):
                        raise ValueError()
            if not _OUTPUTS.keys() <= logical.keys():
                raise ValueError()
            paths = {name: self.assets.path(logical[name], verify=True) for name in _OUTPUTS}
            def document(name):
                asset = logical[name]
                if asset.size_bytes > MAX_DOCUMENT_BYTES:
                    raise ValueError()
                raw = paths[name].read_bytes()
                if hashlib.sha256(raw).hexdigest() != asset.sha256:
                    raise ValueError()
                return _load(raw)
            timeline, verification = document("_timeline"), document("_verification")
            from .long_silent_execution import LONG_SILENT_COMPILER
            is_long_silent = revision.compiler_version == LONG_SILENT_COMPILER
            if is_long_silent:
                from .long_silent_run import validate_long_silent_timeline
                validate_long_silent_timeline(timeline, revision)
            else:
                validate_timeline(timeline)
            render = logical["_render"]
            measured = render.metadata
            frames = timeline["duration_frames"]
            video = verification["video"]
            if (verification["schema_version"] != "cutline.media-verification.v1"
                    or verification["technical_status"] not in ("pass", "fail", "inconclusive")
                    or verification["artifact_sha256"] != render.sha256
                    or verification["timeline_digest"] != digest_json(timeline)
                    or measured["timeline_digest"] != digest_json(timeline)
                    or verification["source_revisions"] != timeline["source_revisions"]
                    or verification["source_hashes"] != timeline["source_hashes"]
                    or verification["captions"]["status"] != timeline["caption_status"]
                    or logical["_verification"].metadata.get("technical_status") != verification["technical_status"]
                    or (video["width"], video["height"], video["fps_num"], video["fps_den"], video["frame_count"]) != (720, 1280, 30, 1, frames)
                    or any(measured.get(field) != video[field] for field in
                           ("width", "height", "fps_num", "fps_den", "frame_count", "duration_num", "duration_den"))):
                raise ValueError()
            caption_asset = logical["_captions"]
            caption_metadata = caption_asset.metadata
            timeline_metadata = logical["_timeline"].metadata
            delivery = None
            if is_long_silent:
                from .long_silent_run import SIDECAR, validate_long_silent_export_record
                validate_long_silent_export_record(timeline, verification, render)
                if "pinned_caption_evidence" in timeline_metadata or "caption_delivery" in caption_metadata:
                    raise ValueError("This explicitly silent execution has no caption authority.")
                sidecar = SIDECAR
            elif "pinned_caption_evidence" not in timeline_metadata:
                if (revision.compiler_version == CAPTION_COMPILER_VERSION
                        or {"caption_delivery", "pinned_caption_evidence_sha256"} & verification.keys()
                        or "caption_delivery" in caption_metadata):
                    raise ValueError()
                sidecar = webvtt(timeline).encode("utf-8")
            else:
                evidence = verify_pinned_caption_report(timeline, timeline_metadata["pinned_caption_evidence"], revision)
                verify_saved_audio_timing(verification, timeline)
                sidecar = pinned_webvtt(timeline).encode("utf-8")
                expected = caption_delivery(timeline, evidence, sidecar)
                delivery = {**expected, "caption_revision_id": caption_asset.revision_id}
                if (caption_asset.sha256 != expected["caption_sha256"]
                        or canonical(caption_metadata.get("caption_delivery")) != canonical(expected)
                        or canonical(verification.get("caption_delivery")) != canonical(delivery)
                        or verification.get("pinned_caption_evidence_sha256") != evidence["report_sha256"]):
                    raise ValueError()
            if caption_asset.size_bytes > MAX_DOCUMENT_BYTES or paths["_captions"].read_bytes() != sidecar:
                raise ValueError()
            for name, source in timeline["source_revisions"].items():
                if logical[name].revision_id != source or logical[name].sha256 != timeline["source_hashes"][name]:
                    raise ValueError()
            narrated = timeline["audio_policy"] == "external_narration"
            # The executable schema does not carry a trusted factual intent/source
            # map yet. Unknown intent is required/inconclusive, never inferred fiction.
            context = {"frames": frames, "narrated": narrated, "captions": narrated or bool(timeline["captions"]),
                "object_quality_required": True, "continuity_required": len(timeline["video"]) > 1,
                "nonfiction": True, "source_map_complete": False}
            holds = ["SOURCE_CONTEXT_UNAVAILABLE", "PRODUCTION_PROMOTION_UNAVAILABLE"]
            if any(asset.provenance == "synthetic_offline" for asset in logical.values()):
                holds.append("SYNTHETIC_MEDIA_ONLY")
            binding = {"schema_version": SERVICE_SCHEMA, "scope": self.scope.to_dict(), "run_id": run_id,
                "execution_revision_id": revision.revision_id, "execution_digest": revision.digest,
                "manifest_sha256": digest_json(revision.manifest), "rubric": RUBRIC,
                "assessor_version": ASSESSOR_VERSION, "technical_status": verification["technical_status"],
                "factual_intent": "unknown",
                "caption_evidence_available": bool(timeline["captions"]) and timeline["caption_status"] == "measured_utterance_windows",
                "context": context, "holds": holds,
                "artifacts": {name: {"revision_id": logical[name].revision_id, "sha256": logical[name].sha256,
                    "size_bytes": logical[name].size_bytes, "provenance": logical[name].provenance} for name in _OUTPUTS},
                "source_revisions": timeline["source_revisions"], "source_hashes": timeline["source_hashes"]}
            if is_long_silent:
                from .long_silent_review import build_proof, validate_saved_proof
                binding["long_silent_proof"] = build_proof(binding, verification["long_silent_native"])
                validate_saved_proof(binding, revision, render, logical["_verification"])
            if delivery is not None:
                binding["caption_delivery"] = delivery
                binding["caption_evidence_available"] = delivery["complete"]
            return binding
        except (Conflict, ValueError, TypeError, KeyError, IndexError, AttributeError, OSError, RecursionError):
            raise ReviewError(409, "REVIEW_ARTIFACT_HOLD", "The completed export or its immutable technical evidence is missing, changed or inconsistent.") from None

    def _session(self, cx, run_id, session_id):
        self._run(cx, run_id)
        if not isinstance(session_id, str) or not _SESSION.fullmatch(session_id):
            raise ReviewError(404, "REVIEW_UNAVAILABLE", "The review is unavailable in this workspace.")
        row = cx.execute("SELECT * FROM v3_review_sessions WHERE id=? AND run_id=? AND principal_id=?",
                         (session_id, run_id, self.principal_id)).fetchone()
        if row is None:
            raise ReviewError(404, "REVIEW_UNAVAILABLE", "The review is unavailable in this workspace.")
        return row

    def _saved_binding(self, cx, session):
        try:
            value = _load(session["binding_json"])
            if (digest_json(value) != session["binding_sha256"] or value["scope"] != self.scope.to_dict()
                    or value["run_id"] != session["run_id"] or value["schema_version"] != SERVICE_SCHEMA
                    or value["rubric"] != quality_report.RUBRIC or value["assessor_version"] != ASSESSOR_VERSION
                    or value["factual_intent"] != "unknown" or value["context"]["nonfiction"] is not True
                    or value["context"]["source_map_complete"] is not False
                    or type(value["holds"]) is not list
                    or not {"SOURCE_CONTEXT_UNAVAILABLE", "PRODUCTION_PROMOTION_UNAVAILABLE"} <= set(value["holds"])):
                raise ValueError()
            if "long_silent_proof" in value:
                from .long_silent_review import validate_saved_proof
                saved = cx.execute("SELECT document FROM v3_execution_revisions WHERE id=? AND digest=?",
                                   (value["execution_revision_id"], value["execution_digest"])).fetchone()
                revision = read_supported_revision(_load(saved[0], limit=MAX_EXECUTION_BYTES))
                def retained_artifact(name):
                    columns = ",".join("a." + field for field in _ASSET_COLUMNS.split(","))
                    original = cx.execute(f"SELECT {columns} FROM v3_assets a JOIN v3_attempts t"
                        " ON t.id=a.producer_attempt_id WHERE a.revision_id=? AND t.run_id=? AND t.revision_id=?"
                        " AND a.asset_id=? AND t.node_id=? AND a.producer_node_id=t.node_id"
                        " AND t.asset_revision_id=a.revision_id AND t.state='completed'",
                        (value["artifacts"][name]["revision_id"], value["run_id"], revision.revision_id, name,
                         next(n.node_id for n in revision.nodes if n.asset_id == name))).fetchone()
                    if original is None:
                        raise ValueError()
                    return AssetRevision(**dict(original))
                validate_saved_proof(value, revision, retained_artifact("_render"), retained_artifact("_verification"))
            self._context(value, ())
            return value
        except (ValueError, KeyError, TypeError, RecursionError, IndexError, StopIteration):
            raise ReviewError(409, "REVIEW_HISTORY_HOLD", "The immutable review history is unsupported or inconsistent.") from None

    def _current(self, cx, session, *, writable):
        binding = self._saved_binding(cx, session)
        if binding != self._binding(cx, session["run_id"]):
            raise ReviewError(409, "REVIEW_STALE", "This session belongs to an older export, execution revision or rubric. Start a new session.")
        if writable and not session["created"] <= self._now() < session["expires"]:
            raise ReviewError(409, "REVIEW_SESSION_EXPIRED", "This review session expired or its clock changed. Start a new session.")
        return binding

    def _evidence(self, cx, session, binding):
        records = []
        try:
            for row in cx.execute("SELECT * FROM v3_review_evidence WHERE session_id=? ORDER BY created,rowid", (session["id"],)):
                value = _load(row["document_json"])
                if (digest_json(value) != row["document_sha256"] or value["id"] != row["id"]
                        or value["session_id"] != session["id"] or value["principal_id"] != self.principal_id
                        or value["artifact_sha256"] != binding["artifacts"]["_render"]["sha256"]
                        or value["attestation"] != PLAYBACK_ATTESTATION):
                    raise ValueError()
                records.append(value)
            if len(records) > MAX_EVIDENCE_PER_SESSION:
                raise ValueError()
            return records
        except (ValueError, TypeError, KeyError, RecursionError):
            raise ReviewError(409, "REVIEW_HISTORY_HOLD", "The immutable review evidence is unsupported or inconsistent.") from None

    def _context(self, binding, evidence):
        context_type = ReviewContext
        if "long_silent_proof" in binding:
            from .long_silent_review import LongSilentReviewContext
            context_type = LongSilentReviewContext
        return context_type(artifact_sha256=binding["artifacts"]["_render"]["sha256"],
            manifest_sha256=binding["manifest_sha256"], reviewer_kind="human", reviewer_id=self.principal_id,
            assessor_version=binding["assessor_version"], technical_status=binding["technical_status"], **binding["context"],
            evidence=tuple(Evidence(id=e["id"], artifact_sha256=e["artifact_sha256"], kind=e["kind"],
                start_frame=e["start_frame"], end_frame=e["end_frame"]) for e in evidence))

    def _evaluate(self, request, binding, evidence):
        context = self._context(binding, evidence)
        report = None if request["dimensions"] is None else canonical({"schema": SCHEMA, "rubric": binding["rubric"],
            "artifact_sha256": context.artifact_sha256, "manifest_sha256": context.manifest_sha256,
            "dimensions": request["dimensions"]})
        if "long_silent_proof" in binding:
            from .long_silent_review import assess_long_silent
            decision = asdict(assess_long_silent(report, context))
        else:
            decision = asdict(assess(report, context))
        if {"SOURCE_CONTEXT_UNAVAILABLE", "SYNTHETIC_MEDIA_ONLY"} & set(binding["holds"]):
            decision["quality_accepted"] = False
        decision.update(human_review_basis="authenticated_self_attestation", attestation=RATING_ATTESTATION,
            distinct_human_verified=False, production_qualified=False, holds=binding["holds"])
        return decision

    def _decision(self, cx, session):
        row = cx.execute("SELECT * FROM v3_review_decisions WHERE session_id=?", (session["id"],)).fetchone()
        if row is None:
            return None
        try:
            value = _load(row["decision_json"])
            request = _load(row["report_json"], limit=MAX_REPORT_BYTES)
            _fields(request, ("request_id", "dimensions", "attestation"))
            _request(request["request_id"])
            binding = self._saved_binding(cx, session)
            expected = self._evaluate(request, binding, self._evidence(cx, session, binding))
            if (digest_json(value) != row["decision_sha256"] or digest_json(request) != row["request_digest"]
                    or request["request_id"] != row["request_id"] or request["attestation"] != RATING_ATTESTATION
                    or canonical(value) != canonical(expected)):
                raise ValueError()
            return {"id": row["id"], "created_at": row["created"], "request_id": row["request_id"],
                    "submission_digest": row["request_digest"], "decision": value}
        except (ValueError, TypeError, KeyError, RecursionError, ReviewError):
            raise ReviewError(409, "REVIEW_HISTORY_HOLD", "The immutable review decision is unsupported or inconsistent.") from None

    def _view(self, cx, session, *, replayed=False):
        binding = self._saved_binding(cx, session)
        evidence = self._evidence(cx, session, binding)
        decision = self._decision(cx, session)
        current, reason = True, None
        try:
            self._current(cx, session, writable=decision is None)
        except ReviewError as error:
            current, reason = False, error.code
        context = self._context(binding, evidence)
        return {"schema_version": SERVICE_SCHEMA, "session_id": session["id"], "run_id": session["run_id"],
            "created_at": session["created"], "expires_at": session["expires"], "binding": binding,
            "reviewer": {"principal_id": self.principal_id, "identity_basis": "authenticated_account",
                "viewing_basis": "explicit_self_attestation", "distinct_human_verified": False,
                "shared_owner_account": self.scope.account_id == "owner"},
            "applicable_dimensions": [d for d in DIMENSIONS if d in context.applicable],
            "state": ("submitted" if decision else "open") if current else "hold",
            "current_binding": current, "hold_reason": reason, "evidence": evidence, "review": decision,
            "current_creative_status": decision["decision"]["creative_status"] if current and decision else "inconclusive",
            "quality_accepted": bool(current and decision and decision["decision"]["quality_accepted"]),
            "replayed": replayed, "provider_dispatch_authorized": False, "production_qualified": False}

    def create_session(self, run_id, data):
        _fields(data, ("request_id",))
        _request(data["request_id"])
        with self._tx(True) as cx:
            self._run(cx, run_id)
            previous = cx.execute("SELECT * FROM v3_review_sessions WHERE run_id=? AND principal_id=? AND request_id=?",
                                  (run_id, self.principal_id, data["request_id"])).fetchone()
            if previous:
                self._current(cx, previous, writable=self._decision(cx, previous) is None)
                return self._view(cx, previous, replayed=True)
            binding = self._binding(cx, run_id)
            if (cx.execute("SELECT count(*) FROM v3_review_sessions").fetchone()[0] >= MAX_SESSIONS
                    or cx.execute("SELECT count(*) FROM v3_review_sessions WHERE run_id=?", (run_id,)).fetchone()[0] >= MAX_SESSIONS_PER_RUN):
                raise ReviewError(429, "REVIEW_SESSION_LIMIT", "The retained review session limit was reached. Preserve history before a reviewed capacity migration.")
            now, session_id = self._now(), "review_session_" + uuid.uuid4().hex
            cx.execute("INSERT INTO v3_review_sessions VALUES (?,?,?,?,?,?,?,?)", (session_id, run_id,
                self.principal_id, data["request_id"], canonical(binding), digest_json(binding), now, now + SESSION_SECONDS))
            return self._view(cx, self._session(cx, run_id, session_id))

    def record_evidence(self, run_id, session_id, data):
        _fields(data, ("request_id", "kind", "start_frame", "end_frame", "attestation", "note"))
        _request(data["request_id"])
        if data["attestation"] != PLAYBACK_ATTESTATION or not _text(data["note"]):
            raise ReviewError(400, "REVIEW_ATTESTATION", "Explicit personal review attestation and a bounded evidence note are required.")
        if type(data["kind"]) is not str or data["kind"] not in _KINDS:
            raise ReviewError(400, "REVIEW_EVIDENCE_KIND", "Use a supported media review attestation; source-review authority is not available here.")
        with self._tx(True) as cx:
            session = self._session(cx, run_id, session_id)
            binding = self._current(cx, session, writable=True)
            previous = cx.execute("SELECT request_digest FROM v3_review_evidence WHERE session_id=? AND request_id=?",
                                  (session_id, data["request_id"])).fetchone()
            if previous:
                if previous[0] != digest_json(data):
                    raise ReviewError(409, "REVIEW_REPLAY_CONFLICT", "This evidence request identifier already records different evidence.")
                return self._view(cx, session, replayed=True)
            if self._decision(cx, session):
                raise ReviewError(409, "REVIEW_SESSION_CONSUMED", "This session already has an immutable submitted review. Start a new session.")
            if data["kind"] == "caption_comparison" and binding["context"]["captions"] and not binding["caption_evidence_available"]:
                raise ReviewError(409, "REVIEW_CAPTIONS_UNAVAILABLE", "Complete measured captions are unavailable for comparison; caption approval must remain inconclusive.")
            start, end, frames = data["start_frame"], data["end_frame"], binding["context"]["frames"]
            if (type(start) is not int or type(end) is not int or not 0 <= start < end <= frames
                    or (data["kind"] == "full_playback" and (start, end) != (0, frames))
                    or (data["kind"] == "caption_comparison" and not binding["context"]["captions"])):
                raise ReviewError(400, "REVIEW_EVIDENCE_BOUNDS", "Evidence must match the current export's measured frames and applicable media.")
            if cx.execute("SELECT count(*) FROM v3_review_evidence WHERE session_id=?", (session_id,)).fetchone()[0] >= MAX_EVIDENCE_PER_SESSION:
                raise ReviewError(429, "REVIEW_EVIDENCE_LIMIT", "This session reached its bounded evidence limit.")
            now, evidence_id = self._now(), "evidence_" + uuid.uuid4().hex
            document = {"id": evidence_id, "session_id": session_id, "principal_id": self.principal_id,
                "artifact_sha256": binding["artifacts"]["_render"]["sha256"], "created_at": now,
                **{k: data[k] for k in ("kind", "start_frame", "end_frame", "attestation", "note")}}
            cx.execute("INSERT INTO v3_review_evidence VALUES (?,?,?,?,?,?,?)", (evidence_id, session_id,
                data["request_id"], digest_json(data), canonical(document), digest_json(document), now))
            return self._view(cx, session)

    def submit(self, run_id, session_id, data):
        _fields(data, ("request_id", "dimensions", "attestation"))
        _request(data["request_id"])
        if data["attestation"] != RATING_ATTESTATION:
            raise ReviewError(400, "REVIEW_ATTESTATION", "An explicit personal rating attestation is required.")
        try:
            encoded = canonical(data)
            if len(encoded.encode("utf-8")) > MAX_REPORT_BYTES:
                raise ValueError()
        except (ValueError, UnicodeError, TypeError, RecursionError):
            raise ReviewError(400, "REVIEW_REPORT_SIZE", "Use a bounded JSON review report with valid text and numbers.") from None
        with self._tx(True) as cx:
            session = self._session(cx, run_id, session_id)
            prior = self._decision(cx, session)
            if prior:
                if prior["submission_digest"] != digest_json(data):
                    raise ReviewError(409, "REVIEW_REPLAY_CONFLICT", "This session already records a different immutable review.")
                # Exact lost-ack replay is retrieval only. A stale/cancelled result
                # is returned as held, never as a new current acceptance.
                return self._view(cx, session, replayed=True)
            binding = self._current(cx, session, writable=True)
            evidence = self._evidence(cx, session, binding)
            decision = self._evaluate(data, binding, evidence)
            now, review_id = self._now(), "review_" + uuid.uuid4().hex
            cx.execute("INSERT INTO v3_review_decisions VALUES (?,?,?,?,?,?,?,?)", (review_id, session_id,
                data["request_id"], digest_json(data), encoded, canonical(decision), digest_json(decision), now))
            return self._view(cx, session)

    def _declared_factual_lineage(self, cx, view):
        """Read-only exact direct lineage; never confers factual authority."""
        if not view["current_binding"]:
            return None
        from .director_execution import DirectorExecution, LineageError
        from .director_journal import JournalError
        from .timing_revisions import TimingError

        try:
            # Ordinary or measured-edit Review does not inherit source context
            # from a manifest match, and does not provision director tables.
            if not cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='v3_plan_lineage_admissions'").fetchone():
                return None
            run_id = view["run_id"]
            if not cx.execute("SELECT 1 FROM v3_runs AS r JOIN v3_plan_lineage_admissions AS a "
                              "ON a.request_id=r.request_id WHERE r.id=?", (run_id,)).fetchone():
                return None
            lineage = DirectorExecution(self.store, initialize=False).lineage(run_id)
            plan, origin, admission = lineage["binding"], lineage["origin"], lineage["admission"]
            review, execution = plan["review"], plan["execution"]
            saved = view["binding"]
            if (lineage["scope"] != saved["scope"] or lineage["run_id"] != run_id
                    or lineage["current_binding"] is not True or lineage["factual_approval"] is not False
                    or lineage["lineage_kind"] != "direct_director_admission"
                    or origin["root_run_id"] != run_id or origin["edits"]
                    or origin["root_admission_sha256"] != admission["admission_sha256"]
                    or admission["run_id"] != run_id
                    or plan["factual_intent"] != "nonfiction" or plan["source_reviewed"] is not False
                    or review["source_support"] != "unverified" or review["response_source"] != "offline_import"
                    or execution["revision_id"] != saved["execution_revision_id"]
                    or execution["digest"] != saved["execution_digest"]
                    or digest_json(review["manifest"]) != saved["manifest_sha256"]
                    or digest_json(review["claims"]) != plan["claims_sha256"]):
                return None
            return lineage
        except (Conflict, LineageError, JournalError, TimingError, sqlite3.Error, KeyError, ValueError, TypeError):
            return None

    def _declared_factual_context(self, cx, view):
        lineage = self._declared_factual_lineage(cx, view)
        if lineage is None:
            return None
        review = lineage["binding"]["review"]
        return {"claims_count": len(review["claims"]), "sources_count": len(review["sources"])}

    def session(self, run_id, session_id):
        with self._tx() as cx:
            return self._view(cx, self._session(cx, run_id, session_id))

    def session_with_declared_context(self, cx, run_id, session_id):
        # Caller owns a shared, scoped read snapshot. Do not bootstrap it.
        self._schema(cx)
        view = self._view(cx, self._session(cx, run_id, session_id))
        context = self._declared_factual_context(cx, view)
        return {**view, "declared_factual_context": context} if context is not None else view

    def history(self, run_id):
        with self._tx() as cx:
            self._run(cx, run_id)
            # Compact retained history is bounded. Detailed retrieval performs
            # the current file/rubric check; these summaries confer no authority.
            records = []
            for row in cx.execute("SELECT * FROM v3_review_sessions WHERE run_id=? AND principal_id=? ORDER BY created,rowid",
                                  (run_id, self.principal_id)):
                binding = self._saved_binding(cx, row)
                review = self._decision(cx, row)
                records.append({"session_id": row["id"], "created_at": row["created"], "expires_at": row["expires"],
                    "execution_digest": binding["execution_digest"], "artifact_sha256": binding["artifacts"]["_render"]["sha256"],
                    "rubric": binding["rubric"], "review_id": review["id"] if review else None,
                    "recorded_creative_status": review["decision"]["creative_status"] if review else "inconclusive",
                    "current_binding_checked": False})
            return {"schema_version": SERVICE_SCHEMA, "run_id": run_id, "sessions": records,
                    "provider_dispatch_authorized": False, "production_qualified": False}
