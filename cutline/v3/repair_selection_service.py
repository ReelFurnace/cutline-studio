"""Owner-only repair selection; not an admission, export or quote authority."""
from dataclasses import asdict

from ..db import Conflict
from .continuity import ContinuityError, ContinuityService
from .continuity_repair import ContinuityRepairService
from .continuity_review_projection import HistoricalReviewPin, SelectedRepairReview
from .execution import canonical, digest_json
from .repair_origin import _origin, _prepared, _review_pin
from .repair_selection_journal import (
    EMPTY_SELECTION_VERSION, RepairSelectionKey, _verify_version, prepare_clear, prepare_select,
)
from .repair_selection_store import append, load_head
from .review_service import ReviewError, ReviewService, _principal_id


class RepairSelectionService:
    def __init__(self, store):
        if store.scope.account_id != "owner":
            raise ContinuityError("REPAIR_SELECTION_UNAVAILABLE")
        self.store = store
        self.repair = ContinuityRepairService(ContinuityService(store))

    def _key(self, cx, run_id):
        # One private selection slot per immutable retained run; no request
        # nonce, candidate asset or tab can create another slot for the run.
        run = cx.execute("SELECT revision_id FROM v3_runs WHERE id=?", (run_id,)).fetchone()
        if run is None:
            raise ContinuityError("REPAIR_SELECTION_UNAVAILABLE")
        principal = _principal_id(self.store.scope)
        identity = digest_json({"namespace": "cutline.repair-slot.v1", "scope": self.store.scope.to_dict(),
            "principal": principal, "run_id": run_id, "execution_revision_id": run[0]})
        return RepairSelectionKey(self.store.scope, principal, "repair_edit_" + identity[:32])

    def _resolve(self, cx, key, run_id, repair_revision, session_id):
        origin = _origin(cx, self.store.scope, run_id)
        report = self.repair.read_impact(repair_revision)
        proposed = report["proposed_binding"]["revision_id"]
        lineage = report["proposed_lineage"]
        # A matching manifest and identical export bytes do not prove that
        # this repair belongs to this retained run. Require recorded lineage.
        if (not lineage or lineage["predecessor"]["run_id"] != run_id
                or lineage["predecessor"]["binding"] != report["previous_binding"]
                or report["previous_binding"] != {"revision_id": origin.binding_revision, "sha256": origin.binding_sha256}
                or lineage["predecessor"]["execution_revision_id"] != origin.execution_revision
                or lineage["predecessor"]["execution_digest"] != origin.execution_digest):
            raise ContinuityError("REPAIR_SELECTION_LINEAGE_REQUIRED")
        digest = report["repair_set_digest"]
        lineage_revision = lineage["record"]["revision_id"]
        report = self.repair._verify_impact_locked(repair_revision, expected_digest=digest,
            proposed_binding=proposed, proposed_lineage=lineage_revision)
        review = ReviewService(self.store, initialize=False)
        if review.principal_id != key.principal_id:
            raise ContinuityError("REPAIR_SELECTION_UNAVAILABLE")
        session = review._session(cx, run_id, session_id)
        prior = review._view(cx, session)
        if prior["current_binding"] is not True or prior["review"] is None:
            raise ContinuityError("REPAIR_SELECTION_REVIEW_HOLD")
        binding, decision = prior["binding"], prior["review"]
        if _prepared(cx, run_id).get((proposed, canonical(_review_pin(prior)))) != repair_revision:
            raise ContinuityError("REPAIR_SELECTION_PROPOSAL_REQUIRED")
        predecessor = lineage["predecessor"]
        if (binding["run_id"] != run_id or binding["execution_revision_id"] != predecessor["execution_revision_id"]
                or binding["execution_digest"] != predecessor["execution_digest"]):
            raise ContinuityError("REPAIR_SELECTION_LINEAGE_REQUIRED")
        export = binding["artifacts"]["_render"]
        pin = HistoricalReviewPin(run_id, session_id, decision["id"], digest_json(binding),
            digest_json(decision), export["revision_id"], export["sha256"])
        selected = SelectedRepairReview(repair_revision, digest, proposed, lineage_revision, pin)
        return selected, report

    @staticmethod
    def _view(key, head, *, report=None, held=False):
        selected = None if head is None else head.selected
        return {
            "edit_id": key.edit_id, "version": asdict(EMPTY_SELECTION_VERSION if head is None else head.version),
            "status": ("empty" if head is None else "cleared" if selected is None
                       else "held" if held else "selected"),
            "selection": asdict(selected) if selected is not None else None,
            "impact": None if report is None else {
                "affected_shots": report["affected_shots"], "unchanged_shots": report["unchanged_shots"],
                "export_reassessment_required": report["export_reassessment_required"]},
            "current_creative_status": "inconclusive",
            "quality_accepted": False, "provider_dispatch_authorized": False, "production_qualified": False,
        }

    def read(self, run_id):
        # Same order as reference review; no nested transaction or lock.
        with self.repair.continuity._review_lock(), self.store.tx(False, share_reads=True, timeout=.25) as cx:
            key = self._key(cx, run_id)
            head = load_head(cx, key, run_id)
            if head is None or head.selected is None:
                return self._view(key, head)
            try:
                actual, report = self._resolve(cx, key, run_id, head.selected.repair_revision,
                                               head.selected.previous.session_id)
                if actual != head.selected:
                    return self._view(key, head, held=True)
            except (ContinuityError, ReviewError, Conflict, ValueError, TypeError, KeyError):
                return self._view(key, head, held=True)
            return self._view(key, head, report=report)

    def change(self, run_id, *, expected, repair_revision=None, session_id=None):
        _verify_version(expected)
        with self.repair.continuity._review_lock(), self.store.tx(share_reads=True, timeout=.25) as cx:
            key = self._key(cx, run_id)
            head = load_head(cx, key, run_id)
            if expected != (EMPTY_SELECTION_VERSION if head is None else head.version):
                raise ContinuityError("REPAIR_SELECTION_STALE")
            if repair_revision is None and session_id is None:
                event = prepare_clear(key, head=head, expected=expected)
                report = None
            else:
                selected, report = self._resolve(cx, key, run_id, repair_revision, session_id)
                event = prepare_select(key, head=head, expected=expected, selected=selected)
            append(cx, key, run_id, head, event)
            return self._view(key, event, report=report)
