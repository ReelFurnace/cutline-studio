"""Scoped Studio projections without changing the historical API.

The wrapper keeps the earlier API and offline Director assessment byte-pinned.
It adds bounded capability, live-refusal and retained caption timing reads,
not a new route or admission action.
"""
from .api import APIError, V3API
from .caption_hold import public_timing_hold
from .motion_capabilities import (
    PROFILE_ID, REVISION, offline_rejection, prompt_rejection, snapshot, source_seconds,
)
from .speech import CAPTION_COMPILER_VERSION


class MotionPreviewAPI(V3API):
    def get(self, path):
        result = super().get(path)
        if path == "/api/v3/capabilities":
            return {**result, "motion_contract": snapshot()}
        return result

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
