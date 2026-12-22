"""Private source-only qualification prototype. Not wired; no authority granted."""
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Literal

from .quality_report import Evidence, RUBRIC

SCHEMA = "cutline.review-factual.v1"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_MEDIA = ("speech", "on_screen_text", "depicted_assertion")
_REL = ("supported", "contradicted", "unsupported", "unreadable")
_MAX_ROWS = 24  # reserve room inside the existing evaluator's 256-evidence cap


def _id(value):
    return type(value) is str and _ID.fullmatch(value) is not None


def _sha(value):
    return type(value) is str and _SHA.fullmatch(value) is not None


def _positive_int(value):
    return type(value) is int and value > 0


def _range(bounds, stop):
    return (type(bounds) is tuple and len(bounds) == 2
            and all(type(v) is int for v in bounds) and 0 <= bounds[0] < bounds[1] <= stop)


@dataclass(frozen=True)
class CurrentRender:
    # Server resolves these from current scoped immutable data, never report JSON.
    # scope_pin is an opaque digest of the canonical account/workspace scope.
    scope_pin: str
    run_id: str
    execution_revision: str
    execution_digest: str
    director_plan_revision: str
    declared_claims_sha256: str
    manifest_sha256: str
    render_revision: str
    render_sha256: str
    timeline_revision: str
    timeline_sha256: str
    source_revisions_sha256: str
    caption_revision: str
    caption_sha256: str
    frames: int
    audio_samples: int
    rubric: str
    appraisal_version: str
    source_policy_version: str
    synthetic: bool


def _binding(value):
    return (type(value) is CurrentRender
            and all(_id(v) for v in (value.run_id, value.execution_revision,
                value.director_plan_revision, value.render_revision, value.timeline_revision,
                value.caption_revision, value.appraisal_version, value.source_policy_version))
            and all(_sha(v) for v in (value.scope_pin, value.execution_digest, value.declared_claims_sha256,
                value.manifest_sha256, value.render_sha256, value.timeline_sha256,
                value.source_revisions_sha256, value.caption_sha256))
            and _positive_int(value.frames) and value.frames <= 1800
            and type(value.audio_samples) is int and value.audio_samples >= 0
            and value.rubric == RUBRIC and type(value.synthetic) is bool)


@dataclass(frozen=True)
class Locus:
    # observation_id isn't a claim ID: two modalities or repeated assertions are
    # different obligations even when testing the same underlying claim.
    observation_id: str
    claim_id: str
    medium: Literal["speech", "on_screen_text", "depicted_assertion"]
    output_frames: tuple[int, int]
    output_samples: tuple[int, int] | None
    window_sha256: str
    observed_assertion_sha256: str
    provenance: Literal["declared_and_observed", "observed_unplanned"]
    role: Literal["assertion", "illustration_as_assertion"]


def _locus(value, target):
    return (type(value) is Locus and _id(value.observation_id) and _id(value.claim_id)
            and value.medium in _MEDIA and _range(value.output_frames, target.frames)
            and (_range(value.output_samples, target.audio_samples) if value.medium == "speech"
                 else value.output_samples is None)
            and _sha(value.window_sha256) and _sha(value.observed_assertion_sha256)
            and value.provenance in ("declared_and_observed", "observed_unplanned")
            and value.role in ("assertion", "illustration_as_assertion")
            and (value.role == "assertion" or value.medium == "depicted_assertion"))


@dataclass(frozen=True)
class CurrentCensus:
    # Server-cohort evidence must genuinely cover every required medium over the
    # whole reel; this prototype checks type/pins only, not a listener or decoder.
    target: CurrentRender
    archival_inventory_pin: str
    observation_method: str
    observation_authority: str
    verified_full_coverage: bool
    loci: tuple[Locus, ...]


@dataclass(frozen=True)
class PinnedSource:
    # Document/excerpt resolved separately through existing approved local corpus
    # verifier or explicit offline source review. No URI or auto-fetch.
    source_id: str
    revision: str
    document_sha256: str
    locator_id: str
    excerpt_sha256: str


def _source(value):
    return (type(value) is PinnedSource
            and all(_id(v) for v in (value.source_id, value.revision, value.locator_id))
            and _sha(value.document_sha256) and _sha(value.excerpt_sha256))


@dataclass(frozen=True)
class VerifiedComparison:
    # A future trusted reader derives this from exact, currently authorized
    # persisted evidence. Constructing this dataclass is NOT authentication.
    target: CurrentRender
    inventory_pin: str
    locus: Locus
    source: PinnedSource
    comparison_authority: str
    comparison_version: str
    relation: Literal["supported", "contradicted", "unsupported", "unreadable"]
    reason_sha256: str


@dataclass(frozen=True)
class FactualProjection:
    status: Literal["supported", "contradicted", "inconclusive"]
    reason: str
    source_map_complete: bool
    claim_ids: tuple[str, ...]
    evidence: tuple[Evidence, ...]
    missing_locus_ids: tuple[str, ...]
    research_fixture_only: bool
    quality_accepted: Literal[False] = False
    human_acceptance: Literal[False] = False
    production_qualified: Literal[False] = False


def _wire_locus_id(pin, locus):
    # Evaluator mask operates over exact claim/locus obligations, not one
    # broad claim ID that would allow true captions to cover false audio.
    payload = json.dumps((SCHEMA, pin, locus.claim_id, locus.observation_id, locus.medium,
                          locus.output_frames, locus.output_samples, locus.window_sha256),
                         separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return "fact:" + hashlib.sha256(payload).hexdigest()


def project(current, census, comparisons, *, policy):
    """Read-only projection. Inputs already server verified; never accept user JSON.

    policy must verify scoped, current comparison and census authority based on
    independently maintained server-side authority/storage, not self-report.
    policy.active_observer(census); policy.active_comparison(record);
    policy.source_is_current(current, source). No network/provider fallback.
    """
    def hold(code):
        return FactualProjection("inconclusive", code, False, (), (), (),
                                 type(current) is CurrentRender and current.synthetic is True)

    if not _binding(current):
        return hold("CURRENT_BINDING_INVALID")
    if (type(census) is not CurrentCensus or census.target != current
            or not _sha(census.archival_inventory_pin)
            or not _id(census.observation_method) or not _id(census.observation_authority)
            or type(census.verified_full_coverage) is not bool
            or type(census.loci) is not tuple or not 0 < len(census.loci) <= _MAX_ROWS
            or not all(_locus(x, current) for x in census.loci)):
        return hold("CENSUS_ABSENT_STALE_OR_INVALID")
    by_locus = {item.observation_id: item for item in census.loci}
    if len(by_locus) != len(census.loci):
        return hold("CENSUS_DUPLICATE_LOCUS")
    if type(comparisons) is not tuple or len(comparisons) > _MAX_ROWS:
        return hold("COMPARISON_SET_INVALID")
    try:
        if policy.active_observer(census) is not True:
            return hold("CENSUS_AUTHORITY_UNAVAILABLE")
        seen = {}
        for item in comparisons:
            if (type(item) is not VerifiedComparison or item.target != current
                    or item.inventory_pin != census.archival_inventory_pin
                    or not _locus(item.locus, current) or by_locus.get(item.locus.observation_id) != item.locus
                    or not _id(item.comparison_authority) or item.comparison_version != current.appraisal_version
                    or not _source(item.source) or item.relation not in _REL or not _sha(item.reason_sha256)):
                continue  # stale, foreign, malformed, unbound cannot vote
            if policy.active_comparison(item) is not True or policy.source_is_current(current, item.source) is not True:
                continue
            key = item.locus.observation_id
            seen.setdefault(key, []).append(item)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return hold("AUTHORITY_UNAVAILABLE")

    claims, evidence, missing = [], [], []
    for item in sorted(census.loci, key=lambda x: x.observation_id):
        wire_id = _wire_locus_id(census.archival_inventory_pin, item)
        claims.append(wire_id)
        rows = seen.get(item.observation_id, ())
        # Any still-valid direct contradiction dominates; positives need one
        # canonical adjudication, not the lucky half of duplicate/conflicting entries.
        if any(row.relation == "contradicted" for row in rows):
            status = "fail"
        elif len(rows) == 1 and rows[0].relation == "supported" and item.role == "assertion":
            status = "pass"
        else:
            status = "inconclusive"
            missing.append(item.observation_id)
        evidence.append(Evidence(wire_id, current.render_sha256, "source_review",
                                 *item.output_frames, claim_id=wire_id, source_status=status))

    complete = census.verified_full_coverage and not missing
    if any(item.source_status == "fail" for item in evidence):
        result = ("contradicted", "TRUSTED_CURRENT_LOCUS_CONTRADICTION")
    elif complete:
        result = ("supported", "ALL_BOUND_LOCI_SUPPORTED")
    else:
        result = ("inconclusive", "MISSING_OR_UNRESOLVED_SCOPE")
    return FactualProjection(*result, complete, tuple(claims), tuple(evidence), tuple(missing), current.synthetic)
