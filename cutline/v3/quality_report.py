"""Offline quality assessment contract; no provider, release or repair authority.

Trusted application code must resolve immutable asset identities, applicability,
reviewer identity, and evidence before calling assess(). A model response never
creates evidence or grants itself human-review authority.
"""
from dataclasses import dataclass
import json
import re
import unicodedata

SCHEMA = "cutline.quality-report.v1"
RUBRIC = "cutline.quality-rubric.v1"
MAX_REPORT_BYTES = 32768
MAX_EVIDENCE = 256
DIMENSIONS = (
    "story_relevance", "motion_intent", "temporal_stability", "object_quality",
    "continuity", "pacing", "speech_intelligibility", "audio_visual_fit",
    "sound_intent", "caption_accuracy", "factual_support",
)
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}\Z")
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_MEDIA_KINDS = ("full_playback", "temporal_segment", "audio_playback", "caption_comparison")
_STATES = ("pass", "fail", "inconclusive", "not_applicable")


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _reason(value):
    return (isinstance(value, str) and 1 <= len(value.strip()) <= 600
            and len(value) <= 600
            and not any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp")
                        for c in value))


@dataclass(frozen=True)
class Evidence:
    """A resolved, tenant-scoped private evidence record, not a model assertion."""
    id: str
    artifact_sha256: str
    kind: str
    start_frame: int
    end_frame: int
    claim_id: str | None = None
    source_status: str | None = None


@dataclass(frozen=True)
class ReviewContext:
    """Construct only after authorization and measurement in the trusted service."""
    artifact_sha256: str
    manifest_sha256: str
    frames: int
    reviewer_kind: str
    reviewer_id: str
    assessor_version: str
    technical_status: str
    narrated: bool
    captions: bool
    object_quality_required: bool
    continuity_required: bool
    nonfiction: bool
    source_map_complete: bool
    claim_ids: tuple[str, ...] = ()
    evidence: tuple[Evidence, ...] = ()

    def __post_init__(self):
        if not all(_matches(_SHA, x) for x in (self.artifact_sha256, self.manifest_sha256)):
            raise ValueError("Invalid trusted review digest.")
        if type(self.frames) is not int or not 1 <= self.frames <= 1800:
            raise ValueError("Invalid measured review length.")
        if (self.reviewer_kind not in ("human", "automated")
                or not _matches(_ID, self.reviewer_id)
                or not _matches(_ID, self.assessor_version)
                or self.technical_status not in ("pass", "fail", "inconclusive")):
            raise ValueError("Invalid trusted review authority.")
        for flag in (self.narrated, self.captions, self.object_quality_required,
                     self.continuity_required, self.nonfiction, self.source_map_complete):
            if type(flag) is not bool:
                raise ValueError("Invalid trusted applicability flag.")
        if (type(self.claim_ids) is not tuple or len(self.claim_ids) > 128
                or not all(_matches(_ID, x) for x in self.claim_ids)
                or len(set(self.claim_ids)) != len(self.claim_ids)
                or (self.claim_ids and not self.nonfiction)):
            raise ValueError("Invalid trusted claim map.")
        if type(self.evidence) is not tuple or len(self.evidence) > MAX_EVIDENCE:
            raise ValueError("Invalid trusted evidence list.")
        seen = set()
        for item in self.evidence:
            if (type(item) is not Evidence or not _matches(_ID, item.id)
                    or item.id in seen or item.artifact_sha256 != self.artifact_sha256
                    or type(item.start_frame) is not int or type(item.end_frame) is not int
                    or not 0 <= item.start_frame < item.end_frame <= self.frames):
                raise ValueError("Invalid, duplicate or stale trusted evidence.")
            seen.add(item.id)
            if item.kind == "source_review":
                if (item.claim_id not in self.claim_ids
                        or item.source_status not in ("pass", "fail", "inconclusive")):
                    raise ValueError("Invalid trusted source review.")
            elif (item.kind not in _MEDIA_KINDS or item.claim_id is not None
                  or item.source_status is not None):
                raise ValueError("Invalid trusted evidence kind.")

    @property
    def applicable(self):
        optional = {
            "object_quality": self.object_quality_required,
            "continuity": self.continuity_required,
            "speech_intelligibility": self.narrated,
            "audio_visual_fit": self.narrated,
            "caption_accuracy": self.captions,
            "factual_support": self.nonfiction,
        }
        return frozenset(d for d in DIMENSIONS if optional.get(d, True))


@dataclass(frozen=True)
class DimensionResult:
    dimension: str
    status: str
    score: int | None
    critical: bool
    reason: str
    evidence: tuple[str, ...]
    gate_reason: str | None = None


@dataclass(frozen=True)
class ReviewDecision:
    artifact_sha256: str
    manifest_sha256: str
    rubric: str
    reviewer_kind: str
    reviewer_id: str
    assessor_version: str
    technical_status: str
    creative_status: str
    quality_accepted: bool
    dimensions: tuple[DimensionResult, ...]
    error: str | None = None


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field.")
        result[key] = value
    return result


def _invalid_number(_):
    raise ValueError("Non-JSON number.")


def _parse(payload):
    if isinstance(payload, str):
        # Bound characters before encoding; strict UTF-8 rejects lone surrogates.
        if len(payload) > MAX_REPORT_BYTES:
            raise ValueError("Oversized report.")
        payload = payload.encode("utf-8")
    if type(payload) is not bytes or not 0 < len(payload) <= MAX_REPORT_BYTES:
        raise ValueError("Invalid report size.")
    return json.loads(payload.decode("utf-8"), object_pairs_hook=_unique,
                      parse_constant=_invalid_number, parse_float=_invalid_number)


def _fields(value, expected):
    if not isinstance(value, dict) or set(value) != set(expected):
        raise ValueError("Unexpected report fields.")


def _complete_playback(evidence, kind, frames):
    return any(e.kind == kind and e.start_frame == 0 and e.end_frame == frames
               for e in evidence)


def _read_dimension(row, context, registry):
    _fields(row, ("dimension", "status", "score", "critical", "reason", "evidence"))
    dimension, status = row["dimension"], row["status"]
    score, critical, reason, ids = (row[k] for k in ("score", "critical", "reason", "evidence"))
    if (dimension not in DIMENSIONS or status not in _STATES
            or type(critical) is not bool or not _reason(reason)
            or not isinstance(ids, list) or len(ids) > MAX_EVIDENCE
            or not all(_matches(_ID, x) and x in registry for x in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("Invalid dimension record.")
    applies = dimension in context.applicable
    if (status == "not_applicable") == applies:
        raise ValueError("Applicability mismatch.")
    if status in ("not_applicable", "inconclusive"):
        if score is not None or critical or (status == "not_applicable" and ids):
            raise ValueError("Inconsistent unscored assessment.")
    elif (type(score) is not int or not 1 <= score <= 5 or not ids
          or (status == "pass" and (score < 4 or critical))
          or (status == "fail" and score >= 4 and not critical)):
        raise ValueError("Inconsistent scored assessment.")

    selected = tuple(registry[x] for x in ids)
    gate = None
    if dimension == "factual_support" and applies:
        # A known contradiction cannot be hidden by omitting that evidence ID.
        failed = tuple(e.id for e in context.evidence
                       if e.kind == "source_review" and e.source_status == "fail")
        if failed:
            return DimensionResult(dimension, "fail", 1, True,
                                   "A trusted source review found a contradiction.",
                                   tuple(dict.fromkeys((*ids, *failed))), "SOURCE_CONTRADICTION")
        if status == "pass":
            for claim in context.claim_ids:
                checks = [e for e in context.evidence if e.kind == "source_review"
                          and e.claim_id == claim]
                if (not any(e.id in ids and e.source_status == "pass" for e in checks)
                        or any(e.source_status != "pass" for e in checks)):
                    gate = "SOURCE_REVIEW_INCOMPLETE"
            if not context.source_map_complete:
                gate = "SOURCE_MAP_INCOMPLETE"
    if status == "pass":
        if context.reviewer_kind != "human":
            gate = gate or "HUMAN_REVIEW_REQUIRED"
        if not _complete_playback(selected, "full_playback", context.frames):
            gate = gate or "FULL_PLAYBACK_REQUIRED"
        if dimension in ("speech_intelligibility", "audio_visual_fit", "sound_intent"):
            if not _complete_playback(selected, "audio_playback", context.frames):
                gate = gate or "AUDIO_PLAYBACK_REQUIRED"
        if dimension == "caption_accuracy":
            if not _complete_playback(selected, "caption_comparison", context.frames):
                gate = gate or "CAPTION_COMPARISON_REQUIRED"
    if gate:
        return DimensionResult(dimension, "inconclusive", None, False, reason, tuple(ids), gate)
    return DimensionResult(dimension, status, score, critical, reason, tuple(ids))


def assess(payload, context: ReviewContext) -> ReviewDecision:
    """Strictly validate a private report. Does not call a provider or queue repairs."""
    if type(context) is not ReviewContext:
        raise TypeError("A trusted ReviewContext is required.")
    def decision(status, dimensions=(), error=None):
        return ReviewDecision(
            context.artifact_sha256, context.manifest_sha256, RUBRIC,
            context.reviewer_kind, context.reviewer_id, context.assessor_version,
            context.technical_status, status,
            status == "pass" and context.technical_status == "pass"
            and context.reviewer_kind == "human",
            dimensions, error,
        )
    if payload is None:
        return decision("inconclusive", error="ASSESSMENT_UNAVAILABLE")
    try:
        report = _parse(payload)
        _fields(report, ("schema", "rubric", "artifact_sha256", "manifest_sha256", "dimensions"))
        if (report["schema"] != SCHEMA or report["rubric"] != RUBRIC
                or report["artifact_sha256"] != context.artifact_sha256
                or report["manifest_sha256"] != context.manifest_sha256):
            return decision("inconclusive", error="UNSUPPORTED_OR_STALE_REPORT")
        rows = report["dimensions"]
        if not isinstance(rows, list) or len(rows) != len(DIMENSIONS):
            raise ValueError("Incomplete report.")
        registry = {e.id: e for e in context.evidence}
        results = {}
        for row in rows:
            item = _read_dimension(row, context, registry)
            if item.dimension in results:
                raise ValueError("Duplicate dimension.")
            results[item.dimension] = item
        ordered = tuple(results[d] for d in DIMENSIONS)
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        # Never include untrusted response content in the error.
        return decision("inconclusive", error="INVALID_ASSESSMENT")
    statuses = {r.status for r in ordered}
    status = "fail" if "fail" in statuses else ("inconclusive" if "inconclusive" in statuses else "pass")
    return decision(status, ordered)
