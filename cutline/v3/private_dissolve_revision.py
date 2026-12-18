"""Immutable admission descriptor for one private offline native dissolve."""
from dataclasses import replace
import re

from ..db import Conflict
from .execution import EXECUTION_SCHEMA, ExecutionRevision, NodeSpec, TrustedScope, canonical, digest_json


DISSOLVE_COMPILER = "offline-native-dissolve-claim-1"
DISSOLVE_MANIFEST = "cutline.private-dissolve-manifest.v1"
_DISSOLVE_NODE = "cutline.private-dissolve-node.v1"
_LIMITS = "offline-native-dissolve-limits-1"
_SCOPE = TrustedScope("owner", "default")
_REVISION = re.compile(r"asset_[a-f0-9]{32}\Z")
_SHA256 = re.compile(r"[a-f0-9]{64}\Z")


def _valid(value, regex):
    return type(value) is str and bool(regex.fullmatch(value))


def _pin(value):
    return (type(value) is dict and set(value) == {"revision_id", "sha256", "size_bytes"}
            and _valid(value["revision_id"], _REVISION) and _valid(value["sha256"], _SHA256)
            and type(value["size_bytes"]) is int and 0 < value["size_bytes"] <= 134_217_728)


def _graph(document):
    request = {"schema_version": _DISSOLVE_NODE, "edit_sha256": document["measured_edit"]["sha256"],
               "recipe_sha256": document["recipe_sha256"]}
    measured = "timeline:retained_edit"
    left, right = "video:left", "video:right"
    timeline, captions, render, verify = "timeline:dissolve", "captions:dissolve", "render:dissolve", "verify:dissolve"

    def make(node, kind, deps, asset, media, suffix, source=None):
        args = request if source is None else {**request, "source_revision_id": source["revision_id"]}
        return NodeSpec(node, kind, deps, canonical(args), asset, media, suffix)

    return (make(measured, "timeline", (), "_measured_edit", "json", ".json", document["measured_edit"]),
            make(left, "video", (), "left", "video", ".mp4", document["sources"][0]),
            make(right, "video", (), "right", "video", ".mp4", document["sources"][1]),
            make(timeline, "timeline", (measured, left, right), "_timeline", "json", ".json"),
            make(captions, "captions", (timeline,), "_captions", "captions", ".vtt"),
            make(render, "render", (timeline, captions), "_render", "video", ".mp4"),
            make(verify, "verify", (render, captions), "_verification", "json", ".json"))


class PrivateDissolveRevision(ExecutionRevision):
    def verify(self):
        from .hard_cut_commands import PRIVATE_DISSOLVE_PROFILE
        from .measured_edit import MAX_DOCUMENT_BYTES

        doc = self.manifest
        if (self.schema_version != EXECUTION_SCHEMA or self.compiler_version != DISSOLVE_COMPILER
                or self.scope != _SCOPE or self.mode != "offline" or self.capability_revisions != ()
                or self.limits_version != _LIMITS or type(doc) is not dict
                or set(doc) != {"schema_version", "profile", "measured_edit", "sources", "recipe_sha256",
                                "duration_frames", "overlap_frames", "source_placements"}
                or doc["schema_version"] != DISSOLVE_MANIFEST or doc["profile"] != PRIVATE_DISSOLVE_PROFILE
                or not _pin(doc["measured_edit"]) or doc["measured_edit"]["size_bytes"] > MAX_DOCUMENT_BYTES
                or type(doc["sources"]) is not list or len(doc["sources"]) != 2
                or not all(_pin(source) for source in doc["sources"])
                or len({p["revision_id"] for p in [doc["measured_edit"], *doc["sources"]]}) != 3
                or not _valid(doc["recipe_sha256"], _SHA256)
                or _strict_integer(doc["duration_frames"]) != 450 or _strict_integer(doc["overlap_frames"]) != 10
                or not _placements(doc["source_placements"])
                or self.draft_digest != doc["measured_edit"]["sha256"]
                or self.manifest_json != canonical(doc) or self.nodes != _graph(doc)
                or self.digest != digest_json(self.content()) or self.revision_id != "execution_" + self.digest):
            raise ValueError("The private dissolve compiler cannot verify this exact offline execution.")
        return self


def _strict_integer(value):
    return value if type(value) is int else None


def _placements(value):
    return (type(value) is list and len(value) == 2
            and all(type(pair) is list and len(pair) == 2 and all(type(v) is int for v in pair) for pair in value)
            and value == [[0, 230], [220, 450]])


def _row_pin(asset):
    return {"revision_id": asset.revision_id, "sha256": asset.sha256, "size_bytes": asset.size_bytes}


def _guard_dissolve_input_rows(cx, revision):
    # No media tools, provider lookups or open filesystem paths under the
    # admission transaction. Bytes were already read by the trusted compiler.
    doc = revision.manifest
    for pin, kind, provenance in [(doc["measured_edit"], "json", "derived_offline"),
                                  *((p, "video", "synthetic_offline") for p in doc["sources"])]:
        row = cx.execute("SELECT kind,provenance,sha256,size_bytes FROM v3_assets WHERE revision_id=?",
                         (pin["revision_id"],)).fetchone()
        if row is None or tuple(row) != (kind, provenance, pin["sha256"], pin["size_bytes"]):
            raise Conflict("The private dissolve inputs no longer match the exact retained revisions.")


def compile_private_dissolve_execution(edit_revision_id, *, edit_sha256, expected_recipe_sha256, asset_store):
    """Authenticate a saved measured edit; no route or new execution is created."""
    from .assets import AssetStore
    from .hard_cut_commands import PRIVATE_DISSOLVE_PROFILE, plan_private_dissolve
    from .measured_edit import reopen_measured_edit
    from .store import V3Store

    if (type(asset_store) is not AssetStore or type(asset_store.store) is not V3Store
            or asset_store.store.scope != _SCOPE or asset_store.store._private_compiler != DISSOLVE_COMPILER
            or not _valid(edit_revision_id, _REVISION) or not _valid(edit_sha256, _SHA256)
            or not _valid(expected_recipe_sha256, _SHA256)):
        raise Conflict("A trusted private offline dissolve scope and exact saved edit are required.")
    edit = reopen_measured_edit(edit_revision_id, edit_sha256, asset_store=asset_store)
    measured = asset_store.get(edit_revision_id)
    if measured.kind != "json" or measured.provenance != "derived_offline" or measured.sha256 != edit_sha256:
        raise Conflict("The private dissolve must retain the genuine measured edit revision.")
    data = edit.to_dict()
    if len(data["video"]) != 2 or len(data["sources"]) != 2:
        raise Conflict("This private dissolve does not accept an additional source or a different placement count.")
    originals = []
    for row in data["video"]:
        pin = data["sources"][row["source_id"]]
        asset = asset_store.get(pin["revision_id"])
        asset_store.path(asset, verify=True)
        if asset.sha256 != pin["sha256"] or asset.kind != "video" or asset.provenance != "synthetic_offline":
            raise Conflict("The private dissolve requires the exact retained synthetic source.")
        originals.append(asset)
    recipe = plan_private_dissolve(edit, revision_sizes={p.revision_id: p.size_bytes for p in originals})
    if recipe.sha256 != expected_recipe_sha256:
        raise Conflict("The exact admitted dissolve recipe changed. Reopen the saved measured edit.")
    doc = {"schema_version": DISSOLVE_MANIFEST, "profile": PRIVATE_DISSOLVE_PROFILE,
           "measured_edit": _row_pin(measured), "sources": [_row_pin(asset) for asset in originals],
           "recipe_sha256": recipe.sha256, "duration_frames": 450, "overlap_frames": 10,
           "source_placements": [[0, 230], [220, 450]]}
    revision = PrivateDissolveRevision("", "", EXECUTION_SCHEMA, "offline", _SCOPE, canonical(doc),
                                      _graph(doc), (), _LIMITS, edit_sha256, DISSOLVE_COMPILER)
    digest = digest_json(revision.content())
    return replace(revision, revision_id="execution_" + digest, digest=digest).verify()
