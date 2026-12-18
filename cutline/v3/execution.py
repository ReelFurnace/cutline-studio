"""Immutable, tenant-scoped offline execution graphs.

The compiler cannot authorize provider requests. A compiled graph is a local
execution contract, separate from the measured timeline created by its nodes.
"""
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Mapping

from .manifest import CapabilityProfile, Limits, ValidationIssue, parse_and_validate_manifest

EXECUTION_SCHEMA = "cutline.execution.v1"
COMPILER_VERSION = "offline-compiler-1"
QUIET_JOIN_MIX_PROFILE = "cutline.offline-quiet-narration-join.v1"
_QUIET_JOIN_PIN = "audio_mix_profile"


def quiet_join_mix_enabled(revision):
    """Only a persisted Render node from a scoped offline graph can opt in."""
    return any(node.node_id == "render:video" and node.kind == "render"
               and node.request.get(_QUIET_JOIN_PIN) == QUIET_JOIN_MIX_PROFILE for node in revision.nodes)

NODE_KINDS = frozenset(("video", "audio", "silence", "timeline", "render", "captions", "verify"))
_IDENTITY = re.compile(r"[a-zA-Z0-9_-]{1,100}\Z")
_REVISION = re.compile(r"asset_[a-f0-9]{32}\Z")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest_json(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class TrustedScope:
    """Created by authenticated application code, never from a request body."""

    account_id: str
    workspace_id: str

    def __post_init__(self):
        if any(not isinstance(x, str) or not _IDENTITY.fullmatch(x)
               for x in (self.account_id, self.workspace_id)):
            raise ValueError("Invalid trusted workspace scope.")

    def to_dict(self):
        return {"account_id": self.account_id, "workspace_id": self.workspace_id}


@dataclass(frozen=True)
class NodeSpec:
    node_id: str
    kind: str
    dependencies: tuple[str, ...]
    request_json: str
    asset_id: str
    artifact_kind: str
    extension: str

    @property
    def request(self):
        return json.loads(self.request_json)

    def to_dict(self):
        return {"node_id": self.node_id, "kind": self.kind,
                "dependencies": list(self.dependencies), "request": self.request,
                "asset_id": self.asset_id, "artifact_kind": self.artifact_kind,
                "extension": self.extension}


@dataclass(frozen=True)
class ExecutionRevision:
    revision_id: str
    digest: str
    schema_version: str
    mode: str
    scope: TrustedScope
    manifest_json: str
    nodes: tuple[NodeSpec, ...]
    capability_revisions: tuple[tuple[str, str], ...]
    limits_version: str
    draft_digest: str
    compiler_version: str = COMPILER_VERSION

    @property
    def manifest(self):
        return json.loads(self.manifest_json)

    def content(self):
        return {"schema_version": self.schema_version, "compiler_version": self.compiler_version,
                "mode": self.mode, "scope": self.scope.to_dict(), "manifest": self.manifest,
                "nodes": [node.to_dict() for node in self.nodes],
                "capability_revisions": dict(self.capability_revisions),
                "limits_version": self.limits_version, "draft_digest": self.draft_digest}

    def to_dict(self):
        return {**self.content(), "revision_id": self.revision_id, "digest": self.digest,
                "provider_dispatch_authorized": False, "production_qualified": False}

    def verify(self):
        if (self.schema_version != EXECUTION_SCHEMA or self.compiler_version != COMPILER_VERSION
                or self.mode != "offline" or self.digest != digest_json(self.content())
                or self.revision_id != "execution_" + self.digest):
            raise ValueError("Unsupported or modified execution revision.")
        if (not isinstance(self.scope, TrustedScope) or type(self.nodes) is not tuple
                or not 1 <= len(self.nodes) <= 128 or not isinstance(self.manifest, dict)
                or self.manifest.get("schema_version") != "cutline.v3" or self.manifest.get("stage") != "draft"):
            raise ValueError("Invalid persisted execution contract.")
        artifact_types = {"video": ("video", ".mp4"), "audio": ("audio", ".wav"),
                          "silence": ("json", ".json"), "timeline": ("json", ".json"),
                          "render": ("video", ".mp4"), "captions": ("captions", ".vtt"), "verify": ("json", ".json")}
        seen = set()
        assets = set()
        for node in self.nodes:
            if (node.kind not in NODE_KINDS or node.node_id in seen
                    or node.node_id in node.dependencies or not isinstance(node.node_id, str)
                    or not re.fullmatch(r"[a-z]+:[a-z][a-z0-9_-]{0,63}", node.node_id)
                    or not isinstance(node.asset_id, str) or not re.fullmatch(r"_?[a-z][a-z0-9_-]{0,63}", node.asset_id)
                    or node.asset_id in assets or (node.artifact_kind, node.extension) != artifact_types[node.kind]
                    or not isinstance(node.request, dict) or type(node.dependencies) is not tuple
                    or len(set(node.dependencies)) != len(node.dependencies)):
                raise ValueError("Invalid persisted execution graph.")
            if _QUIET_JOIN_PIN in node.request and (
                    self.scope.account_id != "owner"
                    or node.kind != "render" or node.node_id != "render:video"
                    or node.request != {"timeline_asset_id": "_timeline", _QUIET_JOIN_PIN: QUIET_JOIN_MIX_PROFILE}
                    or sum(item.get("kind") == "narration" for item in self.manifest["audio"]) < 2):
                raise ValueError("Invalid offline audio mix profile.")
            seen.add(node.node_id)
            assets.add(node.asset_id)
        if not self.nodes or any(dep not in seen for n in self.nodes for dep in n.dependencies):
            raise ValueError("Invalid persisted execution dependencies.")
        visited, active = set(), set()
        by_id = {n.node_id: n for n in self.nodes}
        def visit(node_id):
            if node_id in active:
                raise ValueError("Cyclic persisted execution graph.")
            if node_id in visited:
                return
            active.add(node_id)
            for dep in by_id[node_id].dependencies:
                visit(dep)
            active.remove(node_id)
            visited.add(node_id)
        for node_id in by_id:
            visit(node_id)
        return self

    @classmethod
    def from_dict(cls, data):
        required = {"schema_version", "compiler_version", "mode", "scope", "manifest", "nodes",
                    "capability_revisions", "limits_version", "draft_digest", "revision_id", "digest",
                    "provider_dispatch_authorized", "production_qualified"}
        if not isinstance(data, dict) or data.keys() != required:
            raise ValueError("Unsupported execution record fields.")
        if data["provider_dispatch_authorized"] is not False or data["production_qualified"] is not False:
            raise ValueError("Offline execution cannot authorize provider work.")
        if not isinstance(data["nodes"], list) or len(data["nodes"]) > 128:
            raise ValueError("Invalid saved node count.")
        nodes = []
        node_fields = {"node_id", "kind", "dependencies", "request", "asset_id", "artifact_kind", "extension"}
        for item in data["nodes"]:
            if not isinstance(item, dict) or item.keys() != node_fields:
                raise ValueError("Unsupported execution node fields.")
            if (not isinstance(item["dependencies"], list)
                    or any(not isinstance(x, str) for x in item["dependencies"])):
                raise ValueError("Invalid saved dependencies.")
            nodes.append(NodeSpec(item["node_id"], item["kind"], tuple(item["dependencies"]),
                                  canonical(item["request"]), item["asset_id"], item["artifact_kind"], item["extension"]))
        try:
            revision = cls(data["revision_id"], data["digest"], data["schema_version"], data["mode"],
                           TrustedScope(**data["scope"]), canonical(data["manifest"]), tuple(nodes),
                           tuple(sorted(data["capability_revisions"].items())), data["limits_version"],
                           data["draft_digest"], data["compiler_version"])
            return revision.verify()
        except (TypeError, KeyError, AttributeError) as exc:
            raise ValueError("The saved execution revision is invalid.") from exc


@dataclass(frozen=True)
class ExecutionCompilation:
    valid: bool
    revision: ExecutionRevision | None
    issues: tuple[ValidationIssue, ...]

    def to_dict(self):
        return {"valid": self.valid, "revision": self.revision.to_dict() if self.revision else None,
                "issues": [issue.to_dict() for issue in self.issues],
                "provider_dispatch_authorized": False, "production_qualified": False}


def offline_placement_issues(manifest):
    """Check the offline renderer's placement constraints on an otherwise valid draft."""
    issues = []
    # Draft coverage is checked as a set of intervals, but the measured
    # renderer consumes placements in their original array order. Do not sort
    # a saved graph or silently change the timing the author reviewed.
    for track, code in (("video", "VIDEO_PLACEMENT_ORDER"), ("audio", "AUDIO_PLACEMENT_ORDER")):
        placements = manifest["timeline"][track]
        for index in range(1, len(placements)):
            placement = placements[index]
            if placement["start_frame"] < placements[index - 1]["start_frame"]:
                issues.append(ValidationIssue(code, f"$.timeline.{track}[{index}].start_frame",
                    f"This {track} placement starts before the preceding placement in the list.",
                    f"Reorder the {track} placements by start frame without changing their timing.",
                    placement["id"]))
    # The draft may describe a source edit, but the current offline speech
    # adapter only places complete utterances. Video trims and silence are independent.
    narration = {item["id"] for item in manifest["audio"] if item["kind"] == "narration"}
    for index, placement in enumerate(manifest["timeline"]["audio"]):
        if placement["audio_id"] in narration and placement["source_in_frame"] != 0:
            issues.append(ValidationIssue("SPEECH_TRIM_UNVERIFIED", f"$.timeline.audio[{index}].source_in_frame",
                "The offline audio track cannot start partway through a narration source.",
                "Use the whole utterance from source frame 0, or keep the trimmed version as a creative draft.",
                placement["id"]))
    return issues


def compile_execution(payload: str | bytes, *, capabilities: Mapping[str, CapabilityProfile],
                      scope: TrustedScope, mode="offline", limits=Limits(),
                      asset_bindings: Mapping[str, str] | None = None,
                      quiet_joins: bool = False) -> ExecutionCompilation:
    """Compile named local nodes after strict draft validation.

    An opaque binding is resolved by V3Store before admission and checksum-
    verified again by the worker. Callers cannot provide trusted measurements.
    """
    if not isinstance(scope, TrustedScope):
        raise ValueError("A trusted authenticated workspace is required.")
    issues = []
    if mode != "offline":
        issues.append(ValidationIssue("LIVE_EXECUTION_DISABLED", "$.mode",
            "Live execution has not been qualified for this worker.",
            "Use explicit offline mode or complete the provider release gates."))
    result = parse_and_validate_manifest(payload, capabilities=capabilities, limits=limits)
    if not result.valid:
        return ExecutionCompilation(False, None, tuple(issues) + result.issues)
    manifest = result.manifest
    bindings = {} if asset_bindings is None else asset_bindings
    source_ids = {item["id"] for item in manifest["shots"]} | {
        item["id"] for item in manifest["audio"] if item["kind"] == "narration"}
    if (not isinstance(bindings, Mapping) or any(key not in source_ids for key in bindings)
            or any(not isinstance(value, str) or not _REVISION.fullmatch(value) for value in bindings.values())):
        issues.append(ValidationIssue("INVALID_ASSET_BINDING", "$.asset_bindings",
            "Bindings must identify declared motion or narration sources and saved asset revisions.",
            "Select an existing asset in this workspace; do not submit paths or measurements."))
    # The first local adapter makes moving test footage; it cannot implement
    # provider subject/first/last-frame conditioning or claim continuity quality.
    for shot in manifest["shots"]:
        if shot["generation"]["reference_asset_ids"]:
            issues.append(ValidationIssue("OFFLINE_CONDITIONING_UNSUPPORTED", "$.shots",
                "The offline moving-media adapter does not implement reference conditioning.",
                "Keep this plan as a draft until a tested conditioning adapter is available.", shot["id"]))
    issues.extend(offline_placement_issues(manifest))
    if issues:
        return ExecutionCompilation(False, None, tuple(issues))

    logical_nodes = {item["id"]: "video:" + item["id"] for item in manifest["shots"]}
    logical_nodes.update({item["id"]: ("audio:" if item["kind"] == "narration" else "silence:") + item["id"]
                          for item in manifest["audio"]})
    nodes = []
    for shot in manifest["shots"]:
        request = {"shot": shot, "provenance": "synthetic_offline"}
        if shot["id"] in bindings:
            request["source_revision_id"] = bindings[shot["id"]]
        nodes.append(NodeSpec(logical_nodes[shot["id"]], "video",
            tuple(logical_nodes[d] for d in shot["depends_on"]), canonical(request), shot["id"], "video", ".mp4"))
    for audio in manifest["audio"]:
        kind = "audio" if audio["kind"] == "narration" else "silence"
        request = {"audio": audio, "voice": "offline-flite-slt", "provenance": "synthetic_offline"}
        if audio["id"] in bindings:
            request["source_revision_id"] = bindings[audio["id"]]
        nodes.append(NodeSpec(logical_nodes[audio["id"]], kind,
            tuple(logical_nodes[d] for d in audio["depends_on"]), canonical(request), audio["id"],
            "audio" if kind == "audio" else "json", ".wav" if kind == "audio" else ".json"))
    sources = tuple(node.node_id for node in nodes)
    render_request = {"timeline_asset_id": "_timeline"}
    if (quiet_joins is True and scope.account_id == "owner"
            and sum(node.kind == "audio" for node in nodes) >= 2):
        render_request[_QUIET_JOIN_PIN] = QUIET_JOIN_MIX_PROFILE
    nodes.extend((
        NodeSpec("compile:timeline", "timeline", sources, canonical({"schema_version": "cutline.timeline.v1"}),
                 "_timeline", "json", ".json"),
        NodeSpec("render:video", "render", ("compile:timeline",), canonical(render_request),
                 "_render", "video", ".mp4"),
        NodeSpec("render:captions", "captions", ("compile:timeline",), canonical({"timeline_asset_id": "_timeline"}),
                 "_captions", "captions", ".vtt"),
        NodeSpec("verify:export", "verify", ("render:video", "render:captions"), canonical({
            "render_asset_id": "_render", "timeline_asset_id": "_timeline", "captions_asset_id": "_captions"}),
                 "_verification", "json", ".json"),
    ))
    content = {"schema_version": EXECUTION_SCHEMA, "compiler_version": COMPILER_VERSION,
               "mode": mode, "scope": scope.to_dict(), "manifest": manifest,
               "nodes": [n.to_dict() for n in nodes], "capability_revisions": dict(result.capability_revisions),
               "limits_version": result.limits_version, "draft_digest": result.digest}
    digest = digest_json(content)
    revision = ExecutionRevision("execution_" + digest, digest, EXECUTION_SCHEMA, mode, scope,
                                 canonical(manifest), tuple(nodes), result.capability_revisions,
                                 result.limits_version, result.digest)
    return ExecutionCompilation(True, revision.verify(), ())
