"""Versioned ordinary offline graph pin; the historical compiler stays unchanged."""
from dataclasses import replace

from .execution import COMPILER_VERSION, ExecutionCompilation, ExecutionRevision, canonical, compile_execution, digest_json

QUIET_JOIN_COMPILER = "offline-quiet-join-1"
QUIET_JOIN_MIX_PROFILE = "cutline.offline-quiet-narration-join.v1"
_RENDER_REQUEST = {"timeline_asset_id": "_timeline"}
_QUIET_REQUEST = {**_RENDER_REQUEST, "audio_mix_profile": QUIET_JOIN_MIX_PROFILE}


def _envelope(target, original, nodes, version):
    content = {**original.content(), "compiler_version": version, "nodes": [node.to_dict() for node in nodes]}
    digest = digest_json(content)
    return target("execution_" + digest, digest, original.schema_version, original.mode, original.scope,
                  original.manifest_json, nodes, original.capability_revisions, original.limits_version,
                  original.draft_digest, version)


class QuietJoinRevision(ExecutionRevision):
    def verify(self):
        render = [node for node in self.nodes if node.kind == "render"]
        if (self.compiler_version != QUIET_JOIN_COMPILER or self.scope.account_id != "owner"
                or self.digest != digest_json(self.content()) or self.revision_id != "execution_" + self.digest
                or len(render) != 1 or render[0].node_id != "render:video" or render[0].asset_id != "_render"
                or render[0].request != _QUIET_REQUEST
                or sum(node.kind == "audio" for node in self.nodes) < 2
                or any("audio_mix_profile" in node.request for node in self.nodes if node.kind != "render")):
            raise ValueError("Unsupported or modified quiet-join execution.")
        # Validate an ephemeral historical projection. The saved version, node
        # hashes and graph are distinct, and a predecessor must reject them.
        nodes = tuple(replace(node, request_json=canonical(_RENDER_REQUEST)) if node is render[0]
                      else node for node in self.nodes)
        _envelope(ExecutionRevision, self, nodes, COMPILER_VERSION).verify()
        return self


def quiet_join_mix_enabled(revision):
    return revision.compiler_version == QUIET_JOIN_COMPILER


def read_ordinary_revision(document):
    if type(document) is dict and document.get("compiler_version") == QUIET_JOIN_COMPILER:
        return QuietJoinRevision.from_dict(document)
    return ExecutionRevision.from_dict(document)


def compile_ordinary_execution(*args, quiet_joins=False, **kwargs):
    compiled = compile_execution(*args, **kwargs)
    if (not compiled.valid or quiet_joins is not True or compiled.revision.scope.account_id != "owner"
            or sum(node.kind == "audio" for node in compiled.revision.nodes) < 2):
        return compiled
    original = compiled.revision
    nodes = tuple(replace(node, request_json=canonical(_QUIET_REQUEST)) if node.kind == "render"
                  else node for node in original.nodes)
    revision = _envelope(QuietJoinRevision, original, nodes, QUIET_JOIN_COMPILER)
    return ExecutionCompilation(True, revision.verify(), ())
