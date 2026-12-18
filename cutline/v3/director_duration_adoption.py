"""Pure Director adoption receipt compiler, not persistence or authorization.

No route calls this module. A future caller must authenticate the private
offline owner, derive evidence in memory from the current exact supplied draft,
and separately verify/store the immutable receipt. Hashes are bindings, not
signatures, proof of a gesture, spending authority, or an import instruction.
"""
from dataclasses import dataclass
import re

from .director_duration_proposal import SCHEMA as PROPOSAL_SCHEMA
from .duration_intent import DurationIntent, VERSION as INTENT_SCHEMA
from .execution import TrustedScope, digest_json

COMMAND_SCHEMA = "cutline.director-duration-adopt-command.v1"
BINDING_SCHEMA = "cutline.director-duration-adoption-binding.v1"
RECEIPT_SCHEMA = "cutline.director-duration-adoption-receipt.v1"
FRESHNESS_SECONDS = 900
_MAX_SAFE_INTEGER = (1 << 53) - 1
_SHA = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[0-9a-f]{32}")


class DurationAdoptionError(ValueError):
    """Typed rejection with static copy; never echoes untrusted input."""
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _require(condition, code, message):
    if not condition:
        raise DurationAdoptionError(code, message)


def _matches(regex, value):
    return type(value) is str and regex.fullmatch(value) is not None


@dataclass(frozen=True)
class DurationAdoptionPins:
    """Trusted implementation fingerprints, never selected by the command."""
    proposal_evaluator_sha256: str
    intent_reader_sha256: str
    adoption_compiler_sha256: str
    director_policy_sha256: str

    def to_document(self):
        values = {
            "proposal_evaluator_sha256": self.proposal_evaluator_sha256,
            "intent_reader_sha256": self.intent_reader_sha256,
            "adoption_compiler_sha256": self.adoption_compiler_sha256,
            "director_policy_sha256": self.director_policy_sha256,
        }
        _require(all(_matches(_SHA, part) for part in values.values()), "ADOPTION_POLICY",
                 "Use recognized duration and Director policy fingerprints.")
        return values


@dataclass(frozen=True)
class DurationAdoptionEvidence:
    """Current scoped output of a trusted evaluator, never HTTP input data."""
    scope: TrustedScope
    intent: DurationIntent
    maximum_frames: int
    proposed_frames: int
    planned_frames: int
    preview_sha256: str
    draft_sha256: str
    source_context_sha256: str
    supplied_response_sha256: str
    validated_manifest_sha256: str
    compiled_revision_sha256: str
    pins: DurationAdoptionPins

    def to_binding(self, scope, draft_revision_id):
        _require(type(scope) is TrustedScope and scope.account_id == "owner"
                 and type(self.scope) is TrustedScope and self.scope == scope,
                 "ADOPTION_SCOPE", "Use the current private owner workspace.")
        _require(_matches(_ID, draft_revision_id), "ADOPTION_DRAFT", "Use the exact draft revision.")
        _require(type(self.intent) is DurationIntent and self.intent.preferred_frames is None,
                 "ADOPTION_ORIGINAL_INTENT", "Only an explicitly unset preference can use this action.")
        minimum = self.intent.minimum_frames
        low = 450 if minimum is None else minimum
        _require(all(type(n) is int for n in (low, self.maximum_frames, self.proposed_frames, self.planned_frames))
                 and 450 <= low <= self.proposed_frames <= self.maximum_frames <= 1800
                 and low <= self.planned_frames <= self.maximum_frames,
                 "ADOPTION_DURATION", "The original duration bounds and supplied plan do not match.")
        hashes = {
            "preview_sha256": self.preview_sha256,
            "draft_sha256": self.draft_sha256,
            "source_context_sha256": self.source_context_sha256,
            "supplied_response_sha256": self.supplied_response_sha256,
            "validated_manifest_sha256": self.validated_manifest_sha256,
            "compiled_revision_sha256": self.compiled_revision_sha256,
        }
        _require(all(_matches(_SHA, part) for part in hashes.values()), "ADOPTION_EVIDENCE",
                 "Use exact validated offline evidence fingerprints.")
        _require(type(self.pins) is DurationAdoptionPins, "ADOPTION_POLICY",
                 "Use recognized duration and Director policy fingerprints.")
        return {"schema_version": BINDING_SCHEMA, "proposal_schema": PROPOSAL_SCHEMA,
                "intent_schema": INTENT_SCHEMA, "scope": scope.to_dict(), "draft_revision_id": draft_revision_id,
                "original_intent": self.intent.to_document(), "maximum_frames": self.maximum_frames,
                "proposed_preferred_frames": self.proposed_frames, "planned_frames": self.planned_frames,
                "fps": 30, "input_digests": hashes, "policy_pins": self.pins.to_document()}


def confirmation_digest(scope, draft_revision_id, evidence):
    """Content binding only, incapable of authorizing or recording a command."""
    _require(type(evidence) is DurationAdoptionEvidence, "ADOPTION_EVIDENCE",
             "Use a currently validated offline proposal.")
    return digest_json(evidence.to_binding(scope, draft_revision_id))


def compile_adoption_receipt(scope, command, evidence, *, receipt_id, issued_at):
    """Deterministic pure compile. Does not claim uniqueness, replay or persistence."""
    _require(type(command) is dict and command.keys() == {
        "schema_version", "request_id", "draft_revision_id", "confirmation_sha256",
        "confirmed_use_proposed_length"}, "ADOPTION_COMMAND", "Use only the explicit adoption command fields.")
    _require(command["schema_version"] == COMMAND_SCHEMA and command["confirmed_use_proposed_length"] is True,
             "ADOPTION_CONFIRMATION", "Explicitly confirm use of the supplied proposed length.")
    _require(_matches(_ID, command["request_id"]) and _matches(_ID, receipt_id),
             "ADOPTION_IDS", "Use the original controlled action and receipt identifiers.")
    _require(type(issued_at) is int and 0 < issued_at <= _MAX_SAFE_INTEGER - FRESHNESS_SECONDS,
             "ADOPTION_CLOCK", "A trusted receipt time is required.")
    _require(type(evidence) is DurationAdoptionEvidence, "ADOPTION_EVIDENCE",
             "Use a currently validated offline proposal.")
    binding = evidence.to_binding(scope, command["draft_revision_id"])
    expected = digest_json(binding)
    _require(_matches(_SHA, command["confirmation_sha256"]) and command["confirmation_sha256"] == expected,
             "ADOPTION_STALE", "The selected proposal or draft revision no longer matches.")
    receipt = {"schema_version": RECEIPT_SCHEMA, "receipt_id": receipt_id, "request_id": command["request_id"],
               "confirmation_sha256": expected, "issued_at": issued_at,
               "freshness_ends_at": issued_at + FRESHNESS_SECONDS,
               "binding": binding, "adopted_preferred_frames": binding["proposed_preferred_frames"],
               "import_started": False, "provider_dispatch_authorized": False}
    return {"receipt": receipt, "receipt_sha256": digest_json(receipt)}
