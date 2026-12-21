"""Read-only Director authoring preview; deliberately not an adoption or import."""
from decimal import Decimal

from . import director
from .api import APIError, API_VERSION, fields
from .director_journal import OfflineImportedResponses, _pins, _repairable_candidate_findings
from .duration_intent import DurationIntent, DurationIntentError
from .director_draft_witness import DraftWitnessEvidence
from .execution import TrustedScope, canonical, compile_execution, digest_json
from .manifest import Limits
from .registry import offline_profiles

PATH = "/api/v3/director/duration-proposal"
SCHEMA = "cutline.director-duration-proposal.v1"


def preview(scope, data):
    """Return the unchanged public read-only proposal."""
    return evaluate(scope, data)[0]


def evaluate(scope, data):
    """Evaluate the checked snapshot once; typed evidence never leaves the server."""
    fields(data, {"api_version", "duration_intent", "maximum_frames", "brief",
                  "sources", "response", "quote_ceiling_cents"})
    if not isinstance(scope, TrustedScope) or scope.account_id != "owner":
        raise APIError(404, "DURATION_PROPOSAL_UNAVAILABLE", "Private offline duration preview is unavailable.")
    try:
        intent = DurationIntent.from_document(data["duration_intent"])
    except DurationIntentError as err:
        raise APIError(400, err.code, str(err)) from None
    if intent.preferred_frames is not None:
        raise APIError(400, "DURATION_PREFERENCE_SET", "This check is only for a brief with no preferred length.")
    maximum, ceiling, brief = data["maximum_frames"], data["quote_ceiling_cents"], data["brief"]
    if type(maximum) is not int or not 450 <= maximum <= 1800 or (
            intent.minimum_frames is not None and not 450 <= intent.minimum_frames <= maximum):
        raise APIError(400, "DURATION_BOUNDS", "Use an ordered minimum and maximum within the 15–60 second offline range.")
    if ceiling is not None and (type(ceiling) is not int or not 1 <= ceiling <= 1000000):
        raise APIError(400, "DURATION_CEILING", "Use a positive planning ceiling in cents or leave it unset.")
    if type(brief) is not dict or brief.keys() != {
            "brief", "genre", "audience", "narration", "factual_mode", "required_video_modes"}:
        raise APIError(400, "DURATION_DRAFT_FIELDS", "Supply the original creative brief fields and one saved response.")
    raw = data["response"]
    candidate, _, _, response_sha, _ = director._response(raw)
    policy = candidate["manifest"].get("duration_policy") if candidate and type(candidate["manifest"]) is dict else None
    proposed = policy.get("target_frames") if type(policy) is dict else None
    if type(proposed) is not int or not (intent.minimum_frames or 450) <= proposed <= maximum:
        raise APIError(422, "DURATION_NO_COMPATIBLE_PROPOSAL",
                       "The supplied response does not declare a compatible preferred length. No length was adopted.")
    if policy != {"minimum_frames": intent.minimum_frames, "target_frames": proposed, "maximum_frames": maximum}:
        raise APIError(422, "DURATION_CHANGED_BOUNDS",
                       "The supplied response changed the original minimum or maximum. No length was adopted.")
    draft = {**brief, "duration_policy": policy, "sources": data["sources"]}
    profiles = offline_profiles()
    result = director.plan_draft(
        draft, model=OfflineImportedResponses([raw]), capabilities=profiles, limits=Limits(),
        authorized_budget_usd=Decimal(f"{ceiling // 100}.{ceiling % 100:02d}") if ceiling is not None else None,
        max_model_calls=1, correction_limit=0, provenance="caller_supplied",
        candidate_findings=_repairable_candidate_findings,
    )
    if result.outcome != "valid_draft" or result.manifest is None:
        raise APIError(422, "DURATION_RESPONSE_HELD",
                       "The supplied plan did not pass offline validation. Check the response and brief. No length was adopted.")
    compiled = compile_execution(canonical(result.manifest), capabilities=profiles, scope=scope)
    if not compiled.valid or compiled.revision is None:
        raise APIError(422, "DURATION_CAPABILITY_HELD",
                       "The supplied plan does not fit this offline capability. No length was adopted.")
    planned = result.manifest["timeline"]["duration_frames"]
    if not (intent.minimum_frames or 450) <= planned <= maximum:
        raise APIError(422, "DURATION_TIMELINE_HELD",
                       "The planned timeline does not fit the original duration bounds. No length was adopted.")
    pins = _pins()
    policy_sha = digest_json(pins)
    identity = digest_json({"schema_version": SCHEMA, "scope": scope.to_dict(),
        "draft": {key: value for key, value in data.items() if key != "response"},
        "response_sha256": response_sha, "manifest_sha256": result.manifest_digest,
        "known_policy_sha256": policy_sha, "proposed_preferred_frames": proposed,
        "planned_frames": planned})
    public = {"api_version": API_VERSION, "schema_version": SCHEMA, "scope": scope.to_dict(),
            "requested_preferred_frames": None, "proposed_preferred_frames": proposed,
            "planned_frames": planned, "fps": 30, "preview_digest": identity,
            "length_adopted": False, "provider_dispatch_authorized": False}
    evidence = DraftWitnessEvidence(scope, intent, maximum, proposed, planned, result.brief_digest,
        digest_json(data["sources"]), response_sha, result.manifest_digest, compiled.revision.digest,
        policy_sha, digest_json(pins["capabilities"]))
    return public, evidence
