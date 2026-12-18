"""Pure digest-only authoring witness contract. Not routed or persisted.

A future server must authenticate the owner, derive trusted current evidence and
compare the verified current head inside one writer. This module is not that
writer or an authentication grant, and cannot freeze a draft by itself.
"""
from dataclasses import dataclass
import re

from .duration_intent import DurationIntent
from .execution import TrustedScope, digest_json

COMMAND_VERSION = "cutline.director-draft-freeze-command.v1"
WITNESS_VERSION = "cutline.director-draft-witness.v1"
MAX_GENERATION = (1 << 53) - 1
_ID = re.compile(r"[0-9a-f]{32}")
_SHA = re.compile(r"[0-9a-f]{64}")


class DraftWitnessError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _require(condition, code, text):
    if not condition:
        raise DraftWitnessError(code, text)


def _matches(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None


@dataclass(frozen=True)
class VerifiedDraftHead:
    """Future store output from the current transaction, not browser input."""
    scope: TrustedScope
    draft_id: str
    generation: int
    witness_sha256: str


@dataclass(frozen=True)
class DraftWitnessEvidence:
    """Typed current evaluator output. No raw prompt, source or response fields."""
    scope: TrustedScope
    intent: DurationIntent
    maximum_frames: int
    proposed_preferred_frames: int
    planned_frames: int
    draft_sha256: str
    source_sha256: str
    response_sha256: str
    manifest_sha256: str
    compiled_revision_sha256: str
    evaluator_policy_sha256: str
    capability_sha256: str


def _evidence_document(scope, evidence):
    _require(type(evidence) is DraftWitnessEvidence and type(evidence.scope) is TrustedScope and evidence.scope == scope,
             "DRAFT_WITNESS_SCOPE", "Current draft evidence is unavailable for this workspace.")
    _require(type(evidence.intent) is DurationIntent and evidence.intent.preferred_frames is None,
             "DRAFT_WITNESS_INTENT", "This witness is for an explicitly unset preferred duration.")
    low = 450 if evidence.intent.minimum_frames is None else evidence.intent.minimum_frames
    _require(all(type(n) is int for n in (low, evidence.maximum_frames, evidence.proposed_preferred_frames, evidence.planned_frames))
             and 450 <= low <= evidence.proposed_preferred_frames <= evidence.maximum_frames <= 1800
             and low <= evidence.planned_frames <= evidence.maximum_frames,
             "DRAFT_WITNESS_DURATION", "Use a valid duration proposal with the original bounds.")
    pins = {
        "draft_sha256": evidence.draft_sha256, "source_sha256": evidence.source_sha256,
        "response_sha256": evidence.response_sha256, "manifest_sha256": evidence.manifest_sha256,
        "compiled_revision_sha256": evidence.compiled_revision_sha256,
        "evaluator_policy_sha256": evidence.evaluator_policy_sha256,
        "capability_sha256": evidence.capability_sha256,
    }
    _require(all(_matches(_SHA, value) for value in pins.values()), "DRAFT_WITNESS_EVIDENCE",
             "Use exact verified input and policy fingerprints.")
    return {"schema_version": WITNESS_VERSION, "scope": scope.to_dict(),
            "original_intent": evidence.intent.to_document(), "maximum_frames": evidence.maximum_frames,
            "proposed_preferred_frames": evidence.proposed_preferred_frames, "planned_frames": evidence.planned_frames,
            "fps": 30, "input_digests": pins}


def draft_evidence_digest(scope, evidence):
    """Advisory content commitment for the explicit Freeze confirmation."""
    return digest_json(_evidence_document(scope, evidence))


def compile_draft_witness(scope, command, current_head, evidence):
    """Compare exact expected head and compile the next revision without writing."""
    _require(type(scope) is TrustedScope and scope.account_id == "owner",
             "DRAFT_WITNESS_SCOPE", "Use the current private owner workspace.")
    _require(type(command) is dict and command.keys() == {
        "schema_version", "request_id", "draft_id", "expected_generation", "expected_head_sha256",
        "evidence_sha256", "confirmed_freeze_digest_only"}, "DRAFT_WITNESS_COMMAND", "Use only the explicit draft freeze fields.")
    _require(command["schema_version"] == COMMAND_VERSION and command["confirmed_freeze_digest_only"] is True,
             "DRAFT_WITNESS_CONFIRM", "Explicitly confirm saving this draft's revision fingerprints.")
    _require(_matches(_ID, command["request_id"]) and _matches(_ID, command["draft_id"]),
             "DRAFT_WITNESS_COMMAND", "Use the exact draft and freeze request identifiers.")
    generation, previous = command["expected_generation"], command["expected_head_sha256"]
    _require(type(generation) is int and 0 <= generation < MAX_GENERATION
             and (previous is None if generation == 0 else _matches(_SHA, previous)),
             "DRAFT_WITNESS_HEAD", "Supply both the expected generation and head hash.")
    if current_head is None:
        _require(generation == 0 and previous is None, "DRAFT_WITNESS_STALE",
                 "The expected draft revision is not the current head.")
    else:
        _require(type(current_head) is VerifiedDraftHead and type(current_head.scope) is TrustedScope
                 and current_head.scope == scope and current_head.draft_id == command["draft_id"],
                 "DRAFT_WITNESS_SCOPE", "The verified head belongs to another scope or draft.")
        _require(type(current_head.generation) is int and 1 <= current_head.generation <= MAX_GENERATION
                 and _matches(_SHA, current_head.witness_sha256), "DRAFT_WITNESS_HEAD",
                 "The verified draft head is unavailable.")
        _require((current_head.generation, current_head.witness_sha256) == (generation, previous),
                 "DRAFT_WITNESS_STALE", "The expected draft revision is not the current head.")
    content = _evidence_document(scope, evidence)
    _require(_matches(_SHA, command["evidence_sha256"]) and command["evidence_sha256"] == digest_json(content),
             "DRAFT_WITNESS_EVIDENCE_STALE", "The selected draft evidence changed before the freeze.")
    record = {**content, "draft_id": command["draft_id"], "request_id": command["request_id"],
              "generation": generation + 1, "previous_witness_sha256": previous,
              "evidence_sha256": command["evidence_sha256"], "length_adopted": False,
              "provider_dispatch_authorized": False}
    return {"witness": record, "witness_sha256": digest_json(record)}
