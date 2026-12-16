"""Read-only repair evidence for a server-selected historical review.

This internal contract is not a route or a persisted "current review" pointer.
Never construct its context from a request, a client-supplied review view, or
the repair record's earlier frame-source run. Selection authority remains with
the caller. The projection records no decision, quote, or execution approval.
"""
from dataclasses import dataclass, field
from typing import Literal

from .continuity import ContinuityError
from .continuity_repair import ContinuityRepairService
from .execution import digest_json
from .review_service import ReviewError, ReviewService


@dataclass(frozen=True)
class HistoricalReviewPin:
    run_id: str
    session_id: str
    decision_id: str
    binding_sha256: str
    decision_sha256: str
    export_revision_id: str
    export_sha256: str


@dataclass(frozen=True)
class SelectedRepairReview:
    """Exact current repair and historical review IDs selected by trusted code."""
    repair_revision: str
    repair_set_digest: str
    proposed_binding_revision: str
    proposed_lineage_revision: str | None
    previous: HistoricalReviewPin


@dataclass(frozen=True)
class RepairReviewProjection:
    status: Literal["reassessment_required", "no_continuity_change_detected"]
    repair_set_digest: str
    historical: HistoricalReviewPin
    historical_creative_status: str
    affected_shots: tuple[str, ...]
    current_creative_status: Literal["inconclusive"] = field(default="inconclusive", init=False)
    quality_accepted: Literal[False] = field(default=False, init=False)
    provider_dispatch_authorized: Literal[False] = field(default=False, init=False)


def project_repair_review(repair: ContinuityRepairService, review: ReviewService, *,
                          selected: SelectedRepairReview) -> RepairReviewProjection:
    """Return scoped snapshot evidence only; any missing or stale input holds."""
    if (type(repair) is not ContinuityRepairService or type(review) is not ReviewService
            or repair.store is not review.store or type(selected) is not SelectedRepairReview
            or type(selected.previous) is not HistoricalReviewPin):
        raise ContinuityError("TRUSTED_SCOPE_REQUIRED")

    def verify():
        return repair.verify_impact(selected.repair_revision, expected_digest=selected.repair_set_digest,
            proposed_binding=selected.proposed_binding_revision,
            proposed_lineage=selected.proposed_lineage_revision)

    report = verify()
    pin = selected.previous
    predecessor = repair._predecessor(report["previous_binding"]["revision_id"], pin.run_id)
    try:
        prior = review.session(pin.run_id, pin.session_id)
    except ReviewError:
        raise ContinuityError("REPAIR_REVIEW_UNAVAILABLE") from None
    if prior["current_binding"] is not True or prior["review"] is None:
        raise ContinuityError("REPAIR_REVIEW_UNAVAILABLE")
    binding = prior["binding"]
    recorded = prior["review"]
    export = binding["artifacts"]["_render"]
    if (predecessor["binding"] != report["previous_binding"]
            or prior["run_id"] != pin.run_id or prior["session_id"] != pin.session_id
            or binding["run_id"] != predecessor["run_id"]
            or binding["execution_revision_id"] != predecessor["execution_revision_id"]
            or binding["execution_digest"] != predecessor["execution_digest"]
            or digest_json(binding) != pin.binding_sha256
            or recorded["id"] != pin.decision_id or digest_json(recorded) != pin.decision_sha256
            or export["revision_id"] != pin.export_revision_id or export["sha256"] != pin.export_sha256):
        raise ContinuityError("REPAIR_REVIEW_PIN_MISMATCH")
    # Do not nest the continuity file lock and the Review transaction. Check
    # rights again after reading Review; the result is never an admission guard.
    verify()
    return RepairReviewProjection(
        status=("reassessment_required" if report["export_reassessment_required"]
                else "no_continuity_change_detected"),
        repair_set_digest=selected.repair_set_digest,
        historical=pin,
        historical_creative_status=recorded["decision"]["creative_status"],
        affected_shots=tuple(report["affected_shots"]),
    )
