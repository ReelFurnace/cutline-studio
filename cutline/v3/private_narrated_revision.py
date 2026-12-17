"""Trusted native-speech claim compiler. No ordinary reader or renderer."""
from dataclasses import replace

from .execution import ExecutionRevision, digest_json
from .manifest import Limits
from .speech import CAPTION_COMPILER_VERSION
from .speech_execution import PinnedSpeechRevision, _envelope, compile_pinned_speech

NARRATED_EXPORT_COMPILER = "offline-native-narrated-claim-caption-1"


class PrivateNarratedRevision(ExecutionRevision):
    def verify(self):
        if (self.compiler_version != NARRATED_EXPORT_COMPILER or self.mode != "offline"
                or (self.scope.account_id, self.scope.workspace_id) != ("owner", "default")
                or self.digest != digest_json(self.content())
                or self.revision_id != "execution_" + self.digest):
            raise ValueError("Unsupported or modified private narrated revision.")
        _envelope(PinnedSpeechRevision, self, self.nodes, CAPTION_COMPILER_VERSION).verify()
        graph = {node.asset_id: node for node in self.nodes}
        if (not 2 <= len(self.manifest["shots"]) <= 5
                or not 450 <= self.manifest["timeline"]["duration_frames"] <= 1800
                or sum(node.kind == "audio" for node in self.nodes) != 1
                or any(node.kind in {"audio", "timeline", "render", "captions", "verify"} and
                       "source_revision_id" in node.request for node in self.nodes)
                or not {"_timeline", "_captions", "_render", "_verification"} <= graph.keys()
                or graph["_render"].dependencies != (graph["_timeline"].node_id, graph["_captions"].node_id)
                or graph["_captions"].dependencies != (graph["_timeline"].node_id,)
                or graph["_verification"].dependencies != (graph["_render"].node_id, graph["_captions"].node_id)):
            raise ValueError("The private narrated graph needs real pinned speech, timeline and completed captions.")
        return self


def compile_private_narrated_export(payload, *, capabilities, scope, limits=Limits(), asset_bindings=None):
    result = compile_pinned_speech(payload, capabilities=capabilities, scope=scope, limits=limits,
                                   asset_bindings=asset_bindings, caption_evidence=True)
    if not result.valid:
        return result
    graph = {node.asset_id: node.node_id for node in result.revision.nodes}
    nodes = tuple(replace(node, dependencies=(graph["_timeline"], graph["_captions"]))
                  if node.asset_id == "_render" else node for node in result.revision.nodes)
    revision = _envelope(PrivateNarratedRevision, result.revision, nodes, NARRATED_EXPORT_COMPILER).verify()
    return replace(result, revision=revision)
