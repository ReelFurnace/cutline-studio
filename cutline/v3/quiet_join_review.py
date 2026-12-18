"""Owner-requested ordinary Review audio revision; no new source generation."""
import sqlite3

from ..db import Conflict
from .api import APIError, API_VERSION
from .execution import COMPILER_VERSION, digest_json
from .media_probe import MediaError
from .mix_evidence import _completed_mix_snapshot, _document
from .offline_quiet_join_taper import _caption_guard_ok, _GUARD
from .audio import SAMPLES_PER_FRAME
from .quiet_join_execution import QUIET_JOIN_MIX_PROFILE, compile_ordinary_execution, quiet_join_mix_enabled
from .registry import offline_profiles
from .render import RENDER_VERSION
from .timeline import validate_timeline, webvtt


def eligible(revision):
    return (revision.compiler_version == COMPILER_VERSION and revision.mode == "offline"
            and revision.scope.account_id == "owner" and sum(node.kind == "audio" for node in revision.nodes) >= 2)


def queue_quiet_join_revision(api, run_id, expected_digest):
    """Verify retained source and export bytes and queue a distinct scoped run."""
    try:
        parent, completed, artifacts, _ = _completed_mix_snapshot(api.store, run_id)
        if parent.digest != expected_digest or not eligible(parent):
            raise APIError(409, "QUIET_JOIN_SOURCE_CHANGED", "This saved source does not match the selected ordinary video.")
        assets = api.assets
        old_render = artifacts["_render"]
        old_verify = _document(assets, artifacts["_verification"])
        timeline = validate_timeline(_document(assets, artifacts["_timeline"]))
        caption = assets.get(completed["_captions"])
        if (old_verify["schema_version"] != "cutline.media-verification.v1" or old_verify["technical_status"] != "pass"
                or old_verify["render_version"] != RENDER_VERSION or old_verify["artifact_sha256"] != old_render.sha256
                or old_verify["timeline_digest"] != digest_json(timeline)
                or old_verify["source_revisions"] != timeline["source_revisions"]
                or old_verify["source_hashes"] != timeline["source_hashes"]
                or caption.kind != "captions" or caption.provenance != "synthetic_offline"
                or not 0 < caption.size_bytes <= 262_144
                or assets.path(caption, verify=True).read_bytes() != webvtt(timeline).encode("utf-8")):
            raise ValueError("Inconsistent original export")
        assets.path(old_render, verify=True)
        bindings = {}
        for node in parent.nodes:
            if node.kind not in ("audio", "video"):
                continue
            name = node.asset_id
            asset = assets.get(completed[name])
            if (asset.kind != node.artifact_kind or asset.provenance != "synthetic_offline"
                    or asset.revision_id != timeline["source_revisions"].get(name)
                    or asset.sha256 != timeline["source_hashes"].get(name)):
                raise ValueError("Inconsistent original input")
            assets.path(asset, verify=True)
            bindings[name] = asset.revision_id

        # A visible UI action may suggest a trial only if a measured temporal
        # guard is conceivable. The renderer still measures both levels and
        # normalized coverage. Every unsafe or unverified edge stays original.
        def caption_candidate(left, right):
            if left["kind"] != "narration" or right["kind"] != "narration":
                return False
            cut = right["start_frame"] * SAMPLES_PER_FRAME
            return (left["asset_revision_id"] != right["asset_revision_id"]
                    and left["start_frame"] + left["duration_frames"] == right["start_frame"]
                    and _caption_guard_ok(timeline, (left["asset_id"], right["asset_id"]), cut - _GUARD, cut + _GUARD))

        if not any(caption_candidate(left, right) for left, right in zip(timeline["audio"], timeline["audio"][1:])):
            raise APIError(409, "QUIET_JOIN_NO_CANDIDATE",
                           "No adjacent narration takes have room outside the measured spoken windows. The original was kept.")
        result = compile_ordinary_execution(parent.manifest_json, capabilities=offline_profiles(),
                scope=api.scope, asset_bindings=bindings, quiet_joins=True)
        if not result.valid or not quiet_join_mix_enabled(result.revision):
            raise ValueError("Infeasible local revision")
        child = result.revision
        api._assess_offline(None, child, api._verify_bound_media(child, verify_bytes=False))
        req = "quietjoin_" + digest_json({"version": 1, "parent": run_id,
             "execution_digest": parent.digest, "render_sha256": old_render.sha256, "new_revision": child.digest})

        def response(new_run, *, replayed):
            return {"api_version": API_VERSION, "id": new_run, "parent_run_id": run_id,
                    "parent_execution_digest": parent.digest, "profile": QUIET_JOIN_MIX_PROFILE,
                    "replayed": replayed, "provider_dispatch_authorized": False}

        previous = api.store.lookup_request(req)
        if previous is not None:
            if previous["request_digest"] != child.digest:
                raise ValueError("Conflicting existing request")
            return response(previous["id"], replayed=True)
        if api.admission is None:
            raise APIError(503, "ADMISSION_UNAVAILABLE", "The shared queue authority is unavailable; nothing was queued.")

        def source_still_current(cx):
            saved = cx.execute("SELECT state,cancel_requested,request_digest FROM v3_runs WHERE id=?", (run_id,)).fetchone()
            if saved is None or tuple(saved) != ("review", 0, parent.digest):
                raise Conflict("Original run changed")
            rows = api.store._verified_graph_rows(cx, run_id)
            mapped = {spec.node_id: spec.asset_id for spec in parent.nodes}
            if ({mapped[row["node_id"]]: row["asset_revision_id"] for row in rows if row["state"] == "done"}
                    != completed):
                raise Conflict("Original asset bindings changed")

        with api.admission(req, child.digest, new_run=True) as ticket:
            created = api.store.create(child, request_id=req, precondition=source_still_current)
            ticket.confirm(run_id=created, active=True)
        return response(created, replayed=False)
    except APIError:
        raise
    except (OSError, sqlite3.Error):
        raise APIError(503, "QUIET_JOIN_STORAGE_UNAVAILABLE", "The saved local media could not be checked.") from None
    except (Conflict, ValueError, KeyError, MediaError, TypeError):
        raise APIError(409, "QUIET_JOIN_SOURCE_CHANGED",
                       "The verified video or its original media could not be matched. No replacement was started.") from None
