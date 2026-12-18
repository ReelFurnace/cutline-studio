"""Exact actionable private gain execution, separate from its parked request."""
from dataclasses import replace
import json

from ..db import Conflict
from .execution import EXECUTION_SCHEMA, ExecutionRevision, NodeSpec, TrustedScope, canonical, digest_json
from .private_gain_revision import (GAIN_COMPILER, PrivateGainRevision, _guard_gain_parent_rows, _is,
                                    _BYTE_LIMITS, _OUTPUTS, _ID, _SHA, is_parked_gain_admission)
from .private_gain_vault import existing_private_gain_assets, require_separate_gain_vault


GAIN_EXEC_COMPILER = "offline-native-narration-gain-execution-1"
NORMALIZATION_COMPILER = "offline-native-narration-normalization-execution-1"
_NORMALIZATION_SCHEMA = "cutline.private-normalization-execution.v1"
_NORMALIZATION_LIMITS = "offline-native-narration-normalization-execution-limits-1"
_NORMALIZATION_TRIAL = "cutline.private-narration-normalization.trial-v1"
_METER = "ffmpeg-ebur128-exact-clock-v1"
_SCOPE = TrustedScope("owner", "default")
_SCHEMA = "cutline.private-gain-execution.v1"
_LIMITS = "offline-native-narration-gain-execution-limits-1"


def _nodes(manifest):
    request = canonical({"schema_version": _SCHEMA, "basis_sha256": digest_json(manifest)})
    return (NodeSpec("render:gain_child", "render", (), request, "_render", "video", ".mp4"),
            NodeSpec("verify:gain_child", "verify", ("render:gain_child",), request, "_verification", "json", ".json"))


class PrivateGainExecutionRevision(ExecutionRevision):
    def verify(self):
        m = self.manifest
        if (self.schema_version != EXECUTION_SCHEMA or self.mode != "offline" or self.scope != _SCOPE
                or self.compiler_version != GAIN_EXEC_COMPILER or self.capability_revisions != ()
                or self.limits_version != _LIMITS or type(m) is not dict
                or set(m) != {"schema_version", "parked_run_id", "parked_execution_sha256"}
                or m["schema_version"] != _SCHEMA or not _is(m["parked_run_id"], _ID)
                or not _is(m["parked_execution_sha256"], _SHA) or self.draft_digest != m["parked_execution_sha256"]
                or self.manifest_json != canonical(m) or self.nodes != _nodes(m)
                or self.digest != digest_json(self.content()) or self.revision_id != "execution_" + self.digest):
            raise ValueError("The private gain execution envelope changed.")
        return self


def _normalization_nodes(manifest):
    request = canonical({"schema_version": _NORMALIZATION_SCHEMA, "basis_sha256": digest_json(manifest)})
    return (NodeSpec("render:normalized_narration", "render", (), request, "_render", "video", ".mp4"),
            NodeSpec("verify:normalized_narration", "verify", ("render:normalized_narration",), request,
                     "_verification", "json", ".json"))


class PrivateNormalizationRevision(ExecutionRevision):
    def verify(self):
        m = self.manifest
        if (self.schema_version != EXECUTION_SCHEMA or self.mode != "offline" or self.scope != _SCOPE
                or self.compiler_version != NORMALIZATION_COMPILER or self.capability_revisions != ()
                or self.limits_version != _NORMALIZATION_LIMITS or type(m) is not dict
                or set(m) != {"schema_version", "parked_run_id", "parked_execution_sha256", "policy", "meter"}
                or m["schema_version"] != _NORMALIZATION_SCHEMA or not _is(m["parked_run_id"], _ID)
                or m["policy"] != _NORMALIZATION_TRIAL or m["meter"] != _METER
                or not _is(m["parked_execution_sha256"], _SHA) or self.draft_digest != m["parked_execution_sha256"]
                or self.manifest_json != canonical(m) or self.nodes != _normalization_nodes(m)
                or self.digest != digest_json(self.content()) or self.revision_id != "execution_" + self.digest):
            raise ValueError("The private normalization execution envelope changed.")
        return self


def require_parked_gain_predecessor(cx, root, revision):
    """Same-connection, DB-only guard for an actual writer/claim."""
    require_separate_gain_vault(cx, root)
    m = revision.manifest
    row = cx.execute("SELECT e.document,e.digest,r.request_digest FROM v3_runs r "
                     "JOIN v3_execution_revisions e ON e.id=r.revision_id WHERE r.id=?",
                     (m["parked_run_id"],)).fetchone()
    if (row is None or row["digest"] != m["parked_execution_sha256"] or row["request_digest"] != row["digest"]
            or not is_parked_gain_admission(cx, m["parked_run_id"])):
        raise Conflict("The exact parked gain predecessor is unavailable.")
    parked = PrivateGainRevision.from_dict(json.loads(row["document"]))
    _guard_gain_parent_rows(cx, parked, root=root)
    return parked


def require_parked_gain_bytes(assets, parked):
    """Last bounded no-follow recheck using the caller's pinned SQLite snapshot."""
    pins = [(pin, _OUTPUTS[name][1]) for name, pin in parked.manifest["inputs"].items()]
    pins.extend((pin, "video") for pin in parked.manifest["source_video"])
    for pin, kind in pins:
        artifact = assets.get(pin["revision_id"])
        if (artifact.kind != kind or artifact.provenance != "synthetic_offline"
                or artifact.sha256 != pin["sha256"] or artifact.size_bytes != pin["size_bytes"]
                or type(artifact.size_bytes) is not int or not 0 < artifact.size_bytes <= _BYTE_LIMITS[kind]):
            raise Conflict("The exact retained gain inputs changed.")
        assets.path(artifact, verify=True)


def parked_asset_reader(execution_store, expected_compiler=GAIN_EXEC_COMPILER):
    from .store import V3Store

    if (type(execution_store) is not V3Store
            or expected_compiler not in (GAIN_EXEC_COMPILER, NORMALIZATION_COMPILER)
            or execution_store._private_compiler != expected_compiler):
        raise Conflict("The private gain execution reader is not enabled.")
    return existing_private_gain_assets(V3Store(execution_store.legacy, execution_store.scope, initialize=False,
                                                private_gain_admission=True))


def _parked_binding(parked_run_id, execution_store, expected_compiler):
    from .private_gain_revision import compile_private_gain_execution

    if not _is(parked_run_id, _ID):
        raise Conflict("The exact parked gain predecessor is unavailable.")
    assets = parked_asset_reader(execution_store, expected_compiler)
    parked = assets.store.load_revision(parked_run_id)
    if type(parked) is not PrivateGainRevision or parked.compiler_version != GAIN_COMPILER:
        raise Conflict("The exact parked gain predecessor is unavailable.")
    parent = parked.manifest["parent"]
    actual = compile_private_gain_execution(parent_run_id=parent["run_id"], parent_verify_attempt_id=parent["attempt_id"],
        parent_receipt_sha256=parent["receipt_sha256"], asset_store=assets)
    if actual != parked:
        raise Conflict("The exact original gain parent changed.")
    return parked


def _confirm_revision(revision, parked, execution_store):
    with execution_store.tx(False) as cx:
        if require_parked_gain_predecessor(cx, execution_store.root, revision) != parked:
            raise Conflict("The exact parked gain predecessor changed.")
    return revision


def compile_private_gain_render_revision(parked_run_id, *, execution_store):
    parked = _parked_binding(parked_run_id, execution_store, GAIN_EXEC_COMPILER)
    m = {"schema_version": _SCHEMA, "parked_run_id": parked_run_id, "parked_execution_sha256": parked.digest}
    candidate = PrivateGainExecutionRevision("", "", EXECUTION_SCHEMA, "offline", _SCOPE, canonical(m),
        _nodes(m), (), _LIMITS, parked.digest, GAIN_EXEC_COMPILER)
    digest = digest_json(candidate.content())
    revision = replace(candidate, revision_id="execution_" + digest, digest=digest).verify()
    return _confirm_revision(revision, parked, execution_store)


def compile_private_normalization_revision(parked_run_id, *, execution_store):
    parked = _parked_binding(parked_run_id, execution_store, NORMALIZATION_COMPILER)
    m = {"schema_version": _NORMALIZATION_SCHEMA, "parked_run_id": parked_run_id,
         "parked_execution_sha256": parked.digest, "policy": _NORMALIZATION_TRIAL, "meter": _METER}
    candidate = PrivateNormalizationRevision("", "", EXECUTION_SCHEMA, "offline", _SCOPE, canonical(m),
        _normalization_nodes(m), (), _NORMALIZATION_LIMITS, parked.digest, NORMALIZATION_COMPILER)
    digest = digest_json(candidate.content())
    revision = replace(candidate, revision_id="execution_" + digest, digest=digest).verify()
    return _confirm_revision(revision, parked, execution_store)
