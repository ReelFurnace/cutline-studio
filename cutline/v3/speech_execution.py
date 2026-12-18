"""Trusted opt-in V3 compiler/reader for pinned synthetic speech fixtures.

The default compiler module is byte-pinned by the Director journal and remains
unchanged. An older reader rejects this distinct compiler pin instead of
silently replaying a voice request without its required speech controls.
"""
from dataclasses import replace

from .execution import (COMPILER_VERSION, ExecutionCompilation, ExecutionRevision,
                        canonical, compile_execution, digest_json)
from .long_silent_execution import LONG_SILENT_COMPILER, LongSilentRevision
from .manifest import Limits, ValidationIssue
from .quiet_join_execution import QUIET_JOIN_COMPILER, read_ordinary_revision
from .media_probe import MediaError
from .speech import (CAPTION_COMPILER_VERSION, CAPTION_METHOD, SPEECH_COMPILERS, SPEECH_COMPILER_VERSION,
                     VOICE, compile_speech, verify_speech)

SUPPORTED_COMPILERS = SPEECH_COMPILERS | {COMPILER_VERSION, LONG_SILENT_COMPILER, QUIET_JOIN_COMPILER}
_CAPTION_TIMELINE = {"schema_version": "cutline.timeline.v1", "caption_method": CAPTION_METHOD}


def _envelope(target, original, nodes, compiler_version):
    content = original.content()
    content["nodes"] = [node.to_dict() for node in nodes]
    content["compiler_version"] = compiler_version
    digest = digest_json(content)
    return target("execution_" + digest, digest, original.schema_version, original.mode, original.scope,
        original.manifest_json, nodes, original.capability_revisions, original.limits_version,
        original.draft_digest, compiler_version)


class PinnedSpeechRevision(ExecutionRevision):
    def verify(self):
        if (self.compiler_version not in SPEECH_COMPILERS or self.digest != digest_json(self.content())
                or self.revision_id != "execution_" + self.digest):
            raise ValueError("Unsupported or modified pinned speech revision.")
        # Reuse the original graph/envelope checks without changing the
        # historical compiler pin or hash. The persisted revision is above,
        # never this ephemeral validation projection.
        _envelope(ExecutionRevision, self, self.nodes, COMPILER_VERSION).verify()
        if self.compiler_version == CAPTION_COMPILER_VERSION:
            timelines = [node for node in self.nodes if node.kind == "timeline"]
            if (len(timelines) != 1 or timelines[0].node_id != "compile:timeline"
                    or timelines[0].asset_id != "_timeline"
                    or timelines[0].request != _CAPTION_TIMELINE):
                raise ValueError("The pinned caption method is missing or unsupported.")
        definitions = {item["id"]: item for item in self.manifest["audio"] if item["kind"] == "narration"}
        seen = set()
        for node in self.nodes:
            request = node.request
            if node.kind != "audio":
                if "speech" in request:
                    raise ValueError("Only narration can contain a pinned speech request.")
                continue
            expected = definitions.get(node.asset_id)
            if (expected is None or node.node_id != "audio:" + node.asset_id
                    or canonical(request.get("audio")) != canonical(expected)
                    or request.get("provenance") != "synthetic_offline" or request.get("voice") != VOICE
                    or set(request) - {"audio", "voice", "provenance", "source_revision_id", "speech"}):
                raise ValueError("The pinned speech node does not match its manifest.")
            verify_speech(request.get("speech"), audio_id=node.asset_id, text=expected["text"])
            seen.add(node.asset_id)
        if seen != definitions.keys():
            raise ValueError("The pinned graph is missing a narration source.")
        return self


def read_supported_revision(document):
    if type(document) is dict and document.get("compiler_version") == LONG_SILENT_COMPILER:
        return LongSilentRevision.from_dict(document)
    if type(document) is dict and isinstance(document.get("compiler_version"), str) and document["compiler_version"] in SPEECH_COMPILERS:
        return PinnedSpeechRevision.from_dict(document)
    return read_ordinary_revision(document)


def compile_pinned_speech(payload, *, capabilities, scope, limits=Limits(), asset_bindings=None, caption_evidence=False):
    """Produce a local fixture revision; this is not a public API or paid quote."""
    if type(caption_evidence) is not bool:
        raise ValueError("A boolean caption fixture choice is required.")
    original = compile_execution(payload, capabilities=capabilities, scope=scope,
                                 limits=limits, asset_bindings=asset_bindings)
    if not original.valid:
        return original
    revision = original.revision
    audio_index = {item["id"]: index for index, item in enumerate(revision.manifest["audio"])}
    nodes, issues = [], []
    for node in revision.nodes:
        if node.kind == "timeline" and caption_evidence:
            node = replace(node, request_json=canonical(_CAPTION_TIMELINE))
        if node.kind == "audio":
            request = node.request
            try:
                request["speech"] = compile_speech(node.asset_id, request["audio"]["text"])
            except MediaError as error:
                issues.append(ValidationIssue(error.code, f"$.audio[{audio_index[node.asset_id]}].text",
                    error.message, error.action, node.asset_id))
            else:
                node = replace(node, request_json=canonical(request))
        nodes.append(node)
    if issues:
        return ExecutionCompilation(False, None, tuple(issues))
    version = CAPTION_COMPILER_VERSION if caption_evidence else SPEECH_COMPILER_VERSION
    pinned = _envelope(PinnedSpeechRevision, revision, tuple(nodes), version)
    return ExecutionCompilation(True, pinned.verify(), ())
