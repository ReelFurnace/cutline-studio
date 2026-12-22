"""Owner/offline Review projection of the actual retained compiled export.

No Review journal, Store bootstrap, approval, edit or dispatch authority lives
here. A normal WAL read can still use SQLite's own transient sidecars.
"""
from contextlib import closing, contextmanager
import sqlite3
from types import SimpleNamespace

from .. import budget_contract
from ..account_budget import AccountBudget
from ..db import Conflict, Store
from .api import API_VERSION, APIError
from .assets import AssetStore
from .execution import TrustedScope, canonical, digest_json
from .export_technical_status import read_verified_export
from .store import V3Store

SCHEMA = "cutline.compiled-storyboard.v1"
_SCOPE = TrustedScope("owner", "default")
_LIMIT = 1024 * 1024


def unavailable():
    return APIError(404, "STORYBOARD_UNAVAILABLE", "Measured storyboard is unavailable for this saved video.")


def _require(condition):
    if not condition:
        raise ValueError("The saved compiled storyboard does not match its export.")


class _ExistingOwnerReads:
    def __init__(self, legacy):
        if (type(legacy) is not Store or legacy.workspace_id != "default"
                or legacy.account_budget is None or legacy.account_budget.root != legacy.root):
            raise unavailable()
        self.root, self.db, self.account_budget = legacy.root, legacy.db, legacy.account_budget
        self.allow_legacy_key = False

    @contextmanager
    def tx(self, write=True, *, timeout=.25):
        if write is not False:
            raise Conflict("A measured storyboard cannot open a writer.")
        AccountBudget.require_database(self.db)
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True,
                                     isolation_level=None, timeout=timeout)) as cx:
            cx.row_factory = sqlite3.Row
            cx.execute("PRAGMA query_only=ON")
            cx.execute("PRAGMA trusted_schema=OFF")
            cx.execute("PRAGMA foreign_keys=ON")
            cx.execute("BEGIN")
            budget_contract.validate(cx, self.root)
            yield cx


def _measured_tracks(revision, timeline, *, native_long):
    """Join purpose and membership by ID; use retained frames for timing."""
    manifest = revision.manifest
    planned = manifest["timeline"]
    _require(timeline["duration_frames"] == planned["duration_frames"])
    scenes = {scene["id"] for scene in manifest["scenes"]}
    shots = {shot["id"]: shot for shot in manifest["shots"]}
    audio = {item["id"]: item for item in manifest["audio"]}
    video_slots = {slot["id"]: slot for slot in planned["video"]}
    audio_slots = {slot["id"]: slot for slot in planned["audio"]}
    _require(len(timeline["video"]) == len(video_slots) and len(timeline["audio"]) == len(audio_slots))
    groups, sound = [], []
    bindings = timeline["source_revisions"]
    for slot in timeline["video"]:
        plan = video_slots[slot["id"]]
        shot_id = slot["shot_id"] if native_long else slot["asset_id"]
        shot = shots[shot_id]
        scene = shot["scene_id"]
        _require(scene in scenes and shot_id == plan["shot_id"]
                 and all(slot[name] == plan[name] for name in ("start_frame", "duration_frames", "source_in_frame"))
                 and (native_long or slot["asset_revision_id"] == bindings[shot_id]))
        # A returning scene is another chronological group, never a reordering
        # of intervening scenes or a fixed four-card slot.
        if not groups or groups[-1]["id"] != scene:
            groups.append({"id": scene, "shots": []})
        groups[-1]["shots"].append({"id": slot["id"], "shot_id": shot_id, "purpose": shot["purpose"],
            "start_frame": slot["start_frame"], "duration_frames": slot["duration_frames"],
            "source_revision_id": bindings[shot_id]})
    for slot in timeline["audio"]:
        plan = audio_slots[slot["id"]]
        kind = audio[plan["audio_id"]]["kind"]
        _require(all(slot[name] == plan[name] for name in ("start_frame", "duration_frames")))
        if native_long:
            _require(kind == "silence" and slot["audio_id"] == plan["audio_id"])
        else:
            _require(slot["kind"] == kind and slot["asset_id"] == (plan["audio_id"] if kind == "narration" else None))
        sound.append({"id": slot["id"], "kind": kind, "start_frame": slot["start_frame"],
            "duration_frames": slot["duration_frames"],
            "source_revision_id": bindings[plan["audio_id"]] if kind == "narration" else None,
            "sample_count": slot["sample_count"] if kind == "narration" else None,
            "sample_rate": slot["sample_rate"] if kind == "narration" else None})
    return groups, sound


def read_compiled_storyboard(legacy, run_id):
    try:
        store = V3Store(_ExistingOwnerReads(legacy), _SCOPE, initialize=False)
        with store.tx(False, share_reads=True, timeout=.25) as cx:
            run = cx.execute("SELECT * FROM v3_runs WHERE id=?", (run_id,)).fetchone()
            if run is None or V3Store._is_private_native_run(cx, run_id):
                raise unavailable()
            if run["state"] != "review" or run["cancel_requested"]:
                raise APIError(409, "STORYBOARD_NOT_READY", "A completed current export is required for measured storyboard timing.")
            revision = store._read_revision(cx, run_id)
            assets = AssetStore(store, read_only=True)
            context = SimpleNamespace(store=store, assets=assets)
            logical, timeline, verification, native_long = read_verified_export(context, cx, run, revision)
            if verification["technical_status"] != "pass":
                raise APIError(409, "STORYBOARD_TECHNICAL_HOLD", "The saved technical check did not pass. No measured storyboard is shown.")
            # Final bytes have been verified. This only checks that each pinned
            # input still has its expected path/size; edit admission must
            # independently recheck bytes, rights, graph and cost.
            for name in timeline["source_revisions"]:
                assets.path(logical[name], verify=False)
            scenes, audio = _measured_tracks(revision, timeline, native_long=native_long)
            roles = {"video": "_render", "captions": "_captions", "timeline": "_timeline", "verify": "_verification"}
            result = {"api_version": API_VERSION, "schema_version": SCHEMA, "scope": _SCOPE.to_dict(),
                "run_id": run_id, "execution_revision_id": revision.revision_id, "execution_digest": revision.digest,
                "timeline_digest": digest_json(timeline), "basis": "verified_compiled_timeline",
                "technical_status": "pass", "creative_status": "not_assessed_here",
                "source_bytes_revalidated": False, "provider_dispatch_authorized": False, "production_qualified": False,
                "fps": timeline["fps"], "duration_frames": timeline["duration_frames"],
                "artifacts": {role: {"revision_id": logical[name].revision_id, "sha256": logical[name].sha256}
                              for role, name in roles.items()},
                "scenes": scenes, "audio": audio, "captions": {"status": timeline["caption_status"],
                    "cues": [{key: cue[key] for key in ("id", "start_ms", "end_ms", "text")}
                             for cue in timeline["captions"]]}}
            _require(len(canonical(result).encode("utf-8")) <= _LIMIT)
            return result
    except (budget_contract.BudgetContractError, Conflict, KeyError, ValueError, TypeError,
            AttributeError, IndexError, RecursionError, OSError, sqlite3.Error):
        raise APIError(409, "STORYBOARD_EVIDENCE_HOLD",
                       "The saved export, source or technical evidence could not be checked. No timing was inferred from the plan.") from None
