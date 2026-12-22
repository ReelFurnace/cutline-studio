"""Scoped Studio projections without changing the historical API.

The wrapper keeps the earlier API and offline Director assessment byte-pinned.
It adds bounded capability, live-refusal and retained caption timing reads,
plus the opt-in owner-only offline repair-selection route.
"""
import re
import sqlite3

from ..db import Conflict
from .api import APIError, API_VERSION, V3API, _RUN, fields
from .caption_hold import public_timing_hold
from .motion_capabilities import (
    PROFILE_ID, REVISION, offline_rejection, prompt_rejection, snapshot, source_seconds,
)
from .speech import CAPTION_COMPILER_VERSION


_QUIET_JOIN_REVISION = re.compile(rf"/api/v3/runs/({_RUN})/quiet-join-revision")
_DIRECTOR_REVIEW = re.compile(r"/api/v3/director/jobs/(director_job_[a-f0-9]{32})/review")
_REVIEW_START = re.compile(rf"/api/v3/runs/({_RUN})/review-sessions")
_DECLARED_REVIEW = re.compile(rf"/api/v3/runs/({_RUN})/review-sessions/(review_session_[a-f0-9]{{32}})")
_FACTUAL_OBSERVATIONS = re.compile(_DECLARED_REVIEW.pattern + "/factual-observations")
_FACTUAL_OBSERVATION_RECEIPT = re.compile(_FACTUAL_OBSERVATIONS.pattern + r"/([A-Za-z0-9_-]{1,128})")
_EXPORT_TECHNICAL_STATUS = re.compile(rf"/api/v3/runs/({_RUN})/export-technical-status")
_OFFLINE_RECOVERY = re.compile(rf"/api/v3/runs/({_RUN})/offline-recovery")
_LOCAL_RENDER_RECOVERY = re.compile(rf"/api/v3/runs/({_RUN})/(offline-render-recovery-intent|offline-render-recovery-commands)(?:/(rr_[a-f0-9]{{32}}))?")
_REPAIR_QUOTE_BASIS = re.compile(rf"/api/v3/runs/({_RUN})/repair-quote-basis")
_REPAIR = re.compile(rf"/api/v3/runs/({_RUN})/repair-selection")
_REPAIR_ASSET = re.compile(r"asset_[a-f0-9]{32}")
_REPAIR_SESSION = re.compile(r"review_session_[a-f0-9]{32}")
_REPAIR_SHA = re.compile(r"[0-9a-f]{64}")
_BOUND_ADMIT = re.compile(r"/api/v3/continuity-bindings/(asset_[a-f0-9]{32})/admit")
_WORKBENCH_CAPABILITY = "/api/v3/repair-workbench"
_WORKBENCH = re.compile(rf"/api/v3/runs/({_RUN})/repair-workbench")
_WORKBENCH_IMPORT = "/api/v3/repair-workbench/bindings"
_REPAIR_PREPARE = re.compile(rf"/api/v3/runs/({_RUN})/repair-proposals")
_REPAIR_REHEARSAL = re.compile(rf"/api/v3/runs/({_RUN})/repair-quote-rehearsal(?:/(prepare|acknowledge))?")


def _director_import_preflight(readback):
    """Describe only the scope-checked, local Director import contract."""
    from .registry import offline_profiles
    profile = offline_profiles().get("fixture-video")
    local_profile = None
    if (profile is not None and (profile.profile_id, profile.revision, profile.provider, profile.model) ==
            ("fixture-video", "offline-motion-1", "fixture", "moving-test-pattern")
            and profile.sizes == ((720, 1280),)
            and tuple(mode.mode for mode in profile.modes) == ("text_to_video",)):
        local_profile = {"kind": "local_synthetic_portrait", "profile_id": profile.profile_id,
                         "revision": profile.revision, "provider": profile.provider, "model": profile.model,
                         "width": 720, "height": 1280}
    unavailable = {"state": "unavailable", "cents": None}
    if readback.get("provider_dispatch_authorized") is not False:
        return None  # No offline eligibility or cost assertions for an unexpected response.
    return {"schema_version": "cutline.director-preflight.v1",
            "profile": local_profile, "paid_estimate": unavailable,
            "authorized_exposure": {"state": "not_authorized", "maximum_cents": None},
            "provider_dispatch_authorized": False}


class MotionPreviewAPI(V3API):
    def __init__(self, *args, repair_selection_enabled=False, long_silent_enabled=False,
                 private_native_readback=None, export_technical_status_enabled=False,
                 repair_quote_rehearsal_epoch=None, offline_normalization=None, quiet_join_mix_enabled=False,
                 offline_recovery_enabled=False, offline_recovery_guard=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.quiet_join_mix_enabled = quiet_join_mix_enabled is True and self.scope.account_id == "owner"
        self.repair_selection_enabled = repair_selection_enabled is True
        self.repair_quote_rehearsal_epoch = (repair_quote_rehearsal_epoch if type(repair_quote_rehearsal_epoch) is str
            and _REPAIR_SHA.fullmatch(repair_quote_rehearsal_epoch) and self.repair_selection_enabled
            and self.scope.account_id == "owner" else None)
        self.long_silent_enabled = long_silent_enabled is True and self.scope.account_id == "owner"
        self.store._long_silent_resume = self.long_silent_enabled
        self.private_native_readback = private_native_readback if self.scope.to_dict() == {
            "account_id": "owner", "workspace_id": "default"} else None
        self.offline_normalization = offline_normalization if self.scope.to_dict() == {
            "account_id": "owner", "workspace_id": "default"} else None
        self.export_technical_status_enabled = export_technical_status_enabled is True and self.scope.account_id == "owner"
        self.offline_recovery_enabled = offline_recovery_enabled is True and self.scope.account_id == "owner"
        self.offline_recovery_guard = offline_recovery_guard if self.offline_recovery_enabled else None

    def _offline_recovery(self, run_id):
        def unavailable():
            return APIError(404, "OFFLINE_RECOVERY_UNAVAILABLE", "Offline recovery status is unavailable.")

        if not self.offline_recovery_enabled:
            raise unavailable()
        # Only this resource opts in. Ordinary run/store reads still use the
        # historical envelope, even in the same private workspace.
        with self.store.tx(False, share_reads=True):
            run = self.store.get_run(run_id, include_offline_recovery=True)
            if run is None or "recovery" not in run:
                raise unavailable()
            revision = self._saved_revision(run_id)
            if (run["id"] != run_id or run["revision_id"] != revision.revision_id
                    or revision.revision_id != "execution_" + revision.digest or revision.scope != self.scope):
                raise unavailable()
            return {"api_version": API_VERSION, "scope": self.scope.to_dict(), "run_id": run_id,
                    "revision_id": revision.revision_id, "execution_digest": revision.digest,
                    "state": run["state"], "recovery": run["recovery"]}

    def _repair_selection(self, run_id, data=None):
        if not self.repair_selection_enabled or self.scope.account_id != "owner":
            raise APIError(404, "REPAIR_SELECTION_UNAVAILABLE", "Offline repair selection is unavailable.")
        # Late imports preserve the pinned V3API and avoid circular import.
        from .continuity import ContinuityError
        from .repair_selection_journal import RepairSelectionVersion
        from .repair_selection_service import RepairSelectionService
        from .repair_selection_store import MAX_EVENTS
        from .review_service import ReviewError

        parameters = None
        if data is not None:
            fields(data, {"api_version", "action", "expected_version"}, {"repair_revision", "session_id"})
            action = data["action"]
            keys = {"repair_revision", "session_id"}
            selected = {k: data[k] for k in keys & data.keys()}
            if ((action == "clear" and selected) or (action == "select" and
                    (selected.keys() != keys or type(selected["repair_revision"]) is not str
                     or not _REPAIR_ASSET.fullmatch(selected["repair_revision"])
                     or type(selected["session_id"]) is not str
                     or not _REPAIR_SESSION.fullmatch(selected["session_id"])))
                    or action not in ("select", "clear")):
                raise APIError(400, "REQUEST_FIELDS", "Choose an exact saved repair and review, or clear the selection.")
            version = data["expected_version"]
            if (type(version) is not dict or version.keys() != {"generation", "event_sha256"}
                    or type(version["generation"]) is not int or not 0 <= version["generation"] <= MAX_EVENTS
                    or (version["event_sha256"] is not None if version["generation"] == 0 else
                        type(version["event_sha256"]) is not str or not _REPAIR_SHA.fullmatch(version["event_sha256"]))):
                raise APIError(400, "REQUEST_FIELDS", "Use the exact repair selection version returned by Studio.")
            parameters = {"expected": RepairSelectionVersion(**version), **selected}
        try:
            service = RepairSelectionService(self.store)
            value = service.read(run_id) if parameters is None else service.change(run_id, **parameters)
            return {"api_version": API_VERSION, **value}
        except (ContinuityError, ReviewError) as error:
            if error.code in {"REPAIR_SELECTION_UNAVAILABLE", "REVIEW_UNAVAILABLE", "CONTINUITY_RECORD_UNAVAILABLE"}:
                raise APIError(404, "REPAIR_SELECTION_UNAVAILABLE", "The saved repair or review is unavailable in this workspace.") from None
            if error.code == "REPAIR_SELECTION_STALE":
                raise APIError(409, error.code, "Selection changed. Reload its saved version before trying again.") from None
            if error.code == "REPAIR_SELECTION_LIMIT":
                raise APIError(409, error.code, "This saved repair selection reached its history limit.") from None
            raise APIError(409, "REPAIR_SELECTION_HELD", "The saved repair, review or its authority could not be verified.") from None
        except (ValueError, TypeError, KeyError, Conflict):
            raise APIError(409, "REPAIR_SELECTION_HELD", "The saved repair evidence is unavailable or unsupported.") from None
        except sqlite3.Error:
            raise APIError(503, "REPAIR_SELECTION_STORAGE_UNAVAILABLE", "Repair storage is unavailable. Reload before retrying.") from None

    def _workbench(self, run=None, data=None):
        if not self.repair_selection_enabled or self.scope.account_id != "owner":
            raise APIError(404, "REPAIR_SELECTION_UNAVAILABLE", "Offline repair authoring is unavailable.")
        from .continuity import ContinuityError
        from .repair_workbench import RepairWorkbench
        from .review_service import ReviewError
        try:
            workbench = RepairWorkbench(self)
            if data is None:
                return workbench.read(run)
            if run is None:
                fields(data, {"api_version", "manifest", "entities", "confirmed_offline"})
                return workbench.baseline(data["manifest"], data["entities"], confirmed_offline=data["confirmed_offline"])
            fields(data, {"api_version", "shot_id", "prompt", "session_id"})
            if type(data["session_id"]) is not str or not _REPAIR_SESSION.fullmatch(data["session_id"]):
                raise APIError(400, "REQUEST_FIELDS", "Use the exact submitted saved review session.")
            return workbench.edit(run, data["session_id"], data["shot_id"], data["prompt"])
        except (ContinuityError, ReviewError, Conflict, ValueError, KeyError, TypeError):
            raise APIError(409, "REPAIR_WORKBENCH_HELD", "Offline authoring needs eligible saved evidence and a valid text-only draft.") from None
        except (sqlite3.Error, OSError):
            raise APIError(503, "REPAIR_SELECTION_STORAGE_UNAVAILABLE", "Repair storage is unavailable. Reload before retrying.") from None

    def _repair_rehearsal(self, run_id, action=None, data=None):
        if self.repair_quote_rehearsal_epoch is None:
            raise APIError(404, "REPAIR_REHEARSAL_UNAVAILABLE", "The offline repair rehearsal is unavailable.")
        from .continuity import ContinuityError
        from .repair_quote_rehearsal import RepairQuoteRehearsal
        from .repair_selection_journal import RepairSelectionVersion
        from .review_service import ReviewError

        if action == "prepare":
            fields(data, {"api_version", "request_id", "expected_version", "basis_sha256"})
            version = data["expected_version"]
            if type(version) is not dict or version.keys() != {"generation", "event_sha256"}:
                raise APIError(400, "REQUEST_FIELDS", "Use the exact saved selection and quote basis.")
        if action == "acknowledge":
            fields(data, {"api_version", "receipt_id", "receipt_sha256", "synthetic_work_units",
                          "acknowledgement", "confirmed"})
        if action is not None and data["api_version"] != API_VERSION:
            raise APIError(400, "REQUEST_FIELDS", "Use this Studio's current rehearsal API version.")
        try:
            service = RepairQuoteRehearsal(self.store, startup_epoch=self.repair_quote_rehearsal_epoch)
            if action is None:
                value = service.read(run_id)
            elif action == "prepare":
                value = service.prepare(run_id, request_id=data["request_id"],
                    expected_version=RepairSelectionVersion(**version), basis_sha256=data["basis_sha256"])
            else:
                value = service.acknowledge(run_id, **{key: item for key, item in data.items() if key != "api_version"})
            return {"api_version": API_VERSION, **value}
        except (ContinuityError, ReviewError, Conflict, ValueError, KeyError, TypeError) as error:
            code = getattr(error, "code", None)
            if code in {"REPAIR_SELECTION_UNAVAILABLE", "REVIEW_UNAVAILABLE", "CONTINUITY_RECORD_UNAVAILABLE"}:
                raise APIError(404, "REPAIR_REHEARSAL_UNAVAILABLE", "The offline repair rehearsal is unavailable.") from None
            if code in {"REPAIR_REHEARSAL_STALE", "REPAIR_QUOTE_BASIS_STALE", "REPAIR_SELECTION_REQUIRED"}:
                raise APIError(409, "REPAIR_REHEARSAL_STALE",
                    "The test receipt is no longer current. Recheck this exact selected repair.") from None
            raise APIError(409, "REPAIR_REHEARSAL_HELD", "This synthetic record or its exact saved inputs cannot be checked.") from None
        except (sqlite3.Error, OSError):
            raise APIError(503, "REPAIR_SELECTION_STORAGE_UNAVAILABLE", "Repair storage is unavailable. Reload before retrying.") from None

    def get(self, path):
        receipt = _FACTUAL_OBSERVATION_RECEIPT.fullmatch(path)
        factual = _FACTUAL_OBSERVATIONS.fullmatch(path)
        if factual or receipt:
            if not (self.director_enabled and self.export_technical_status_enabled
                    and self.scope.account_id == "owner"):
                raise APIError(404, "FACTUAL_OBSERVATIONS_UNAVAILABLE", "Claim observations are not available here.")
            from .claim_observations import session_panel, unavailable
            from .review_service import ReviewError, ReviewService
            try:
                with self.store.tx(False, share_reads=True) as cx:
                    cx.execute("PRAGMA query_only=ON")
                    if not cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                      "AND name='v3_review_schema'").fetchone():
                        raise unavailable()
                    reader = ReviewService(self.store, initialize=False)
                    run, session = (receipt or factual).groups()[:2]
                    return {"api_version": API_VERSION,
                            **session_panel(reader, cx, run, session, strict=True,
                                            request_id=receipt.group(3) if receipt else None)}
            except ReviewError as error:
                raise APIError(error.status, error.code, error.message) from None
            except (Conflict, sqlite3.Error, OSError):
                raise APIError(409, "FACTUAL_OBSERVATIONS_HELD", "The saved claim observation could not be checked.") from None
        declared_review = _DECLARED_REVIEW.fullmatch(path)
        if declared_review and self.director_enabled:
            from .review_service import ReviewError, ReviewService
            try:
                with self.store.tx(False, share_reads=True) as cx:
                    if cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                  "AND name='v3_review_schema'").fetchone():
                        cx.execute("PRAGMA query_only=ON")
                        reader = ReviewService(self.store, initialize=False)
                        if self.export_technical_status_enabled and self.scope.account_id == "owner":
                            from .claim_observations import session_panel
                            return {"api_version": API_VERSION,
                                    **session_panel(reader, cx, *declared_review.groups())}
                        return {"api_version": API_VERSION,
                                **reader.session_with_declared_context(cx, *declared_review.groups())}
            except ReviewError as error:
                raise APIError(error.status, error.code, error.message) from None
            # An absent Review schema takes the historical GET path below.
            # Optional enrichment does not create any Review/Director history.
        if path == "/api/v3/director/create-brief-handoff":
            # Reuse the installed, stricter private offline owner workbench
            # boundary; Studio already bound current authentication and scope.
            if not self.director_enabled or not self.export_technical_status_enabled:
                raise APIError(404, "DIRECTOR_HANDOFF_UNAVAILABLE", "Private offline brief handoff is unavailable.")
            return {"version": 1, "eligible": True, **self.scope.to_dict()}
        if path.startswith("/api/v3/offline-narration-normalization"):
            from .offline_normalization_review import OfflineNormalizationReview, unavailable
            if type(self.offline_normalization) is not OfflineNormalizationReview:
                raise unavailable()
            return self.offline_normalization.read(path)
        if path.startswith("/api/v3/private-native-export"):
            from .private_native_readback import PrivateNativeReadback, available_path, unavailable
            if type(self.private_native_readback) is not PrivateNativeReadback or not available_path(path):
                raise unavailable()
            return self.private_native_readback.read(path)
        technical = _EXPORT_TECHNICAL_STATUS.fullmatch(path)
        if technical:
            from .export_technical_status import current_status, unavailable
            if not self.export_technical_status_enabled:
                raise unavailable()
            return current_status(self, technical.group(1))
        local = _LOCAL_RENDER_RECOVERY.fullmatch(path)
        if local:
            from .offline_recovery_commands import OfflineRenderRecovery, unavailable
            run_id, route, request_id = local.groups()
            if route == "offline-render-recovery-intent" and request_id is None:
                return OfflineRenderRecovery(self).intent(run_id)
            if route == "offline-render-recovery-commands" and request_id is not None:
                return OfflineRenderRecovery(self).outcome(run_id, request_id)
            raise unavailable()
        recovery = _OFFLINE_RECOVERY.fullmatch(path)
        if recovery:
            return self._offline_recovery(recovery.group(1))
        rehearsal = _REPAIR_REHEARSAL.fullmatch(path)
        if rehearsal and rehearsal.group(2) is None:
            return self._repair_rehearsal(rehearsal.group(1))
        quote_basis = _REPAIR_QUOTE_BASIS.fullmatch(path)
        if quote_basis:
            if not self.repair_selection_enabled or self.scope.account_id != "owner":
                raise APIError(404, "REPAIR_SELECTION_UNAVAILABLE", "Offline repair quote evidence is unavailable.")
            from .continuity import ContinuityError
            from .repair_quote_basis import RepairQuoteReader
            from .review_service import ReviewError
            try:
                basis = RepairQuoteReader(self.store).read(quote_basis.group(1))
                return {"api_version": API_VERSION, **basis.public()}
            except (ContinuityError, ReviewError, Conflict, ValueError, KeyError, TypeError):
                raise APIError(409, "REPAIR_QUOTE_BASIS_HELD", "No current, verified repair quote basis is available.") from None
            except (sqlite3.Error, OSError):
                raise APIError(503, "REPAIR_SELECTION_STORAGE_UNAVAILABLE", "Repair storage is unavailable. Reload before retrying.") from None
        if path == _WORKBENCH_CAPABILITY:
            if not self.repair_selection_enabled or self.scope.account_id != "owner":
                raise APIError(404, "REPAIR_SELECTION_UNAVAILABLE", "Offline repair authoring is unavailable.")
            result = {"api_version": API_VERSION, "enabled": True, "provider_dispatch_authorized": False}
            if self.repair_quote_rehearsal_epoch is not None:
                result["quote_rehearsal"] = True
            return result
        workbench = _WORKBENCH.fullmatch(path)
        if workbench:
            return self._workbench(run=workbench.group(1))
        repair = _REPAIR.fullmatch(path)
        if repair:
            return self._repair_selection(repair.group(1))
        result = super().get(path)
        # Match the existing private Create→Director handoff eligibility.
        # Integration supplies this trusted Review opt-in only for an owner
        # in a private, offline, nonlive installation. Neither URL nor client
        # metadata can opt in. Keep ineligible responses byte-identical.
        director_preflight = (self.scope.account_id == "owner" and self.director_enabled is True
                              and self.export_technical_status_enabled is True)
        if path == "/api/v3/director/jobs" and director_preflight:
            return {**result, "planning_preflight": _director_import_preflight(result)}
        director = _DIRECTOR_REVIEW.fullmatch(path)
        if director:
            # The original scoped route above owns access and review admission.
            # Read only the immutable input through the journal's verified job
            # loader; do not alter the byte-pinned historical review projection.
            from .director_journal import DirectorJournal, JournalError
            try:
                journal = DirectorJournal(self.store, initialize=False)
                with journal._tx(False) as cx:
                    job, _ = journal._job(cx, director.group(1))
            except JournalError as error:
                raise APIError(error.status, error.code, error.message) from None
            except (sqlite3.Error, OSError):
                raise APIError(503, "DIRECTOR_REVIEW_INPUT_UNAVAILABLE", "The saved planning input could not be read.") from None
            if (job["scope"] != result["scope"] or job["job_id"] != result["job_id"]
                    or job["input"]["source_context_revision_id"] != result["source_context_revision_id"]):
                raise APIError(409, "DIRECTOR_REVIEW_INPUT_HELD", "The saved review no longer matches the planning input.")
            data = {**result, "planning_quote_constraint_cents": job["input"].get("quote_ceiling_cents")}
            if director_preflight:
                data["planning_preflight"] = _director_import_preflight(result)
            return data
        if path == "/api/v3/capabilities":
            if self.long_silent_enabled:
                from .long_silent_admission import describe
                return {**result, "motion_contract": snapshot(), "long_silent_render": describe()}
            return {**result, "motion_contract": snapshot()}
        return result

    def post(self, path, data):
        factual = _FACTUAL_OBSERVATIONS.fullmatch(path)
        if factual:
            if not (self.director_enabled and self.export_technical_status_enabled
                    and self.scope.account_id == "owner"):
                raise APIError(404, "FACTUAL_OBSERVATIONS_UNAVAILABLE", "Claim observations are not available here.")
            from .claim_observations import attach, unavailable
            from .review_service import ReviewError, ReviewService
            fields(data, {"api_version", "request_id", "basis", "claim", "channel", "evidence_id",
                          "start_frame", "end_frame", "confirmed"})
            try:
                with self.store.tx(True, share_reads=True) as cx:
                    if not cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                      "AND name='v3_review_schema'").fetchone():
                        raise unavailable()
                    reader = ReviewService(self.store, initialize=False)
                    value, replayed = attach(reader, cx, *factual.groups(),
                                             {k: v for k, v in data.items() if k != "api_version"})
                    return (200 if replayed else 201), {"api_version": API_VERSION, **value}
            except ReviewError as error:
                raise APIError(error.status, error.code, error.message) from None
            except (Conflict, sqlite3.Error, OSError):
                raise APIError(409, "FACTUAL_OBSERVATIONS_HELD", "The saved claim observation could not be checked.") from None
        local = _LOCAL_RENDER_RECOVERY.fullmatch(path)
        if local:
            from .offline_recovery_commands import OfflineRenderRecovery, unavailable
            run_id, route, request_id = local.groups()
            if route != "offline-render-recovery-commands" or request_id is not None:
                raise unavailable()
            return OfflineRenderRecovery(self).submit(run_id, data)
        if path == "/api/v3/director/duration-proposal":
            if not (self.scope.account_id == "owner" and self.director_enabled is True
                    and self.export_technical_status_enabled is True
                    and _director_import_preflight({"provider_dispatch_authorized": False})["profile"]):
                raise APIError(404, "DURATION_PROPOSAL_UNAVAILABLE", "Private offline duration preview is unavailable.")
            # The same trusted startup+scope enrollment as #338. This
            # evaluator writes no project data. Stock WSGI may initialize
            # SQLite before dispatch; it is not a strict cold read-only host.
            from .director_duration_proposal import preview
            return 200, preview(self.scope, data)
        quiet_join = _QUIET_JOIN_REVISION.fullmatch(path)
        if quiet_join:
            if not self.quiet_join_mix_enabled:
                raise APIError(404, "QUIET_JOIN_UNAVAILABLE", "This private offline audio action is unavailable.")
            fields(data, {"api_version", "parent_execution_digest", "confirmed_offline"})
            expected = data["parent_execution_digest"]
            if not isinstance(expected, str) or not _REPAIR_SHA.fullmatch(expected):
                raise APIError(400, "REQUEST_FIELDS", "Use the exact saved video execution digest.")
            if data["confirmed_offline"] is not True:
                raise APIError(409, "OFFLINE_CONSENT", "Confirm a separate offline render using the same saved sources.")
            from .quiet_join_review import queue_quiet_join_revision
            result = queue_quiet_join_revision(self, quiet_join.group(1), expected)
            return (200 if result["replayed"] else 201), result
        if path.startswith("/api/v3/offline-narration-normalization"):
            from .offline_normalization_review import OfflineNormalizationReview, URL, unavailable
            if path != URL or type(self.offline_normalization) is not OfflineNormalizationReview:
                raise unavailable()
            return self.offline_normalization.start(data)
        rehearsal = _REPAIR_REHEARSAL.fullmatch(path)
        if rehearsal and rehearsal.group(2) is not None:
            value = self._repair_rehearsal(*rehearsal.groups(), data=data)
            return (200 if value["replayed"] else 201), value
        if not self.long_silent_enabled:
            resume = re.fullmatch(rf"/api/v3/runs/({_RUN})/resume", path)
            if resume:
                try:
                    with self.store.tx(False) as cx:
                        self.store._require_long_silent_resume(cx, resume.group(1))
                except Conflict:
                    raise APIError(409, "LONG_SILENT_WORKER_UNAVAILABLE",
                        "The compatible private offline long-render worker is not enabled.") from None
        workbench = _WORKBENCH.fullmatch(path)
        if path == _WORKBENCH_IMPORT or workbench:
            value = self._workbench(run=workbench.group(1) if workbench else None, data=data)
            return (200 if value["replayed"] else 201), value
        repair = _REPAIR.fullmatch(path)
        if repair:
            return 200, self._repair_selection(repair.group(1), data)
        admit, prepare = _BOUND_ADMIT.fullmatch(path), _REPAIR_PREPARE.fullmatch(path)
        if admit or prepare:
            if not self.repair_selection_enabled or self.scope.account_id != "owner":
                raise APIError(404, "REPAIR_SELECTION_UNAVAILABLE", "Offline repair selection is unavailable.")
            from .continuity import ContinuityError
            from .repair_origin import BoundRepairProducer
            from .review_service import ReviewError
            try:
                if admit:
                    fields(data, {"api_version", "request_id", "confirmed_offline"})
                    value = BoundRepairProducer(self).admit(admit.group(1), request_id=data["request_id"],
                                                            confirmed_offline=data["confirmed_offline"])
                    return (200 if value["replayed"] else 201), value
                fields(data, {"api_version", "session_id", "proposed_binding"})
                if (type(data["session_id"]) is not str or not _REPAIR_SESSION.fullmatch(data["session_id"])
                        or type(data["proposed_binding"]) is not str
                        or not _REPAIR_ASSET.fullmatch(data["proposed_binding"])):
                    raise APIError(400, "REQUEST_FIELDS", "Select a saved proposed binding and submitted review.")
                value = BoundRepairProducer(self).prepare(prepare.group(1),
                    session_id=data["session_id"], proposed_binding=data["proposed_binding"])
                return (200 if value["replayed"] else 201), value
            except (ContinuityError, ReviewError, Conflict, ValueError, KeyError, TypeError):
                raise APIError(409, "REPAIR_ORIGIN_HELD", "The original binding, saved review, or proposed evidence is unavailable.") from None
            except sqlite3.Error:
                raise APIError(503, "REPAIR_SELECTION_STORAGE_UNAVAILABLE", "Repair storage is unavailable. Reload before retrying.") from None
        status, value = super().post(path, data)
        if _REVIEW_START.fullmatch(path) and self.director_enabled and self.export_technical_status_enabled:
            # This optional scoped read capability does not change the saved v1 session.
            return status, {**value, "factual_observations_readback": True}
        return status, value

    def run(self, run_id):
        value = super().run(run_id)
        hold = public_timing_hold(value)
        if hold is not None and self._saved_revision(run_id).compiler_version == CAPTION_COMPILER_VERSION:
            return {**value, "speech_timing_hold": hold}
        if self.quiet_join_mix_enabled and value["state"] == "review":
            from .quiet_join_review import eligible
            if eligible(self._saved_revision(run_id)):
                value["can_try_quiet_join_revision"] = True
        return value

    def admit(self, data):
        from . import long_silent_admission
        plan = long_silent_admission.candidate(self, data)
        if plan is not None:
            return long_silent_admission.admit(self, data, plan)
        return super().admit(data)

    def preview(self, data):
        from .long_silent_execution import requests_long_silent
        if type(data) is dict and data.get("mode") == "offline" and requests_long_silent(data.get("manifest")):
            from . import long_silent_admission
            return long_silent_admission.preview(self, data)
        try:
            return super().preview(data)
        except APIError as error:
            if error.code != "LIVE_EXECUTION_DISABLED" or not isinstance(data, dict) or data.get("mode") != "live":
                raise
            manifest = data.get("manifest")
            if not isinstance(manifest, dict) or not isinstance(manifest.get("shots"), list):
                raise
            issues = []
            # The authenticated route already applies a request byte limit. Do
            # not copy user text, field values, claimed assets or identifiers.
            for index, shot in enumerate(manifest["shots"][:96]):
                if not isinstance(shot, dict) or not isinstance(shot.get("generation"), dict):
                    continue
                gen = shot["generation"]
                if gen.get("capability_id") != PROFILE_ID:
                    continue
                refs = gen.get("reference_asset_ids")
                finding = offline_rejection(mode=gen.get("mode"),
                    duration_seconds=source_seconds(gen.get("duration_frames")),
                    width=gen.get("width"), height=gen.get("height"),
                    references=len(refs) if isinstance(refs, list) else None) or prompt_rejection(shot.get("prompt"))
                if finding:
                    issues.append({"code": finding.code, "path": f"$.shots[{index}].generation",
                                   "message": finding.message, "action": finding.action, "item_id": None})
            details = error.details or {}
            if issues:
                # A known output rate cannot quote an operation the adapter
                # rejects. Remove the inherited assessment altogether.
                details = {"motion_issues": issues}
            raise APIError(error.status, error.code, error.message,
                           details={**details, "motion_contract_revision": REVISION,
                                    "provider_dispatch_authorized": False}) from None
