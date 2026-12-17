"""Hosted offline edit-to-export proof; synthetic media, no creative acceptance."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.review_service import RATING_ATTESTATION
from cutline.v3.store import V3Store
from tools.v3_render_fixture import fixture_manifest
import test_v3_routes as routes


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "Hosted native export tools are required.")
class ExportRevalidationTests(unittest.TestCase):
    call = routes.V3Routes.call

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"PATH": os.environ.get("PATH", os.defpath),
            "CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1", "CUTLINE_ENABLE_LIVE": "0"}, clear=True))
        self.no_socket = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        self.legacy = Store(root / "studio")
        self.studio = Studio(self.legacy, "export-edit-fixture")
        self.auth = self.studio.credential
        self.scope = TrustedScope("owner", "default")
        self.graph = V3Store(self.legacy, self.scope)

    def response(self, status, path, data=None, **kwargs):
        body = None if data is None else {"api_version": API_VERSION, **data}
        actual, _, value = self.call(path, data=body, **kwargs)
        self.assertEqual(actual, status, (path, value if isinstance(value, dict) else type(value)))
        return value

    def chain(self, run_id):
        """Snapshot exact final producer IDs, requests, revisions and retained bytes."""
        assets = AssetStore(self.graph)
        result = {}
        for name in ("_timeline", "_render", "_captions", "_verification"):
            revision_id = self.graph.artifact_for_run(run_id, name)
            self.assertIsNotNone(revision_id, name)
            asset = assets.get(revision_id)
            with self.graph.tx(False) as cx:
                attempts = cx.execute("SELECT t.id,t.request_digest,t.revision_id,t.state,t.run_id,t.node_id "
                    "FROM v3_assets a JOIN v3_attempts t ON t.id=a.producer_attempt_id "
                    "WHERE a.revision_id=? AND t.asset_revision_id=a.revision_id "
                    "AND t.node_id=a.producer_node_id", (revision_id,)).fetchall()
            self.assertEqual(len(attempts), 1, name)
            attempt, request, execution_id, state, owner, _ = attempts[0]
            self.assertEqual((state, owner), ("completed", run_id))
            self.assertEqual(execution_id, self.graph.load_revision(run_id).revision_id)
            path = assets.path(asset, verify=True)
            self.assertEqual(path.stat().st_size, asset.size_bytes)
            raw = None
            if name != "_render":
                self.assertLessEqual(asset.size_bytes, 262_144)
                raw = path.read_bytes()
                self.assertEqual(sha256(raw).hexdigest(), asset.sha256)
            result[name] = (revision_id, asset.sha256, attempt, request, raw)
        return result

    def test_recut_retains_prior_export_but_requires_new_verification_and_review(self):
        manifest = fixture_manifest(2)
        # Generate some real extra coverage in the first source. The original
        # cut deliberately uses only 270 frames, and the edit trims to 285.
        manifest["shots"][0]["generation"]["duration_frames"] = 300
        plan = self.response(200, "/api/v3/plans", {"mode": "offline", "manifest": manifest})
        original = self.response(201, "/api/v3/runs", {"plan_id": plan["plan_id"],
            "request_id": "before-recut", "confirmed_offline": True})["id"]
        initial_worker = WorkspaceWorker(self.studio, None, "default", self.legacy).v3
        initial_worker.run_until_idle(original)
        old_path = f"/api/v3/runs/{original}"
        old_run = self.response(200, old_path)
        self.assertEqual(old_run["state"], "review", old_run["public_error"])
        old_outputs = self.chain(original)
        old_session = self.response(201, f"{old_path}/review-sessions", {"request_id": "old-review"})
        old_session_path = f"{old_path}/review-sessions/{old_session['session_id']}"
        # A synthetic historical assessment with no score or viewing claim.
        old_record = self.response(201, f"{old_session_path}/submit",
            {"request_id": "old-inconclusive-review", "dimensions": None, "attestation": RATING_ATTESTATION})
        self.assertEqual(old_record["current_creative_status"], "inconclusive")
        self.assertFalse(old_record["quality_accepted"])
        self.assertEqual(old_record["binding"]["technical_status"], "pass")
        self.assertEqual(old_record["binding"]["context"]["frames"], 720)

        request = {"request_id": "recut-with-retained-sources",
            "parent_execution_digest": old_run["execution_digest"],
            "reason": "Keep the first moving take on screen fifteen frames longer before the cut.",
            "video": [{"placement_id": "video_0", "source_in_frame": 0, "duration_frames": 285,
                       "reason": "Use fifteen more frames from the already retained moving take."},
                      {"placement_id": "video_1", "source_in_frame": 0, "duration_frames": 450,
                       "reason": "Retain the second take without changing its source trim."}],
            "silence": [{"placement_id": "quiet_placement", "duration_frames": 735,
                         "reason": "Retain explicit silence across the resulting 735-frame edit."}]}
        timing = self.response(201, f"{old_path}/timing-plans", request)
        self.assertTrue(timing["current_binding"])
        self.assertTrue(timing["invalidation"]["historical_outputs_preserved"])
        self.assertFalse(timing["invalidation"]["prior_reviews_apply_to_new_export"])
        self.assertEqual(timing["cost"]["provider_calls"], 0)
        edited = self.response(201, f"/api/v3/timing-plans/{timing['plan_id']}/admit",
            {"request_id": "commit-recut", "confirmed_offline": True})["id"]
        self.assertNotEqual(edited, original)
        path = f"/api/v3/runs/{edited}"
        queued = self.response(200, path)
        self.assertNotEqual(queued["execution_digest"], old_run["execution_digest"])
        self.assertEqual(queued["execution_digest"], timing["execution"]["digest"])
        self.assertEqual(queued["exports"], [])

        # In a real re-render, stop just before Verify. Named synthetic source
        # inputs must be rebound, not regenerated at the ordinary video hook.
        editor = WorkspaceWorker(self.studio, None, "default", self.legacy).v3
        with patch.dict(editor.handlers, {"video": Mock(
                side_effect=AssertionError("A timing-only edit must reuse its retained source revisions."))}):
            no_generation = editor.handlers["video"]
            for _ in range(12):
                if all(self.graph.artifact_for_run(edited, key) for key in ("_render", "_captions")):
                    break
                self.assertTrue(editor.tick(edited))
            no_generation.assert_not_called()
        new_render = self.graph.artifact_for_run(edited, "_render")
        self.assertIsNotNone(new_render)
        self.assertIsNotNone(self.graph.artifact_for_run(edited, "_captions"))
        self.assertIsNone(self.graph.artifact_for_run(edited, "_verification"))
        self.assertEqual(self.response(200, path)["exports"], [])
        self.assertEqual(self.response(404, f"{path}/exports/{new_render}")["code"], "EXPORT_UNAVAILABLE")
        early = self.response(409, f"{path}/review-sessions", {"request_id": "too-early"})
        self.assertEqual(early["code"], "REVIEW_RUN_HOLD")
        self.assertEqual(self.chain(original), old_outputs)

        self.legacy = Store(self.legacy.root, require_existing=True)
        self.studio = Studio(self.legacy, "export-edit-fixture")
        self.graph = V3Store(self.legacy, self.scope, initialize=False)
        WorkspaceWorker(self.studio, None, "default", self.legacy).v3.run_until_idle(edited)
        new_run = self.response(200, path)
        self.assertEqual(new_run["state"], "review", new_run["public_error"])
        new_outputs = self.chain(edited)
        for kind in old_outputs:
            old, new = old_outputs[kind], new_outputs[kind]
            self.assertNotEqual(new[0], old[0], kind)  # Immutable asset revision.
            self.assertNotEqual(new[2], old[2], kind)  # Actual producer attempt.
            self.assertNotEqual(new[3], old[3], kind)  # Materialized request.
        old_report = json.loads(old_outputs["_verification"][4])
        new_report = json.loads(new_outputs["_verification"][4])
        self.assertEqual((old_report["video"]["frame_count"], new_report["video"]["frame_count"]), (720, 735))
        self.assertEqual(new_report["timeline_digest"], new_outputs["_timeline"][1])
        self.assertEqual(new_report["timeline_digest"], timing["timeline_digest"])
        self.assertEqual(new_report["artifact_sha256"], new_outputs["_render"][1])
        self.assertEqual(new_report["technical_status"], "pass")
        self.assertEqual(new_report["creative_status"], "not_reviewed")
        self.assertEqual(new_report["source_revisions"], old_report["source_revisions"])
        self.assertEqual(new_report["source_hashes"], old_report["source_hashes"])

        self.assertEqual(self.response(200, f"{path}/reviews")["sessions"], [])
        self.assertEqual(self.response(404, f"{path}/review-sessions/{old_session['session_id']}")["code"],
                         "REVIEW_UNAVAILABLE")
        self.assertEqual(self.response(404, f"{path}/exports/{old_outputs['_render'][0]}")["code"],
                         "EXPORT_UNAVAILABLE")
        delivered = self.response(200, f"{path}/exports/{new_render}")
        self.assertEqual(sha256(delivered).hexdigest(), new_outputs["_render"][1])
        fresh = self.response(201, f"{path}/review-sessions", {"request_id": "new-review"})
        self.assertNotEqual(fresh["session_id"], old_session["session_id"])
        self.assertEqual(fresh["binding"]["execution_digest"], new_run["execution_digest"])
        self.assertEqual(fresh["binding"]["context"]["frames"], 735)
        self.assertEqual(fresh["binding"]["artifacts"]["_verification"]["revision_id"], new_outputs["_verification"][0])
        self.assertIsNone(fresh["review"])
        self.assertFalse(fresh["quality_accepted"])
        self.assertFalse(fresh["provider_dispatch_authorized"])
        self.assertFalse(fresh["production_qualified"])
        self.assertEqual(self.response(200, old_session_path), old_record)
        self.assertEqual(self.chain(original), old_outputs)

        foreign = self.studio.workspaces.create("Unrelated edit workspace")
        cookie = self.studio.workspaces.cookie(foreign).split(";", 1)[0]
        self.assertEqual(self.response(404, path, cookie=cookie, scope=foreign)["code"], "RUN_UNAVAILABLE")
        stale = self.response(409, f"{old_path}/timing-plans", {**request, "request_id": "wrong-parent-version",
            "parent_execution_digest": new_run["execution_digest"]})
        self.assertEqual(stale["code"], "TIMING_PARENT_CHANGED")
        with self.graph.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
        self.no_socket.assert_not_called()
