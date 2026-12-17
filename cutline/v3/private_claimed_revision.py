"""Immutable compiler identity for the owner-only offline native export rehearsal."""
from .execution import ExecutionRevision, digest_json
from .manifest import Limits
from .speech import CAPTION_COMPILER_VERSION
from .speech_execution import PinnedSpeechRevision, _envelope, compile_pinned_speech

CLAIMED_EXPORT_COMPILER = "offline-native-claimed-caption-1"


class PrivateClaimedRevision(ExecutionRevision):
    def verify(self):
        if (self.compiler_version != CLAIMED_EXPORT_COMPILER or self.mode != "offline"
                or self.scope.account_id != "owner" or self.scope.workspace_id != "default"
                or self.digest != digest_json(self.content())
                or self.revision_id != "execution_" + self.digest):
            raise ValueError("Unsupported or modified private claimed-export revision.")
        # Validate the fixed original caption graph without replacing the saved
        # compiler identity or the digest used to materialize real attempts.
        _envelope(PinnedSpeechRevision, self, self.nodes, CAPTION_COMPILER_VERSION).verify()
        manifest = self.manifest
        if (len(manifest["shots"]) not in range(2, 6)
                or any(item["kind"] != "silence" for item in manifest["audio"])
                or any(node.kind == "audio" for node in self.nodes)
                or any(node.kind in {"timeline", "render", "captions", "verify"} and
                       "source_revision_id" in node.request for node in self.nodes)):
            raise ValueError("The private claimed export requires locally generated silent output and captions.")
        return self


def compile_private_claimed_export(payload, *, capabilities, scope, limits=Limits(), asset_bindings=None):
    """Compile a private owner fixture; ordinary API admission does not call this."""
    result = compile_pinned_speech(payload, capabilities=capabilities, scope=scope, limits=limits,
                                   asset_bindings=asset_bindings, caption_evidence=True)
    if not result.valid:
        return result
    from dataclasses import replace

    revision = _envelope(PrivateClaimedRevision, result.revision, result.revision.nodes,
                         CLAIMED_EXPORT_COMPILER).verify()
    return replace(result, revision=revision)
