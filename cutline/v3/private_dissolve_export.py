"""Actual private dissolve claim handlers and immutable native pair witness."""
import hashlib
import json
import re

from ..db import Conflict
from .assets import AssetStore
from .execution import canonical, digest_json
from .hard_cut_commands import PRIVATE_DISSOLVE_PROFILE, plan_private_dissolve
from .hard_cut_native_dissolve import _SILENT_VTT, _claimed_dissolve_candidate
from .measured_edit import MAX_DOCUMENT_BYTES, MeasuredEdit, _read_verified
from .private_claimed_export import (
    SCHEMA, _context, _document, _load, _render_pin, _require, _save, private_claimed_verify,
)
from .private_dissolve_revision import PrivateDissolveRevision
from .private_verify_hold import _attempt
from .render import _write


_TIMELINE = "cutline.private-dissolve-timeline.v1"
_NATIVE = "cutline.private-native-dissolve-pair.v1"
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_VTT_SHA = hashlib.sha256(_SILENT_VTT).hexdigest()
_TICKS = [219 * 512, 220 * 512, 225 * 512, 229 * 512, 230 * 512]


def dissolve_timeline_bytes(revision):
    _require(type(revision) is PrivateDissolveRevision)
    return canonical({"schema_version": _TIMELINE, "execution_revision_id": revision.revision_id,
                      "binding": revision.manifest}).encode("utf-8")


def _recipe(revision, assets, *, check_sources):
    doc = revision.manifest
    pin = doc["measured_edit"]
    try:
        asset = assets.get(pin["revision_id"])
        _require(asset.kind == "json" and asset.provenance == "derived_offline"
                 and (asset.sha256, asset.size_bytes) == (pin["sha256"], pin["size_bytes"]))
        raw = _read_verified(assets, asset, limit=MAX_DOCUMENT_BYTES)
        encoded = raw.decode("utf-8")
        data = json.loads(encoded)
        _require(canonical(data) == encoded and data["scope"] == assets.store.scope.to_dict())
        source_order = [data["sources"][item["source_id"]] for item in data["video"]]
        _require([(item["revision_id"], item["sha256"]) for item in source_order] ==
                 [(item["revision_id"], item["sha256"]) for item in doc["sources"]])
        sizes = {}
        for source in doc["sources"]:
            retained = assets.get(source["revision_id"])
            _require(retained.kind == "video" and retained.provenance == "synthetic_offline"
                     and (retained.sha256, retained.size_bytes) == (source["sha256"], source["size_bytes"]))
            if check_sources:
                assets.path(retained, verify=True)
            sizes[retained.revision_id] = retained.size_bytes
        recipe = plan_private_dissolve(MeasuredEdit(encoded, pin["sha256"]), revision_sizes=sizes)
        _require(recipe.profile == PRIVATE_DISSOLVE_PROFILE and recipe.sha256 == doc["recipe_sha256"])
        return recipe
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        raise Conflict("The retained private dissolve edit or source pins changed.") from None


def _timeline(context, destination):
    _context(context)
    _require(type(context.revision) is PrivateDissolveRevision and context.node.asset_id == "_timeline")
    doc = context.revision.manifest
    _require(context.inputs["_measured_edit"].revision_id == doc["measured_edit"]["revision_id"]
             and [context.inputs[name].revision_id for name in ("left", "right")] ==
                 [source["revision_id"] for source in doc["sources"]])
    _recipe(context.revision, context.assets, check_sources=False)
    _write(destination, dissolve_timeline_bytes(context.revision))
    return {"schema_version": _TIMELINE}


def _captions(context, destination):
    _context(context)
    _require(type(context.revision) is PrivateDissolveRevision and context.node.asset_id == "_captions"
             and _read_verified(context.assets, context.inputs["_timeline"], limit=MAX_DOCUMENT_BYTES)
                 == dissolve_timeline_bytes(context.revision))
    _write(destination, _SILENT_VTT)
    return {"schema_version": _NATIVE, "coverage": "not_applicable", "sha256": _VTT_SHA}


def _caption_pin(cx, store, run, revision, observation, assets):
    rows = store._verified_graph_rows(cx, run)
    by_id = {row["node_id"]: row for row in rows}
    node, = (item for item in revision.nodes if item.asset_id == "_captions")
    row = by_id[node.node_id]
    asset = assets.get(row["asset_revision_id"])
    attempt_id, = cx.execute("SELECT producer_attempt_id FROM v3_assets WHERE revision_id=?",
                             (asset.revision_id,)).fetchone()
    producer = _attempt(cx, attempt_id, run)
    materialized = store._materialize(cx, {"revision_id": revision.revision_id}, row, rows)
    _require(row["state"] == "done" and (observation is None or observation == asset)
             and asset.asset_id == "_captions" and asset.kind == "captions" and asset.sha256 == _VTT_SHA
             and asset.producer_node_id == node.node_id and asset.provenance == "synthetic_offline"
             and asset.metadata == {"schema_version": _NATIVE, "coverage": "not_applicable", "sha256": _VTT_SHA}
             and producer is not None and producer["state"] == "completed" and producer["transport"] == "local"
             and producer["node_id"] == node.node_id and producer["revision_id"] == revision.revision_id
             and producer["asset_revision_id"] == asset.revision_id
             and producer["request_json"] == canonical(materialized)
             and producer["request_digest"] == digest_json(materialized)
             and _read_verified(assets, asset, limit=1024) == _SILENT_VTT)
    return {"asset_revision_id": asset.revision_id, "sha256": asset.sha256, "size_bytes": asset.size_bytes,
            "producer_attempt_id": attempt_id, "producer_request_sha256": producer["request_digest"]}


def _native_facts(observed):
    return {"schema_version": _NATIVE, "video_frames": observed.frames,
            "video_end_ticks": observed.exclusive_video_end_ticks, "audio_program_samples": observed.audio_program_samples,
            "decoded_audio_samples": observed.decoded_audio_samples, "decoded_pcm_sha256": observed.decoded_pcm_sha256,
            "sample_ticks": list(observed.sampled_ticks), "gray": list(observed.mean_gray),
            "ffmpeg_version": observed.ffmpeg_version, "normalized": [
                {"ordinal": slot.ordinal, "sha256": slot.sealed.sha256, "size_bytes": slot.sealed.size_bytes}
                for slot in observed.normalized_slots]}


def _validate_facts(data, recipe):
    required = {"schema_version", "video_frames", "video_end_ticks", "audio_program_samples",
                "decoded_audio_samples", "decoded_pcm_sha256", "sample_ticks", "gray",
                "ffmpeg_version", "normalized"}
    _require(type(data) is dict and set(data) == required and data["schema_version"] == _NATIVE
             and all(type(data[key]) is int for key in ("video_frames", "video_end_ticks", "audio_program_samples",
                                                       "decoded_audio_samples"))
             and (data["video_frames"], data["video_end_ticks"], data["audio_program_samples"]) ==
                 (450, 230_400, 720_000)
             and 720_000 <= data["decoded_audio_samples"] <= 721_024
             and data["sample_ticks"] == _TICKS
             and type(data["gray"]) is list and len(data["gray"]) == 5
             and all(type(item) is int and 0 <= item <= 255 for item in data["gray"])
             and type(data["ffmpeg_version"]) is str and 15 < len(data["ffmpeg_version"]) <= 512
             and data["ffmpeg_version"].startswith("ffmpeg version ")
             and all(32 <= ord(char) <= 126 for char in data["ffmpeg_version"])
             and type(data["normalized"]) is list and len(data["normalized"]) == 2)
    zero = bytes(65_536)
    required = 4 * data["decoded_audio_samples"]
    pcm = hashlib.sha256()
    for offset in range(0, required, len(zero)):
        pcm.update(zero[:min(len(zero), required - offset)])
    _require(data["decoded_pcm_sha256"] == pcm.hexdigest())
    for ordinal, (item, stage) in enumerate(zip(data["normalized"], recipe.normalize, strict=True)):
        _require(type(item) is dict and set(item) == {"ordinal", "sha256", "size_bytes"}
                 and type(item["ordinal"]) is int and item["ordinal"] == ordinal
                 and type(item["sha256"]) is str and _SHA.fullmatch(item["sha256"])
                 and type(item["size_bytes"]) is int and 0 < item["size_bytes"] <= stage.file_limit_bytes)


def _render(context, destination):
    _context(context)
    _require(type(context.revision) is PrivateDissolveRevision)
    store, claim = context.store, context.claim

    def pinned(cx):
        render_pin = _render_pin(cx, context)
        _require(_read_verified(context.assets, context.inputs["_timeline"], limit=MAX_DOCUMENT_BYTES)
                 == dissolve_timeline_bytes(context.revision))
        captions = _caption_pin(cx, store, claim.run_id, context.revision, context.inputs["_captions"], context.assets)
        return render_pin, captions

    with store.tx(False, share_reads=True, timeout=.25) as cx:
        pin, captions = pinned(cx)
    recipe = _recipe(context.revision, context.assets, check_sources=True)

    def recheck_claim():
        with store.tx(False, share_reads=True, timeout=.25) as cx:
            _require(pinned(cx) == (pin, captions))

    # No subprocess or source reprobe under a SQLite transaction. The native
    # executor repeats edit measurement, witnesses the authored blend, seals
    # the exact candidate and copies only those bytes to this worker.
    observed = _claimed_dissolve_candidate(context, destination, recheck_claim)
    _require(observed.recipe_sha256 == recipe.sha256 and observed.vtt_bytes == _SILENT_VTT
             and observed.vtt_sha256 == _VTT_SHA)
    native = _native_facts(observed)
    _validate_facts(native, recipe)
    proof = {"schema_version": SCHEMA, "stage": "dissolve_pair", **pin, "captions": captions,
             "measured_edit": context.revision.manifest["measured_edit"], "recipe_sha256": recipe.sha256,
             "profile": PRIVATE_DISSOLVE_PROFILE, "source_assets": context.revision.manifest["sources"],
             "candidate_sha256": observed.candidate.sha256, "candidate_bytes": observed.candidate.size_bytes,
             "native": native}
    with store.tx(share_reads=True, timeout=.25) as cx:
        _require(pinned(cx) == (pin, captions))
        _save(cx, proof)
    return {"width": 720, "height": 1280, "fps_num": 30, "fps_den": 1, "frame_count": 450,
            "duration_num": 15, "duration_den": 1, "native_pair_receipt_sha256": digest_json(proof)}


def require_dissolve_render_output(cx, claim, asset):
    proof = _load(cx, claim.attempt_id)
    producer = cx.execute("SELECT a.producer_attempt_id,t.state,t.transport,t.claim_token,r.cancel_requested "
                          "FROM v3_assets a JOIN v3_attempts t ON t.id=a.producer_attempt_id "
                          "JOIN v3_runs r ON r.id=t.run_id WHERE a.revision_id=? AND t.run_id=? "
                          "AND t.node_id=? AND t.revision_id=? AND t.request_digest=?",
                          (asset.revision_id, claim.run_id, claim.node_id, claim.revision_id, claim.request_digest)).fetchone()
    _require(claim.state == "running" and producer is not None
             and tuple(producer) == (claim.attempt_id, "running", "local", claim.token, 0)
             and proof is not None and proof.get("stage") == "dissolve_pair"
             and (proof.get("run_id"), proof.get("node_id"), proof.get("attempt_id"),
                  proof.get("execution_revision_id"), proof.get("request_sha256")) ==
                 (claim.run_id, claim.node_id, claim.attempt_id, claim.revision_id, claim.request_digest)
             and asset.asset_id == "_render" and asset.kind == "video" and asset.provenance == "synthetic_offline"
             and (asset.sha256, asset.size_bytes) == (proof.get("candidate_sha256"), proof.get("candidate_bytes"))
             and asset.metadata.get("native_pair_receipt_sha256") == digest_json(proof))


def dissolve_paired_document(store, cx, run, verify, *, claim=None, context=None, assets=None):
    revision = store._read_revision(cx, run)
    _require(type(revision) is PrivateDissolveRevision and store._private_compiler == revision.compiler_version)
    assets = AssetStore(store) if assets is None else assets
    _require(isinstance(assets, AssetStore) and assets.store is store)
    verified = _document(store, cx, run, verify, claim=claim, context=context, assets=assets)
    report = verified["assets"]
    render, timeline = report["_render"], report["_timeline"]
    proof = _load(cx, render["producer_attempt_id"])
    media = assets.get(render["asset_revision_id"])
    recipe = _recipe(revision, assets, check_sources=True)
    captions = _caption_pin(cx, store, run, revision, None, assets)
    expected = {"schema_version": SCHEMA, "stage": "dissolve_pair", "scope": verified["scope"], "run_id": run,
                "execution_revision_id": revision.revision_id, "execution_sha256": revision.digest,
                "node_id": media.producer_node_id, "attempt_id": render["producer_attempt_id"],
                "request_sha256": render["producer_request_sha256"], "timeline_revision_id": timeline["asset_revision_id"],
                "timeline_sha256": timeline["sha256"], "captions": captions,
                "measured_edit": revision.manifest["measured_edit"], "recipe_sha256": recipe.sha256,
                "profile": PRIVATE_DISSOLVE_PROFILE, "source_assets": revision.manifest["sources"],
                "candidate_sha256": render["sha256"], "candidate_bytes": render["size_bytes"]}
    _require(proof is not None and set(proof) == set(expected) | {"native"}
             and all(proof[key] == value for key, value in expected.items())
             and captions == report["_captions"] and media.metadata.get("native_pair_receipt_sha256") == digest_json(proof))
    _validate_facts(proof["native"], recipe)
    verified.pop("reason")
    return {**verified, "schema_version": SCHEMA, "stage": "verified_pair", "attempt_id": verify,
            "status": "private_verified", "native_same_attempt_verified": True, "publication_authorized": False,
            "technical_verdict": "pass", "technical_scope": "fixed_synthetic_silent_native_dissolve",
            "creative_verdict": "not_assessed",
            "measurements": {**proof["native"], "caption_clock": {"coverage": "not_applicable",
                                                                  "cue_count": 0, "last_cue_end_ms": 0}},
            "render_receipt_sha256": digest_json(proof), "render_recipe_sha256": recipe.sha256,
            "edit_revision_id": revision.manifest["measured_edit"]["revision_id"],
            "edit_sha256": revision.manifest["measured_edit"]["sha256"]}


def private_dissolve_handlers():
    """Trusted owner-offline worker registry; not a request or environment setting."""
    return {"timeline": _timeline, "captions": _captions, "render": _render, "verify": private_claimed_verify}
