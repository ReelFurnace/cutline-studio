"""Authenticated V3 service boundary, invoked after the existing WSGI guards.

Only explicitly enabled local execution is available. A live request fails with
its real gate; it is never replaced by a synthetic demo. Stored server proposals
bind admission to their immutable execution document, not client-supplied pins.
"""
from dataclasses import dataclass
import json
import math
import re
import time
import uuid

from ..db import Conflict
from ..admission import ConfirmedNonAdmission
from .assets import AssetStore
from .bound_timing import bound_timing_issues
from .costing import BudgetLedger
from .director_journal import DirectorJournal, JournalError
from .director_execution import DirectorExecution, LineageError
from .execution import TrustedScope, canonical, offline_placement_issues
from .quiet_join_execution import compile_ordinary_execution, quiet_join_mix_enabled, read_ordinary_revision
from .manifest import parse_and_validate_manifest
from .plan_assessment import ENVELOPE, assess, assess_offline_revision, policy_pin
from .registry import REGISTRY_VERSION, documented_profiles, offline_profiles, public_registry
from .review_service import ReviewError, ReviewService
from .timing_revisions import TimingError, TimingService
from .store import UnsupportedSavedRevision, V3Store

API_VERSION = "cutline.api.v3"
MAX_BODY = 262144
_RUN = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
_PLAN = re.compile(r"plan_[a-f0-9]{32}\Z")
_REQUEST = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


class APIError(Exception):
    def __init__(self, status, code, message, *, details=None):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details

    def public(self):
        value = {"api_version": API_VERSION, "error": self.message, "code": self.code}
        if self.details is not None:
            value["details"] = self.details
        return value


def request_error(code, message, action):
    return APIError(400, code, message, details=[{"code": code, "path": "$", "item_id": None,
                                                 "message": message, "action": action}])


def request_size_error():
    return request_error("REQUEST_SIZE", "A nonempty V3 request of at most 262144 bytes is required.",
                         "Use a complete bounded JSON document without adding bulk media.")


def read_wsgi_json(environ):
    """Validate the declared V3 size before touching the request stream."""
    try:
        size = int(environ.get("CONTENT_LENGTH") or 0)
    except (TypeError, ValueError, OverflowError):
        raise request_size_error() from None
    if not 1 <= size <= MAX_BODY:
        raise request_size_error()
    raw = environ["wsgi.input"].read(size)
    if not isinstance(raw, bytes) or len(raw) != size:
        raise request_size_error()
    return read_json(raw)


def read_json(raw):
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_BODY:
        raise request_size_error()
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError("Duplicate object key")
            value[key] = item
        return value
    def reject_constant(value):
        raise ValueError("Non-finite number")
    def check(value, depth=0):
        if depth > 32:
            raise ValueError("Nested request limit exceeded")
        if isinstance(value, str):
            value.encode("utf-8", "strict")
        elif isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Non-finite number")
        elif isinstance(value, dict):
            for key, item in value.items():
                check(key, depth+1)
                check(item, depth+1)
        elif isinstance(value, list):
            for item in value:
                check(item, depth+1)
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=reject_constant)
        if type(value) is not dict:
            raise ValueError("An object is required")
        check(value)
        return value
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise request_error("INVALID_JSON", "The request is not valid bounded JSON.",
                            "Send one UTF-8 object with unique keys, finite numbers and valid text.") from None


def fields(data, required, optional=()):
    if type(data) is not dict or not set(required) <= data.keys() or data.keys() - set(required) - set(optional):
        raise APIError(400, "REQUEST_FIELDS", "This request has missing or unsupported fields.")
    if data.get("api_version") != API_VERSION:
        raise APIError(400, "API_VERSION", "This request needs the supported V3 API version.")


@dataclass(frozen=True)
class Artifact:
    path: object
    content_type: str
    filename: str
    sha256: str
    size_bytes: int


class V3API:
    def __init__(self, store, scope: TrustedScope, *, enabled=False, admission=None, director_enabled=False,
                 quiet_join_mix_enabled=False):
        if not enabled:
            raise APIError(404, "V3_DISABLED", "V3 local execution is not enabled in this environment.")
        self.store = V3Store(store, scope)
        self.scope = scope
        self.scope_key = scope.account_id + "/" + scope.workspace_id
        self.assets = AssetStore(self.store)
        self.admission = admission
        self.director_enabled = director_enabled is True
        self.quiet_join_mix_enabled = quiet_join_mix_enabled is True and scope.account_id == "owner"
        with self.store.tx() as cx:
            cx.execute("""CREATE TABLE IF NOT EXISTS v3_api_plans (
                id TEXT PRIMARY KEY, scope TEXT NOT NULL, registry_revision TEXT NOT NULL,
                revision_digest TEXT NOT NULL, document TEXT NOT NULL,
                created INTEGER NOT NULL, expires INTEGER NOT NULL)""")
            for action in ("UPDATE", "DELETE"):
                cx.execute(f"CREATE TRIGGER IF NOT EXISTS v3_api_plans_no_{action.lower()} BEFORE {action} "
                           "ON v3_api_plans BEGIN SELECT RAISE(ABORT,'Plan proposals are immutable'); END")

    def _verify_bound_media(self, revision, *, verify_bytes):
        sources = {}
        for node in revision.nodes:
            source_id = node.request.get("source_revision_id")
            if source_id:
                source = self.assets.get(source_id)
                if source.kind != node.artifact_kind:
                    raise APIError(409, "ASSET_KIND", "A selected asset has the wrong media type.")
                if verify_bytes:
                    self.assets.path(source, verify=True)
                sources[node.asset_id] = source
        if sources:
            issues = bound_timing_issues(revision.manifest, sources)
            if issues:
                raise APIError(422, "INVALID_PLAN", "Saved media cannot fit the planned edit.",
                               details=[issue.to_dict() for issue in issues])

        return sources

    @staticmethod
    def _assess_offline(validation, revision, sources):
        # This boundary is only reachable after compilation against trusted
        # offline_profiles and a verified synthetic execution revision.
        outcome = assess_offline_revision(revision, ENVELOPE, validation=validation, bound_sources=sources)
        if outcome is None:
            raise APIError(409, "PLAN_POLICY_CHANGED", "Prepare a new preview using the current local rules.")
        if outcome["issues"]:
            raise APIError(422, "INVALID_PLAN", "This plan exceeds the local execution envelope.",
                           details=outcome["issues"])
        return outcome

    def preview(self, data):
        # A comparison ceiling can enrich only the existing, categorically refused
        # live request. It cannot authorize a purchase or alter offline admission.
        optional = {"asset_bindings"}
        if isinstance(data, dict) and data.get("mode") == "live":
            optional.add("planning_ceiling_cents")
        fields(data, {"api_version", "mode", "manifest"}, optional)
        if data["mode"] != "offline":
            details = None
            if data["mode"] == "live" and type(data["manifest"]) is dict:
                ceiling = data.get("planning_ceiling_cents")
                if "planning_ceiling_cents" in data and (type(ceiling) is not int or not 0 <= ceiling <= 1_000_000):
                    raise APIError(400, "COMPARISON_CEILING", "Use a nonnegative comparison ceiling of at most 1000000 cents.")
                checked = parse_and_validate_manifest(canonical(data["manifest"]), capabilities=documented_profiles())
                if checked.valid:
                    details = {"assessment": assess(checked, offline=False, envelope=ENVELOPE,
                                                    planning_ceiling_cents=ceiling)}
            raise APIError(409, "LIVE_EXECUTION_DISABLED",
                           "Live V3 generation needs verified account access, a complete quote and release approval.",
                           details=details)
        if type(data["manifest"]) is not dict:
            raise APIError(400, "INVALID_MANIFEST", "A versioned draft manifest is required.")
        payload = canonical(data["manifest"])
        profiles = offline_profiles()
        result = compile_ordinary_execution(payload, capabilities=profiles, scope=self.scope,
                                   mode="offline", asset_bindings=data.get("asset_bindings"),
                                   quiet_joins=self.quiet_join_mix_enabled)
        if not result.valid:
            raise APIError(422, "INVALID_PLAN", "The plan needs correction before local execution.",
                           details=[x.to_dict() for x in result.issues])
        revision = result.revision
        validation = parse_and_validate_manifest(payload, capabilities=profiles)
        sources = self._verify_bound_media(revision, verify_bytes=True)
        assessment = self._assess_offline(validation, revision, sources)
        now, plan_id = int(time.time()), "plan_"+uuid.uuid4().hex
        with self.store.tx() as cx:
            # Bound retained proposals without deleting historical admission evidence.
            if cx.execute("SELECT count(*) FROM v3_api_plans WHERE scope=? AND expires>?",
                          (self.scope_key, now)).fetchone()[0] >= 100:
                raise APIError(429, "PLAN_LIMIT", "Too many active previews. Reuse an existing preview or wait for expiry.")
            if cx.execute("SELECT count(*) FROM v3_api_plans WHERE scope=?", (self.scope_key,)).fetchone()[0] >= 256:
                raise APIError(429, "SAVED_PLAN_LIMIT", "This development workspace reached its saved preview limit.")
            cx.execute("INSERT INTO v3_api_plans VALUES (?,?,?,?,?,?,?)",
                       (plan_id, self.scope_key, policy_pin(REGISTRY_VERSION, ENVELOPE), revision.digest,
                        canonical(revision.to_dict()), now, now+900))
        manifest = revision.manifest
        return {"api_version": API_VERSION, "plan_id": plan_id, "revision_id": revision.revision_id,
                "digest": revision.digest, "expires_at": now+900, "mode": "offline",
                "summary": {"scenes": len(manifest["scenes"]), "shots": len(manifest["shots"]),
                            "duration_frames": manifest["timeline"]["duration_frames"], "fps": 30,
                            "narration_segments": sum(x["kind"] == "narration" for x in manifest["audio"])},
                "nodes": [{"id": n.node_id, "kind": n.kind, "depends_on": list(n.dependencies)} for n in revision.nodes],
                "assessment": assessment,
                "video_output_estimate": assessment["video_output_estimate"],
                "cost": {"provider_calls": 0, "provider_charge_cents": 0,
                         "local_resource_cost": "not_metered", "is_paid_quote": False},
                "holds": ["SYNTHETIC_MEDIA_ONLY", "CREATIVE_QUALITY_UNVERIFIED"],
                "provider_dispatch_authorized": False, "production_qualified": False}

    def _stored_plan(self, cx, plan_id):
        plan = cx.execute("SELECT * FROM v3_api_plans WHERE id=? AND scope=?",
                          (plan_id, self.scope_key)).fetchone()
        if plan is None:
            raise APIError(404, "PLAN_UNAVAILABLE", "The saved plan is unavailable in this workspace.")
        try:
            revision = read_ordinary_revision(json.loads(plan["document"]))
            if revision.digest != plan["revision_digest"] or revision.scope != self.scope:
                raise ValueError()
        except (ValueError, TypeError, KeyError, RecursionError):
            raise APIError(409, "PLAN_INTEGRITY", "The stored plan is unsupported or changed. Restore compatible evidence.") from None
        return plan, revision

    def compare_previews(self, data):
        """Recommend an existing, unadmitted local edit; never change or authorize one."""
        from .plan_admission import COMPARISON_FIXTURE, PlanAdmission

        fields(data, {"api_version", "mode", "ranked_plans", "comparison_cents"})
        entries, cap = data["ranked_plans"], data["comparison_cents"]
        if data["mode"] != "offline":
            raise APIError(409, "LIVE_EXECUTION_DISABLED", "Only offline comparison fixtures are supported.")
        if (type(cap) is not int or not 1 <= cap <= 1_000_000
                or type(entries) is not list or not 1 <= len(entries) <= 4
                or any(type(e) is not dict or e.keys() != {"plan_id", "rank"}
                       or not isinstance(e["plan_id"], str) or not _PLAN.fullmatch(e["plan_id"])
                       or type(e["rank"]) is not int or not 1 <= e["rank"] <= 4 for e in entries)
                or len({e["plan_id"] for e in entries}) != len(entries)):
            raise APIError(400, "COMPARISON_FIELDS", "Rank one to four distinct saved previews and specify a comparison ceiling in cents.")
        candidates = []
        with self.store.tx(False) as cx:
            for e in entries:
                plan, revision = self._stored_plan(cx, e["plan_id"])
                if (plan["registry_revision"] != policy_pin(REGISTRY_VERSION, ENVELOPE)
                        or not plan["created"] <= int(time.time()) < plan["expires"]):
                    raise APIError(409, "COMPARISON_STALE", "Prepare fresh offline previews before comparing.")
                if any(n.request.get("source_revision_id") for n in revision.nodes):
                    raise APIError(409, "COMPARISON_HELD", "Retained sources require a separate verified edit projection.")
                self._assess_offline(None, revision, {})
                candidates.append((plan, revision, e["rank"]))
        try:
            service = PlanAdmission(self.store, COMPARISON_FIXTURE)
            value = service.compare(candidates, cap)
        except Conflict as error:
            raise APIError(409, "COMPARISON_HELD", str(error)) from None
        return {"api_version": API_VERSION, **value}

    def admit(self, data):
        fields(data, {"api_version", "plan_id", "request_id", "confirmed_offline"})
        if data["confirmed_offline"] is not True:
            raise APIError(409, "OFFLINE_CONSENT", "Confirm that this is a local synthetic media run.")
        if (not isinstance(data["plan_id"], str) or not _PLAN.fullmatch(data["plan_id"])
                or not isinstance(data["request_id"], str) or not _REQUEST.fullmatch(data["request_id"])):
            raise APIError(400, "REQUEST_ID", "Use the saved preview and a bounded submission identifier.")
        with self.store.tx(False) as cx:
            plan, revision = self._stored_plan(cx, data["plan_id"])
        previous = self.store.lookup_request(data["request_id"])
        if previous:
            if previous["request_digest"] != revision.digest:
                raise APIError(409, "SUBMISSION_CONFLICT", "This submission identifier belongs to a different plan.")
            return {"api_version": API_VERSION, "id": previous["id"], "replayed": True}
        if int(time.time()) >= plan["expires"]:
            raise APIError(409, "PLAN_EXPIRED", "Preview the plan again before starting a new local run.")
        if quiet_join_mix_enabled(revision) and not self.quiet_join_mix_enabled:
            raise APIError(409, "QUIET_JOIN_PROFILE_DISABLED",
                           "This private offline audio profile is disabled. Preview a fresh plan or re-enable it.")
        # A preview may have been made just before this worker constraint was
        # enforced. Replay above remains historical; block only a new admission.
        try:
            issues = offline_placement_issues(revision.manifest)
        except (KeyError, TypeError, ValueError):
            raise APIError(409, "PLAN_INTEGRITY", "The stored plan is unsupported or changed. Restore compatible evidence.") from None
        if issues:
            raise APIError(422, "INVALID_PLAN", "The plan needs correction before local execution.",
                           details=[issue.to_dict() for issue in issues])
        # Preview pins the registry label outside the execution document. Its
        # draft digest also covers all effective limits and selected capability
        # values (including billing increments), not just their version labels.
        # Re-check both before allocating a fresh slot, never on historical replay.
        matches_policy = False
        # Earlier proposals pinned only the registry: apply every current check
        # before permitting new work, without rewriting historic evidence.
        if plan["registry_revision"] in (REGISTRY_VERSION, policy_pin(REGISTRY_VERSION, ENVELOPE)):
            current = parse_and_validate_manifest(revision.manifest_json, capabilities=offline_profiles())
            matches_policy = current.valid and current.digest == revision.draft_digest
        if not matches_policy:
            raise APIError(409, "PLAN_POLICY_CHANGED",
                           "This saved plan no longer matches the current local planning rules. "
                           "Create a new offline preview before starting a new run.")
        # Older previews did not check measured source windows. The store still
        # verifies scope, hash and size when creating the run; the renderer
        # independently probes the actual bytes. Do not decode media in WSGI.
        sources = self._verify_bound_media(revision, verify_bytes=False)
        self._assess_offline(current, revision, sources)
        if self.admission is None:
            raise APIError(503, "ADMISSION_UNAVAILABLE", "The shared queue authority is unavailable; no run was queued.")
        with self.admission(data["request_id"], revision.digest, new_run=True) as ticket:
            rid = self.store.create(revision, request_id=data["request_id"])
            ticket.confirm(run_id=rid, active=True)
        return {"api_version": API_VERSION, "id": rid, "replayed": False}

    def _saved_revision(self, run_id):
        try:
            return self.store.load_revision(run_id)
        except UnsupportedSavedRevision:
            raise APIError(409, "SAVED_REVISION_UNSUPPORTED",
                           "This app version cannot read the saved execution revision. "
                           "Use a compatible version to inspect or resume the original run.") from None

    def run(self, run_id):
        result = self.store.get_run(run_id)
        if result is None:
            raise APIError(404, "RUN_UNAVAILABLE", "The run is unavailable in this workspace.")
        revision = self._saved_revision(run_id)
        manifest = revision.manifest
        result["scope"] = self.scope.to_dict()
        result["execution_digest"] = revision.digest
        result["storyboard"] = [{"id": shot["id"], "scene_id": shot["scene_id"],
                                 "purpose": shot["purpose"], "events": shot["event_ids"],
                                 "generation_frames": shot["generation"]["duration_frames"]}
                                for shot in manifest["shots"]]
        result["timeline"] = manifest["timeline"]
        result["exports"] = []
        if result["state"] == "review":
            for logical, label in (("_render", "Clean video"), ("_captions", "Captions"), ("_verification", "Technical evidence")):
                asset = self.store.artifact_for_run(run_id, logical)
                if asset:
                    result["exports"].append({"label": label, "revision_id": asset,
                        "url": f"/api/v3/runs/{run_id}/exports/{asset}"})
        return result

    def artifact(self, run_id, revision_id):
        run = self.run(run_id)
        if run["state"] != "review" or not any(x["revision_id"] == revision_id for x in run["exports"]):
            raise APIError(404, "EXPORT_UNAVAILABLE", "A verified export is unavailable in this workspace.")
        asset = self.assets.get(revision_id)
        path = self.assets.path(asset, verify=True)
        types = {"video": ("video/mp4", "video.mp4"), "captions": ("text/vtt; charset=utf-8", "captions.vtt"),
                 "json": ("application/json", "technical-evidence.json")}
        kind, filename = types[asset.kind]
        return Artifact(path, kind, filename, asset.sha256, asset.size_bytes)

    def _review(self, method, *args):
        # This scope was constructed by the authenticated WSGI adapter. Request
        # bodies never supply a reviewer identity, evidence hash or human kind.
        try:
            value = getattr(ReviewService(self.store), method)(*args)
            return {"api_version": API_VERSION, **value}
        except ReviewError as error:
            raise APIError(error.status, error.code, error.message) from None

    def _director(self, method, *args, **kwargs):
        if not self.director_enabled:
            raise APIError(404, "DIRECTOR_DISABLED", "The offline director journal is not enabled in this environment.")
        try:
            return {"api_version": API_VERSION, **getattr(DirectorJournal(self.store), method)(*args, **kwargs)}
        except JournalError as error:
            raise APIError(error.status, error.code, error.message) from None

    def _timing(self, method, *args):
        try:
            return {"api_version": API_VERSION, **getattr(
                TimingService(self.store, admission=self.admission,
                              quiet_join_enabled=self.quiet_join_mix_enabled), method)(*args)}
        except TimingError as error:
            raise APIError(error.status, error.code, error.message, details=error.details) from None

    def _lineage(self, method, *args):
        if not self.director_enabled:
            raise APIError(404, "DIRECTOR_DISABLED", "The offline director review is not enabled in this environment.")
        try:
            return {"api_version": API_VERSION, **getattr(
                DirectorExecution(self.store, admission=self.admission,
                                  quiet_join_enabled=self.quiet_join_mix_enabled), method)(*args)}
        except ConfirmedNonAdmission as error:
            raise APIError(409, "ADMISSION_NOT_COMMITTED", str(error), details=[error.outcome]) from None
        except (LineageError, JournalError, TimingError) as error:
            raise APIError(error.status, error.code, error.message, details=getattr(error, "details", None)) from None

    def get(self, path):
        director_review = re.fullmatch(r"/api/v3/director/jobs/(director_job_[a-f0-9]{32})/review", path)
        if director_review:
            return self._lineage("review", director_review.group(1))
        director_plan = re.fullmatch(r"/api/v3/director/execution-plans/(director_plan_[a-f0-9]{32})", path)
        if director_plan:
            return self._lineage("plan", director_plan.group(1))
        lineage = re.fullmatch(rf"/api/v3/runs/({_RUN})/director-lineage", path)
        if lineage:
            return self._lineage("lineage", lineage.group(1))
        if path == "/api/v3/director/jobs":
            return self._director("history")
        context = re.fullmatch(r"/api/v3/director/contexts/(source_context_[a-f0-9]{32})", path)
        if context:
            return self._director("context", context.group(1))
        director_job = re.fullmatch(r"/api/v3/director/jobs/(director_job_[a-f0-9]{32})(/evidence)?", path)
        if director_job:
            return self._director("view", director_job.group(1), include_evidence=bool(director_job.group(2)))
        if path == "/api/v3/capabilities":
            return public_registry()
        if path == "/api/v3/runs":
            return {"api_version": API_VERSION, "runs": self.store.list_runs(), "mode": "offline"}
        timing_inputs = re.fullmatch(rf"/api/v3/runs/({_RUN})/timing-inputs", path)
        if timing_inputs:
            return self._timing("inputs", timing_inputs.group(1))
        timing_history = re.fullmatch(rf"/api/v3/runs/({_RUN})/timing-plans", path)
        if timing_history:
            return self._timing("history", timing_history.group(1))
        edit_cost = re.fullmatch(r"/api/v3/timing-plans/(timing_plan_[a-f0-9]{32})/cost-projection", path)
        if edit_cost:
            from .request_prices import bound_edit_projection
            # The ordinary timing service initializes a new journal on first
            # access. A cost lookup must not create one in an empty workspace.
            with self.store.tx(False) as cx:
                if not cx.execute("SELECT 1 FROM sqlite_master WHERE name GLOB 'v3_timing_*' LIMIT 1").fetchone():
                    raise APIError(404, "TIMING_PLAN_UNAVAILABLE", "The timing plan is unavailable in this workspace.")
            try:
                return {"api_version": API_VERSION,
                        **bound_edit_projection(TimingService(self.store), edit_cost.group(1))}
            except TimingError as error:
                raise APIError(error.status, error.code, error.message) from None
        timing_plan = re.fullmatch(r"/api/v3/timing-plans/(timing_plan_[a-f0-9]{32})", path)
        if timing_plan:
            return self._timing("get", timing_plan.group(1))
        review = re.fullmatch(rf"/api/v3/runs/({_RUN})/(?:reviews|review-sessions/(review_session_[a-f0-9]{{32}}))", path)
        if review:
            run_id, session_id = review.groups()
            return self._review("session", run_id, session_id) if session_id else self._review("history", run_id)
        match = re.fullmatch(rf"/api/v3/runs/({_RUN})(?:/exports/(asset_[a-f0-9]{{32}}))?", path)
        if match:
            return self.artifact(*match.groups()) if match.group(2) else self.run(match.group(1))
        projection = re.fullmatch(rf"/api/v3/runs/({_RUN})/cost-projection", path)
        if projection:
            from .request_prices import documented_projection
            run_id = projection.group(1)
            if self.store.get_run(run_id) is None:
                raise APIError(404, "RUN_UNAVAILABLE", "The run is unavailable in this workspace.")
            self._saved_revision(run_id)
            return {"api_version": API_VERSION, **documented_projection(self.store, run_id)}
        if path == "/api/v3/spending":
            return {"api_version": API_VERSION, "attempts": BudgetLedger(self.store.legacy, self.scope_key).inspect()}
        raise APIError(404, "NOT_FOUND", "This V3 resource is unavailable.")

    def post(self, path, data):
        director_edit = re.fullmatch(r"/api/v3/director/timing-plans/(timing_plan_[a-f0-9]{32})/admit", path)
        if director_edit:
            fields(data, {"api_version", "request_id", "confirmed_offline"})
            value = self._lineage("admit_edit", director_edit.group(1),
                                  {k: v for k, v in data.items() if k != "api_version"})
            return (200 if value["replayed"] else 201), value
        director_plan = re.fullmatch(r"/api/v3/director/jobs/(director_job_[a-f0-9]{32})/execution-plans", path)
        director_admit = re.fullmatch(r"/api/v3/director/execution-plans/(director_plan_[a-f0-9]{32})/admit", path)
        if director_plan or director_admit:
            fields(data, {"api_version", "request_id", "confirmed_offline"})
            value = self._lineage("prepare" if director_plan else "admit", (director_plan or director_admit).group(1),
                                  {k: v for k, v in data.items() if k != "api_version"})
            return (200 if value["replayed"] else 201), value
        if path == "/api/v3/director/contexts":
            fields(data, {"api_version", "request_id", "sources"}, {"parent_revision_id"})
            value = self._director("create_context", {k: v for k, v in data.items() if k != "api_version"})
            return (200 if value["replayed"] else 201), value
        if path == "/api/v3/director/jobs":
            fields(data, {"api_version", "request_id", "mode", "brief", "source_context_revision_id", "responses"}, {"quote_ceiling_cents"})
            saved = self._director("create_job", {k: v for k, v in data.items() if k != "api_version"})
            value = self._director("execute", saved["job_id"])
            return (200 if saved["replayed"] else 201), {**value, "replayed": saved["replayed"]}
        resume = re.fullmatch(r"/api/v3/director/jobs/(director_job_[a-f0-9]{32})/resume", path)
        if resume:
            fields(data, {"api_version"})
            return 200, self._director("execute", resume.group(1))
        if path == "/api/v3/plans/compare":
            return 200, self.compare_previews(data)
        if path == "/api/v3/plans":
            return 200, self.preview(data)
        if path == "/api/v3/runs":
            return 201, self.admit(data)
        timing = re.fullmatch(rf"/api/v3/runs/({_RUN})/timing-plans", path)
        if timing:
            fields(data, {"api_version", "request_id", "parent_execution_digest", "reason", "video", "silence"})
            value = self._timing("preview", timing.group(1), {k: v for k, v in data.items() if k != "api_version"})
            return (200 if value["replayed"] else 201), value
        timing_admit = re.fullmatch(r"/api/v3/timing-plans/(timing_plan_[a-f0-9]{32})/admit", path)
        if timing_admit:
            fields(data, {"api_version", "request_id", "confirmed_offline"})
            value = self._timing("admit", timing_admit.group(1), {k: v for k, v in data.items() if k != "api_version"})
            return (200 if value["replayed"] else 201), value
        review = re.fullmatch(rf"/api/v3/runs/({_RUN})/review-sessions(?:/(review_session_[a-f0-9]{{32}})/(evidence|submit))?", path)
        if review:
            fields(data, {"api_version"}, {"request_id", "kind", "start_frame", "end_frame", "attestation", "note", "dimensions"})
            run_id, session_id, action = review.groups()
            body = {key: value for key, value in data.items() if key != "api_version"}
            value = (self._review("create_session", run_id, body) if session_id is None
                     else self._review("record_evidence" if action == "evidence" else "submit", run_id, session_id, body))
            return (200 if value["replayed"] else 201), value
        match = re.fullmatch(rf"/api/v3/runs/({_RUN})/(cancel|resume)", path)
        if match:
            fields(data, {"api_version"})
            run_id, action = match.groups()
            self.run(run_id)
            if action == "resume":
                if self.admission is None:
                    raise APIError(503, "ADMISSION_UNAVAILABLE", "The shared queue authority is unavailable.")
                with self.admission("resume_"+run_id, self._saved_revision(run_id).digest,
                                    new_run=False, run_id=run_id) as ticket:
                    self.store.resume(run_id)
                    ticket.confirm(run_id=run_id, active=True)
            else:
                self.store.cancel(run_id)
            return 200, self.run(run_id)
        raise APIError(404, "NOT_FOUND", "This V3 action is unavailable.")
