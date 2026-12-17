"""Offline event contract for explicitly selected continuity repair reviews.

This pure contract runs no I/O. It cannot choose a review, prove that its
pins refer to real artifacts, load the active edit, or authorize execution.
Only an eventual scoped server writer can establish any of those facts.
"""
from dataclasses import asdict, dataclass
import re

from .continuity import ContinuityError
from .continuity_review_projection import HistoricalReviewPin, SelectedRepairReview
from .execution import TrustedScope, _IDENTITY, digest_json

SCHEMA = "cutline.repair-selection-event.v1"
_MAX_GENERATION = (1 << 63) - 1
_SHA = re.compile(r"[a-f0-9]{64}")
_RUN = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
_ASSET = re.compile(r"asset_[a-f0-9]{32}")
_SESSION = re.compile(r"review_session_[a-f0-9]{32}")
_DECISION = re.compile(r"review_[a-f0-9]{32}")
_PRINCIPAL = re.compile(r"reviewer_[a-f0-9]{64}")
_EDIT = re.compile(r"repair_edit_[a-f0-9]{32}")


@dataclass(frozen=True)
class RepairSelectionKey:
    """Values originate from the authenticated Review service and active edit."""

    scope: TrustedScope
    principal_id: str
    edit_id: str


@dataclass(frozen=True)
class RepairSelectionVersion:
    generation: int
    event_sha256: str | None


EMPTY_SELECTION_VERSION = RepairSelectionVersion(0, None)


@dataclass(frozen=True)
class RepairSelectionEvent:
    key: RepairSelectionKey
    previous: RepairSelectionVersion
    version: RepairSelectionVersion
    selected: SelectedRepairReview | None


def _matches(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None


def _require(condition, code="REPAIR_SELECTION_INVALID"):
    if not condition:
        raise ContinuityError(code)


def _verify_key(key):
    _require(type(key) is RepairSelectionKey and type(key.scope) is TrustedScope
             and _matches(_IDENTITY, key.scope.account_id) and _matches(_IDENTITY, key.scope.workspace_id)
             and _matches(_PRINCIPAL, key.principal_id) and _matches(_EDIT, key.edit_id))


def _verify_version(version):
    _require(type(version) is RepairSelectionVersion and type(version.generation) is int
             and 0 <= version.generation <= _MAX_GENERATION
             and (version.event_sha256 is None if version.generation == 0
                  else _matches(_SHA, version.event_sha256)))


def _verify_selection(selected):
    _require(type(selected) is SelectedRepairReview and type(selected.previous) is HistoricalReviewPin)
    pin = selected.previous
    _require(all(_matches(_ASSET, value) for value in (
        selected.repair_revision, selected.proposed_binding_revision, pin.export_revision_id))
        and (selected.proposed_lineage_revision is None
             or _matches(_ASSET, selected.proposed_lineage_revision))
        and all(_matches(_SHA, value) for value in (
            selected.repair_set_digest, pin.binding_sha256, pin.decision_sha256, pin.export_sha256))
        and _matches(_RUN, pin.run_id) and _matches(_SESSION, pin.session_id)
        and _matches(_DECISION, pin.decision_id))


def _body(key, previous, generation, selected):
    return {"schema_version": SCHEMA, "key": asdict(key), "previous": asdict(previous),
            "generation": generation, "action": "clear" if selected is None else "select",
            "selected": None if selected is None else asdict(selected)}


def event_document(event):
    """Return detached canonical fields for storage by a future trusted writer."""
    _require(type(event) is RepairSelectionEvent)
    _verify_key(event.key)
    _verify_version(event.previous)
    _verify_version(event.version)
    if event.selected is not None:
        _verify_selection(event.selected)
    _require(event.version.generation == event.previous.generation + 1)
    document = _body(event.key, event.previous, event.version.generation, event.selected)
    _require(digest_json(document) == event.version.event_sha256)
    return {**document, "event_sha256": event.version.event_sha256}


def _head_version(key, head):
    _verify_key(key)
    if head is None:
        return EMPTY_SELECTION_VERSION
    event_document(head)
    _require(head.key == key, "REPAIR_SELECTION_SCOPE")
    return head.version


def verify_successor(key, *, head, event):
    """Verify the append against the writer's exact observed head, not a client claim."""
    actual = _head_version(key, head)
    event_document(event)
    _require(event.key == key, "REPAIR_SELECTION_SCOPE")
    _require(event.previous == actual, "REPAIR_SELECTION_STALE")
    return event.version


def _prepare(key, *, head, expected, selected):
    actual = _head_version(key, head)
    _verify_version(expected)
    _require(expected == actual, "REPAIR_SELECTION_STALE")
    _require(actual.generation < _MAX_GENERATION, "REPAIR_SELECTION_LIMIT")
    generation = actual.generation + 1
    version = RepairSelectionVersion(generation, digest_json(_body(key, actual, generation, selected)))
    return RepairSelectionEvent(key, actual, version, selected)


def prepare_select(key, *, head, expected, selected):
    """Prepare explicit pins that trusted code validated separately."""
    _verify_selection(selected)
    return _prepare(key, head=head, expected=expected, selected=selected)


def prepare_clear(key, *, head, expected):
    """Append an explicit tombstone, never delete or reset prior generations."""
    return _prepare(key, head=head, expected=expected, selected=None)
