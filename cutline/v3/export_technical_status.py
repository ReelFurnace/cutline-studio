"""Read-only technical result for the current ordinary owner export, never a release receipt."""
import hashlib
import os
import stat

from ..db import Conflict
from .api import APIError, API_VERSION
from .caption_alignment import caption_delivery, pinned_webvtt, verify_pinned_caption_report
from .caption_audio_evidence import verify_saved_audio_timing
from .execution import canonical, digest_json
from .long_silent_execution import LONG_SILENT_COMPILER
from .review_service import MAX_DOCUMENT_BYTES, _ASSET_COLUMNS, _load
from .assets import AssetRevision
from .speech import CAPTION_COMPILER_VERSION
from .timeline import validate_timeline, webvtt

SCHEMA = "cutline.export-technical-status.v1"
OUTPUTS = {"_render": "video", "_timeline": "json", "_captions": "captions", "_verification": "json"}
_VERIFY_HOLDS = ("EXPORT_VIDEO_PROFILE", "EXPORT_AUDIO_PROFILE", "CAPTION_REVISION",
                 "EXPORT_VISUAL_CONTRADICTION", "EXPORT_NARRATION_LOSS",
                 "EXPORT_VISUAL_COVERAGE", "EXPORT_MIX_COVERAGE", "EXPORT_REVISION_CHANGED")


def unavailable():
    return APIError(404, "EXPORT_TECHNICAL_STATUS_UNAVAILABLE", "Technical export status is unavailable.")


def _require(condition):
    if not condition:
        raise ValueError("The saved technical export evidence does not match.")


def _assets(api, cx, run, revision):
    rows = api.store._verified_graph_rows(cx, run["id"])
    nodes = {node.node_id: node for node in revision.nodes}
    _require(all(row["state"] == "done" for row in rows))
    logical = {}
    for row in rows:
        node = nodes[row["node_id"]]
        saved = cx.execute("SELECT " + _ASSET_COLUMNS + ",producer_attempt_id FROM v3_assets WHERE revision_id=?",
                           (row["asset_revision_id"],)).fetchone()
        _require(saved is not None and saved["kind"] == node.artifact_kind)
        asset = AssetRevision(**{field: saved[field] for field in _ASSET_COLUMNS.split(",")})
        logical[node.asset_id] = asset
        if node.asset_id not in OUTPUTS:
            continue
        _require(asset.kind == OUTPUTS[node.asset_id] and asset.asset_id == node.asset_id
                 and asset.producer_node_id == node.node_id and asset.provenance == "synthetic_offline")
        materialized = api.store._materialize(cx, run, row, rows)
        attempt = cx.execute("SELECT run_id,node_id,revision_id,asset_revision_id,request_json,request_digest,state,transport "
                             "FROM v3_attempts WHERE id=?", (saved["producer_attempt_id"],)).fetchone()
        _require(attempt is not None and tuple(attempt) == (run["id"], node.node_id, revision.revision_id,
                 asset.revision_id, canonical(materialized), digest_json(materialized), "completed", "local"))
    _require(OUTPUTS.keys() <= logical.keys())
    return logical


def _read(api, asset):
    _require(0 < asset.size_bytes <= MAX_DOCUMENT_BYTES)
    path = api.assets.path(asset, verify=False)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        _require(stat.S_ISREG(info.st_mode) and info.st_size == asset.size_bytes)
        raw = source.read(asset.size_bytes + 1)
    _require(len(raw) == asset.size_bytes and hashlib.sha256(raw).hexdigest() == asset.sha256)
    return raw


def _unassessed_mix_coverage(timeline, verification):
    """Expose only a bounded, internally consistent status, not track details."""
    proof = verification.get("ordinary_mix_signal")
    if (type(proof) is not dict or proof.get("method") != "ordinary-mix-active-window-v1"
            or proof.get("word_alignment") is not False):
        return None
    entries = [entry for entry in timeline["audio"] if entry["kind"] == "narration"]
    witnesses = proof.get("placements")
    if (type(witnesses) is not list or not entries or len(witnesses) != len(entries)
            or type(proof.get("planned_narration_placements")) is not int
            or proof["planned_narration_placements"] != len(entries)):
        return None
    actual_assessed = actual_windows = 0
    for witness, entry in zip(witnesses, entries, strict=True):
        if type(witness) is not dict:
            return None
        windows = witness.get("compared_active_windows")
        if (witness.get("placement_id") != entry["id"]
                or witness.get("asset_revision_id") != entry["asset_revision_id"]
                or type(windows) is not int or not 0 <= windows <= entry["duration_frames"] * 1600 // 2400
                or witness.get("status") != ("active_windows_checked" if windows else "unassessed_no_measurable_window")):
            return None
        actual_assessed += windows > 0
        actual_windows += windows
    if (type(proof.get("narration_placements_with_active_windows")) is not int
            or proof["narration_placements_with_active_windows"] != actual_assessed
            or type(proof.get("compared_active_windows")) is not int
            or proof["compared_active_windows"] != actual_windows):
        return None
    if not actual_assessed and proof.get("status") == "insufficient_reference_activity":
        return "mix_windows_unassessed"
    if 0 < actual_assessed < len(entries) and proof.get("status") == "partially_checked_expected_active_windows":
        return "mix_windows_partially_assessed"
    return None


def _observed_coverage(timeline, verification, *, native_long, pinned_captions):
    """Presentation only: absence of a summary cannot change the verdict."""
    if native_long:
        # The native record has already matched both observed frames per cut
        # against the exact retained timeline, and its decoded silence proof.
        visual = {"method": "per_cut_samples", "sample_count": 2 * len(verification["motion_samples"])}
        return {"visual": visual, "audio": "declared_silence_checked"}
    motion = verification.get("motion_evidence")
    visual = None
    if type(motion) is dict and motion.get("sample_rate") == 5:
        count, unique = motion.get("sample_count"), motion.get("unique_samples")
        if type(count) is int and type(unique) is int and 2 <= unique <= count <= 301:
            visual = {"method": "whole_video_samples", "sample_count": count}

    audio = "not_reported"
    if pinned_captions and verification["pinned_audio_timing"]["status"] == "sampled_waveform_verified":
        audio = "selected_waveform_windows_matched"
    elif type(levels := verification.get("audio")) is dict:
        peak, nonzero = levels.get("peak_sample"), levels.get("nonzero_samples")
        if timeline["audio_policy"] == "fully_silent" and type(peak) is int and 0 <= peak <= 1:
            audio = "declared_silence_checked"
        elif timeline["audio_policy"] == "external_narration" and type(nonzero) is int and nonzero > 0:
            audio = _unassessed_mix_coverage(timeline, verification) or "sound_present_only"
    return {"visual": visual, "audio": audio}


def read_verified_export(api, cx, run, revision):
    """Authenticate retained technical artifacts in the caller's shared snapshot."""
    logical = _assets(api, cx, run, revision)
    render, checked, timeline_asset, captions = (logical[role] for role in ("_render", "_verification", "_timeline", "_captions"))
    api.assets.path(render, verify=True)
    timeline, verification = (_load(_read(api, asset)) for asset in (timeline_asset, checked))
    native_long = revision.compiler_version == LONG_SILENT_COMPILER
    if native_long:
        from .long_silent_run import SIDECAR, validate_long_silent_export_record, validate_long_silent_timeline
        validate_long_silent_timeline(timeline, revision)
        validate_long_silent_export_record(timeline, verification, render)
        _require("pinned_caption_evidence" not in timeline_asset.metadata and "caption_delivery" not in captions.metadata)
        sidecar = SIDECAR
    else:
        validate_timeline(timeline)
        if revision.compiler_version == CAPTION_COMPILER_VERSION:
            caption_report = verify_pinned_caption_report(timeline, timeline_asset.metadata["pinned_caption_evidence"], revision)
            verify_saved_audio_timing(verification, timeline)
            sidecar = pinned_webvtt(timeline).encode("utf-8")
            delivery = caption_delivery(timeline, caption_report, sidecar)
            _require(captions.metadata.get("caption_delivery") == delivery
                     and verification.get("caption_delivery") == {**delivery, "caption_revision_id": captions.revision_id}
                     and verification.get("pinned_caption_evidence_sha256") == caption_report["report_sha256"])
        else:
            sidecar = webvtt(timeline).encode("utf-8")
            _require("pinned_caption_evidence" not in timeline_asset.metadata and "caption_delivery" not in captions.metadata
                     and not {"caption_delivery", "pinned_caption_evidence_sha256", "long_silent_native"} & verification.keys())
    frames, video = timeline["duration_frames"], verification["video"]
    measured = render.metadata
    timeline_digest = digest_json(timeline)
    decision = verification["technical_status"]
    _require(type(decision) is str and decision in ("pass", "fail", "inconclusive")
             and verification["schema_version"] == checked.metadata.get("schema_version") == "cutline.media-verification.v1"
             and checked.metadata.get("technical_status") == decision
             and verification["artifact_sha256"] == render.sha256
             and verification["timeline_digest"] == measured["timeline_digest"] == timeline_asset.metadata["timeline_digest"] == timeline_digest
             and verification["source_revisions"] == timeline["source_revisions"]
             and verification["source_hashes"] == timeline["source_hashes"]
             and verification["captions"]["status"] == timeline["caption_status"]
             and all((logical[key].revision_id, logical[key].sha256) == (revision_id, timeline["source_hashes"][key])
                     for key, revision_id in timeline["source_revisions"].items())
             and _read(api, captions) == sidecar
             and (video["width"], video["height"], video["fps_num"], video["fps_den"], video["frame_count"]) ==
                 (720, 1280, 30, 1, frames)
             and all(measured.get(field) == video[field] for field in
                     ("width", "height", "fps_num", "fps_den", "frame_count", "duration_num", "duration_den")))
    return logical, timeline, verification, native_long


def _assess(api, cx, run, revision):
    logical, timeline, verification, native_long = read_verified_export(api, cx, run, revision)
    render, checked = logical["_render"], logical["_verification"]
    frames, decision = timeline["duration_frames"], verification["technical_status"]
    reason = {"pass": "VERIFY_PASSED", "fail": "VERIFY_FAILED", "inconclusive": "VERIFY_INCONCLUSIVE"}[decision]
    coverage = (_observed_coverage(timeline, verification, native_long=native_long,
                                  pinned_captions=revision.compiler_version == CAPTION_COMPILER_VERSION)
                if decision == "pass" else None)
    return {"status": "hold" if decision == "fail" else decision, "reason": reason, "coverage": coverage,
            "evidence": {"render_revision_id": render.revision_id, "render_sha256": render.sha256,
                         "verification_revision_id": checked.revision_id, "verification_sha256": checked.sha256,
                         "frame_count": frames, "fps": 30}}


def _verify_hold(api, cx, run):
    # Fail reasons are saved as generic messages; return only allowlisted codes.
    rows = api.store._verified_graph_rows(cx, run["id"])
    blocked = [row for row in rows if row["state"] != "done"]
    if len(blocked) != 1:
        return None
    node = blocked[0]
    if node["kind"] != "verify" or node["state"] != "failed" or node["asset_revision_id"] is not None:
        return None
    code = next((code for code in _VERIFY_HOLDS
                 if node["reason"] == f"{code}: A local node stopped. Saved inputs were kept; review the issue before resuming."),
                None)
    if code is None or not node["claim_token"] or run["public_error"] != node["reason"]:
        return None
    event = cx.execute("SELECT kind,detail FROM v3_events WHERE run_id=? AND node_id=? ORDER BY id DESC LIMIT 1",
                       (run["id"], node["node_id"])).fetchone()
    if event is None or tuple(event) != ("failed", node["reason"]):
        return None
    attempt = cx.execute("SELECT revision_id,claim_token,request_json,request_digest,state,transport,receipt,"
                         "asset_revision_id,EXISTS(SELECT 1 FROM v3_assets WHERE producer_attempt_id=a.id) "
                         "FROM v3_attempts a WHERE run_id=? AND node_id=? ORDER BY a.rowid DESC LIMIT 1",
                         (run["id"], node["node_id"])).fetchone()
    if attempt is None:
        return None
    current = api.store._materialize(cx, run, node, rows)
    if tuple(attempt) != (run["revision_id"], node["claim_token"], canonical(current), digest_json(current),
                          "failed", "local", None, None, 0):
        return None
    return code


def current_status(api, run_id):
    with api.store.tx(False, share_reads=True) as cx:
        run = cx.execute("SELECT * FROM v3_runs WHERE id=?", (run_id,)).fetchone()
        if run is None:
            raise unavailable()
        try:
            # No private compiler reader or receipt service participates. An
            # unknown/opaque run is indistinguishable from any unavailable run.
            revision = api.store._read_revision(cx, run_id)
        except Conflict:
            raise unavailable() from None
        result = {"api_version": API_VERSION, "schema_version": SCHEMA, "run_id": run_id,
                  "scope": api.scope.to_dict(), "execution_revision_id": revision.revision_id,
                  "execution_digest": revision.digest, "evidence": None,
                  "basis": "ordinary_local_verify", "native_success_receipt": False,
                  "production_qualified": False, "provider_dispatch_authorized": False}
        if run["state"] == "cancelled" or run["cancel_requested"]:
            return {**result, "status": "hold", "reason": "RUN_CANCELLED"}
        if run["state"] == "hold":
            try:
                code = _verify_hold(api, cx, run)
            except (Conflict, ValueError, KeyError, TypeError, RecursionError, IndexError):
                code = None
            return {**result, "status": "hold", "reason": "RUN_HELD", **({"verify_hold": code} if code else {})}
        if run["state"] != "review":
            return {**result, "status": "inconclusive", "reason": "VERIFY_PENDING"}
        try:
            return {**result, **_assess(api, cx, run, revision)}
        except (Conflict, ValueError, KeyError, TypeError, OSError, RecursionError, IndexError, AttributeError):
            return {**result, "status": "hold", "reason": "EVIDENCE_MISMATCH"}
