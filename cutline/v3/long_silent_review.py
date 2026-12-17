"""Private long-silence review, using the original rubric at its actual media clock."""
from dataclasses import dataclass

from .execution import digest_json
from .long_silent_execution import LONG_SILENT_COMPILER, PROFILE
from . import quality_report as rubric
from .quality_report import Evidence, ReviewContext, ReviewDecision

SCHEMA = "cutline.review.long-silent-proof.v1"


def build_proof(binding, native):
    """Make a snapshot only after the service has verified the media and journal."""
    return {"schema_version": SCHEMA, "compiler": LONG_SILENT_COMPILER, "profile": PROFILE,
            "execution_digest": binding["execution_digest"],
            "verification_sha256": binding["artifacts"]["_verification"]["sha256"],
            "render_sha256": binding["artifacts"]["_render"]["sha256"],
            "video_frames": native["video_frames"], "native_sha256": digest_json(native)}


def validate_saved_proof(binding, revision, render, verification):
    """An immutable journal snapshot still needs the original scoped execution and output identities."""
    proof = binding["long_silent_proof"]
    artifacts = binding["artifacts"]
    native = render.metadata["long_silent_native"]
    frames = binding["context"]["frames"]
    if (revision.compiler_version != LONG_SILENT_COMPILER or revision.mode != "offline"
            or revision.scope.to_dict() != binding["scope"]
            or binding["execution_revision_id"] != revision.revision_id
            or binding["execution_digest"] != revision.digest
            or binding["manifest_sha256"] != digest_json(revision.manifest)
            or type(frames) is not int or not 1801 <= frames <= 1830
            or frames != revision.manifest["timeline"]["duration_frames"]
            or binding["technical_status"] != "pass"
            or "SYNTHETIC_MEDIA_ONLY" not in binding["holds"]
            or any(asset.provenance != "synthetic_offline" or asset.kind != kind
                   or artifact != {"revision_id": asset.revision_id, "sha256": asset.sha256,
                       "size_bytes": asset.size_bytes, "provenance": asset.provenance}
                   for asset, kind, artifact in ((render, "video", artifacts["_render"]),
                                                (verification, "json", artifacts["_verification"])))
            or verification.metadata.get("technical_status") != "pass"
            or native["video_frames"] != frames
            or native["candidate_sha256"] != render.sha256
            or native["candidate_bytes"] != render.size_bytes
            or native["exclusive_video_end_ticks"] != frames * 512
            or native["program_samples_per_channel"] != frames * 1600
            or not frames * 1600 <= native["decoded_samples_per_channel"] <= frames * 1600 + 1024
            or proof != build_proof(binding, native)):
        raise ValueError("Untrusted private long-silence review proof.")


@dataclass(frozen=True)
class LongSilentReviewContext(ReviewContext):
    """Only the Review service may use this after authenticating the saved media proof."""

    def __post_init__(self):
        if (type(self.frames) is not int or not 1801 <= self.frames <= 1830
                or self.technical_status != "pass" or self.narrated is not False or self.captions is not False
                or self.reviewer_kind != "human" or self.object_quality_required is not True
                or self.continuity_required is not True or self.nonfiction is not True
                or self.source_map_complete is not False or self.claim_ids != ()
                or type(self.evidence) is not tuple or len(self.evidence) > rubric.MAX_EVIDENCE):
            raise ValueError("Invalid private long-silence review context.")
        # These are the same immutable digest/identity checks as rubric v1.
        if (not all(rubric._matches(rubric._SHA, value)
                    for value in (self.artifact_sha256, self.manifest_sha256))
                or not all(rubric._matches(rubric._ID, value)
                           for value in (self.reviewer_id, self.assessor_version))):
            raise ValueError("Invalid private long-silence review identity.")
        seen = set()
        for item in self.evidence:
            if (type(item) is not Evidence or not rubric._matches(rubric._ID, item.id)
                    or item.id in seen or item.artifact_sha256 != self.artifact_sha256
                    or item.kind not in {"full_playback", "temporal_segment", "audio_playback"}
                    or item.claim_id is not None or item.source_status is not None
                    or type(item.start_frame) is not int or type(item.end_frame) is not int
                    or not 0 <= item.start_frame < item.end_frame <= self.frames
                    or item.kind == "full_playback" and (item.start_frame, item.end_frame) != (0, self.frames)):
                raise ValueError("Invalid private long-silence review evidence.")
            seen.add(item.id)


def assess_long_silent(payload, context):
    """Use the original strict rubric row predicates, including true full-span coverage."""
    if type(context) is not LongSilentReviewContext:
        raise TypeError("A private long-silence review context is required.")

    def decision(status, dimensions=(), error=None):
        return ReviewDecision(context.artifact_sha256, context.manifest_sha256, rubric.RUBRIC,
            context.reviewer_kind, context.reviewer_id, context.assessor_version, context.technical_status,
            status, False, dimensions, error)

    if payload is None:
        return decision("inconclusive", error="ASSESSMENT_UNAVAILABLE")
    try:
        report = rubric._parse(payload)
        rubric._fields(report, ("schema", "rubric", "artifact_sha256", "manifest_sha256", "dimensions"))
        if (report["schema"] != rubric.SCHEMA or report["rubric"] != rubric.RUBRIC
                or report["artifact_sha256"] != context.artifact_sha256
                or report["manifest_sha256"] != context.manifest_sha256):
            return decision("inconclusive", error="UNSUPPORTED_OR_STALE_REPORT")
        rows = report["dimensions"]
        if not isinstance(rows, list) or len(rows) != len(rubric.DIMENSIONS):
            raise ValueError("Incomplete report.")
        registry, results = {e.id: e for e in context.evidence}, {}
        for row in rows:
            item = rubric._read_dimension(row, context, registry)
            if item.dimension in results:
                raise ValueError("Duplicate dimension.")
            results[item.dimension] = item
        ordered = tuple(results[d] for d in rubric.DIMENSIONS)
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        return decision("inconclusive", error="INVALID_ASSESSMENT")
    statuses = {result.status for result in ordered}
    status = "fail" if "fail" in statuses else ("inconclusive" if "inconclusive" in statuses else "pass")
    return decision(status, ordered)
