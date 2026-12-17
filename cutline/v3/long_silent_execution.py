"""Distinct opt-in app compiler for the verified long-silence native profile."""
from dataclasses import replace
import json

from .execution import ExecutionCompilation, ExecutionRevision, canonical, compile_execution, digest_json
from .manifest import Limits, ValidationIssue
from .registry import offline_profiles

LONG_SILENT_COMPILER = "offline-long-silent-1"
LONG_SILENT_TIMELINE = "cutline.timeline.long-silent.v1"
PROFILE = "long-silent-1801-1830-v1"
LIMITS = replace(Limits(), maximum_product_frames=1830, version="cutline.long-silent-1830.1")


def requests_long_silent(manifest):
    if type(manifest) is not dict:
        return False
    timeline, policy = manifest.get("timeline"), manifest.get("duration_policy")
    def over(value):
        return type(value) is int and value > 1800
    return (type(timeline) is dict and over(timeline.get("duration_frames"))
            or type(policy) is dict and over(policy.get("minimum_frames")))


def _issue():
    return ExecutionCompilation(False, None, (ValidationIssue("LONG_SILENT_PROFILE", "$.timeline",
        "The private offline long-render profile only supports 1,801–1,830 frames, minimum-only, exact cuts and full silence.",
        "Use five distinct supported motion clips with one silent track; keep narration, captions, overlaps and imports out of this profile.",
        None),))


class LongSilentRevision(ExecutionRevision):
    def verify(self):
        rebuilt = compile_long_silent(self.manifest, scope=self.scope)
        if not rebuilt.valid or rebuilt.revision != self:
            raise ValueError("The private long-silence execution cannot be reproduced.")
        return self


def compile_long_silent(manifest, *, scope):
    try:
        if type(manifest) is not dict or manifest.get("assets") != []:
            return _issue()
        doc = json.loads(canonical(manifest))
        timeline, policy = doc["timeline"], doc["duration_policy"]
        total, floor = timeline["duration_frames"], policy["minimum_frames"]
        if (type(total) is not int or type(floor) is not int or not 1801 <= floor <= total <= 1830
                or policy != {"minimum_frames": floor, "target_frames": None, "maximum_frames": None}
                or type(doc["shots"]) is not list or len(doc["shots"]) != 5
                or type(timeline["video"]) is not list or len(timeline["video"]) != len(doc["shots"])
                or type(doc["audio"]) is not list or len(doc["audio"]) != 1
                or type(timeline["audio"]) is not list or len(timeline["audio"]) != 1):
            return _issue()
        silent, slot = doc["audio"][0], timeline["audio"][0]
        if (silent["kind"] != "silence" or silent["text"] != "" or silent["depends_on"] != []
                or silent["measured_duration_frames"] is not None or silent["planned_duration_frames"] != total
                or slot["source_in_frame"] != 0 or slot["start_frame"] != 0
                or slot["duration_frames"] != total or slot["audio_id"] != silent["id"]
                or any(s["generation"]["capability_id"] != "fixture-video"
                       or s["generation"]["mode"] != "text_to_video" or s["generation"]["reference_asset_ids"] != []
                       or s["repeat_of"] is not None for s in doc["shots"])):
            return _issue()
        if len({p["shot_id"] for p in timeline["video"]}) != len(doc["shots"]):
            return _issue()
        # The original draft parser still expects bounded target/max fields.
        # Use an ephemeral validation projection only: neither value is saved
        # or represented as a user duration choice. Resource limit remains 1830.
        doc["duration_policy"] = {"minimum_frames": floor, "target_frames": total, "maximum_frames": total}
        compiled = compile_execution(canonical(doc), capabilities=offline_profiles(), scope=scope, limits=LIMITS)
        if not compiled.valid:
            return compiled
        original = compiled.revision
        persisted = original.manifest
        persisted["duration_policy"] = policy
        nodes = tuple(replace(node, request_json=canonical({**node.request, "long_silent_profile": PROFILE}))
                      if node.kind in {"timeline", "render", "captions", "verify"} else node
                      for node in original.nodes)
        content = {**original.content(), "manifest": persisted, "compiler_version": LONG_SILENT_COMPILER,
                   "nodes": [node.to_dict() for node in nodes],
                   "draft_digest": digest_json({"validated_draft": original.draft_digest,
                                                  "duration_intent": policy, "profile": PROFILE})}
        pinned = digest_json(content)
        result = LongSilentRevision("execution_" + pinned, pinned, original.schema_version, "offline", scope,
                 canonical(persisted), nodes, original.capability_revisions, original.limits_version,
                 content["draft_digest"], LONG_SILENT_COMPILER)
        return ExecutionCompilation(True, result, ())
    except (TypeError, ValueError, KeyError, IndexError, RecursionError):
        return _issue()
