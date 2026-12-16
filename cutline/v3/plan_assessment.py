"""Pure service-owned planning decisions. Nothing here can grant dispatch or buy work."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json

from .audio import utterances
from .manifest import ValidationIssue, parse_and_validate_manifest
from .media_probe import DEFAULT_LIMITS, MediaError
from .registry import offline_profiles

CONTRACT = "cutline.plan-assessment.v2"


@dataclass(frozen=True)
class WorkEnvelope:
    # Admission work units, not a total video duration or a physical host guarantee.
    # Charge all planned source footage, including trimmed/reused material.
    source_pixel_frames: int = 720 * 1280 * 7200
    narration_utf8_bytes: int = 16_384


ENVELOPE = WorkEnvelope()


def measured_input_limits():
    # Exactly the media-probe limits read by _measured_video_work, not a claim
    # that this preflight meters actual host RAM, I/O or an all-in price.
    return {name: getattr(DEFAULT_LIMITS, "max_" + name)
            for name in ("width", "height", "pixels", "frames", "fps", "duration_seconds")}


def policy_pin(registry, envelope):
    identity = json.dumps([registry, CONTRACT, asdict(envelope), measured_input_limits()],
                          sort_keys=True, separators=(",", ":"))
    return CONTRACT + ":" + sha256(identity.encode("utf-8")).hexdigest()


def _measured_video_work(source):
    """The ingest probe records exact constant-rate count, dimensions and duration."""
    try:
        if source.kind != "video":
            return None
        m = source.metadata
        if m.get("decode_complete") is not True or m.get("codec") != "h264":
            return None
        width, height, count, fps_n, fps_d, dur_n, dur_d = (m[key] for key in
            ("width", "height", "frame_count", "fps_num", "fps_den", "duration_num", "duration_den"))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if any(type(x) is not int or not 0 < x <= 10**12 for x in (width, height, count, fps_n, fps_d, dur_n, dur_d)):
        return None
    if (width > DEFAULT_LIMITS.max_width or height > DEFAULT_LIMITS.max_height or width * height > DEFAULT_LIMITS.max_pixels
            or count > DEFAULT_LIMITS.max_frames or fps_n > DEFAULT_LIMITS.max_fps * fps_d
            or dur_n > DEFAULT_LIMITS.max_duration_seconds * dur_d or count * fps_d * dur_d != dur_n * fps_n):
        return None
    return width * height * count


def assess(validation, *, offline, envelope, bindings=(), bound_sources=None, planning_ceiling_cents=None):
    """Use only the output of validation against the appropriate service registry.

    A positive offline decision applies to the synthetic adapter only. A negative
    cost comparison is never a reservation, account balance or spending permit.
    """
    if not validation.valid or validation.quote is None:
        raise ValueError("A validated plan with a service-owned estimation profile is required")
    manifest = validation.manifest
    sources = bound_sources or {}
    source_frames = declared_pixel_frames = pixel_frames = narration_bytes = 0
    issues = []
    for index, shot in enumerate(manifest["shots"]):
        generation = shot["generation"]
        source_frames += generation["duration_frames"]
        declared = generation["duration_frames"] * generation["width"] * generation["height"]
        declared_pixel_frames += declared
        charge = declared
        if shot["id"] in bindings:
            measured = _measured_video_work(sources.get(shot["id"]))
            if measured is None:
                issues.append(ValidationIssue("SOURCE_WORK_UNVERIFIED", f"$.shots[{index}].generation",
                    "The selected video lacks usable source-work measurements.",
                    "Restore the original scoped measured asset, or select a supported measured source.", shot["id"]))
            else:
                # One input may be processed independently by multiple nodes.
                # Never net off a large input against a different smaller one.
                charge = max(declared, measured)
        pixel_frames += charge
    if pixel_frames > envelope.source_pixel_frames:
        issues.append(ValidationIssue("PLAN_SOURCE_WORK_LIMIT", "$.shots",
            "The full source footage exceeds the aggregate pixel-frame planning limit.",
            "Use less unused source footage or a supported smaller source size. Preserve the requested edit minimum."))
    for index, audio in enumerate(manifest["audio"]):
        if audio["kind"] != "narration":
            continue
        narration_bytes += len(audio["text"].encode("utf-8"))
        if offline and audio["id"] not in bindings:
            try:
                utterances(audio["text"])
            except MediaError as error:
                issues.append(ValidationIssue(error.code, f"$.audio[{index}].text",
                    "The local narration source exceeds its synthesis contract.",
                    "Split the narration into supported segments, or bind a measured recording.", audio["id"]))
    if narration_bytes > envelope.narration_utf8_bytes:
        issues.append(ValidationIssue("PLAN_NARRATION_BYTES_LIMIT", "$.audio",
            "The complete narration exceeds the aggregate text processing limit.",
            "Reduce unnecessary narration text before preparing this plan again."))
    floor = validation.quote.video_usd
    if not offline and floor is not None and planning_ceiling_cents is not None:
        # Integer comparison avoids rounding a sub-cent estimate down, regardless
        # of the caller's Decimal context. The dated rate is output-only.
        n, d = floor.as_integer_ratio()
        if n * 100 > planning_ceiling_cents * d:
            issues.append(ValidationIssue("VIDEO_COMPONENT_OVER_CEILING", "$.planning_ceiling_cents",
                "The documented video-output estimate alone exceeds the comparison ceiling.",
                "Revise the planned sources or reconsider your comparison ceiling. No spending was authorized."))
    return {
        "schema_version": CONTRACT,
        "scope": "synthetic_offline" if offline else "documented_planning_only",
        "resource_limits": asdict(envelope),
        "measured_video_input_limits": measured_input_limits(),
        "planned_work": {"source_frames": source_frames, "declared_source_pixel_frames": declared_pixel_frames,
                         "source_pixel_frames": pixel_frames,
                         "narration_utf8_bytes": narration_bytes},
        "video_output_estimate": validation.quote.to_dict(),
        "comparison_ceiling_cents": planning_ceiling_cents,
        "provider_exposure_cents": 0 if offline else None,
        "all_in_cost_cents": None, "local_cost_metered": False,
        "holds": [] if offline else ["ACCOUNT_EVIDENCE_REQUIRED", "ADAPTER_CONTRACT_REQUIRED",
                                     "COMPLETE_QUOTE_REQUIRED", "LIVE_REVIEW_REQUIRED"],
        "issues": [issue.to_dict() for issue in issues],
        "provider_dispatch_authorized": False,
    }

def assess_offline_revision(revision, envelope, *, validation=None, bound_sources=None):
    """Both generic and Director decisions consume the same verified local graph."""
    checked = validation or parse_and_validate_manifest(revision.manifest_json, capabilities=offline_profiles())
    if (revision.mode != "offline" or not checked.valid or checked.digest != revision.draft_digest
            or {key for key, _ in checked.capability_revisions} != {"fixture-video"}):
        return None
    # Source facts are resolved by the authenticated service, never by a request
    # body. A saved edit resolves *all* retained parent sources, even when the
    # parent node originally generated (rather than explicitly bound) an asset.
    bindings = {node.asset_id for node in revision.nodes if node.request.get("source_revision_id")}
    bindings.update(bound_sources or {})
    return assess(checked, offline=True, envelope=envelope, bindings=bindings, bound_sources=bound_sources)
