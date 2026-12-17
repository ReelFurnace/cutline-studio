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


_REPAIR = re.compile(rf"/api/v3/runs/({_RUN})/repair-selection")
_REPAIR_ASSET = re.compile(r"asset_[a-f0-9]{32}")
_REPAIR_SESSION = re.compile(r"review_session_[a-f0-9]{32}")
_REPAIR_SHA = re.compile(r"[0-9a-f]{64}")


class MotionPreviewAPI(V3API):
    def __init__(self, *args, repair_selection_enabled=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.repair_selection_enabled = repair_selection_enabled is True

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

    def get(self, path):
        repair = _REPAIR.fullmatch(path)
        if repair:
            return self._repair_selection(repair.group(1))
        result = super().get(path)
        if path == "/api/v3/capabilities":
            return {**result, "motion_contract": snapshot()}
        return result

    def post(self, path, data):
        repair = _REPAIR.fullmatch(path)
        if repair:
            return 200, self._repair_selection(repair.group(1), data)
        return super().post(path, data)

    def run(self, run_id):
        value = super().run(run_id)
        hold = public_timing_hold(value)
        if hold is not None and self._saved_revision(run_id).compiler_version == CAPTION_COMPILER_VERSION:
            return {**value, "speech_timing_hold": hold}
        return value

    def preview(self, data):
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
