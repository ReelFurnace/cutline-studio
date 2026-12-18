"""Ordinary offline Worker proof of a visible, declared scene boundary (#49)."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.media_probe import ToolRunner
from cutline.v3.store import V3Store
from cutline.v3.timeline import read_timeline
from tools.v3_render_fixture import fixture_manifest
import test_v3_routes as routes


CUT_FRAME = 90
END_FRAME = 450
SAMPLE_BYTES = 48 * 80 * 3


def hue(shot_id):
    # The ordinary offline motion source encodes the shot ID as an FFmpeg hue.
    return int(sha256(shot_id.encode()).hexdigest()[:4], 16) % 360


def two_scene_manifest():
    manifest = fixture_manifest(2)
    first = "opening_motion"
    candidates = (f"closing_motion_{i}" for i in range(32))
    second = next(candidate for candidate in candidates if 150 <= (hue(candidate) - hue(first)) % 360 <= 210)
    scenes = ("opening_scene", "closing_scene")
    purposes = ("Establish a moving color pattern",
                "Cut to a contrasting moving pattern and hold it uninterrupted")
    for i, (shot_id, scene, duration, purpose) in enumerate(
        zip((first, second), scenes, (CUT_FRAME, END_FRAME - CUT_FRAME), purposes, strict=True)
    ):
        shot = manifest["shots"][i]
        event = manifest["events"][i]
        event["description"] = purpose
        shot.update(id=shot_id, scene_id=scene, purpose=purpose)
        shot["generation"]["duration_frames"] = duration
        manifest["timeline"]["video"][i].update(shot_id=shot_id, start_frame=0 if i == 0 else CUT_FRAME,
                                                duration_frames=duration)
    manifest["scenes"] = [{"id": scene, "event_ids": manifest["shots"][i]["event_ids"],
                           "description": purposes[i]} for i, scene in enumerate(scenes)]
    manifest["duration_policy"].update(target_frames=END_FRAME, minimum_frames=END_FRAME)
    manifest["timeline"]["duration_frames"] = END_FRAME
    manifest["audio"][0]["planned_duration_frames"] = END_FRAME
    manifest["timeline"]["audio"][0]["duration_frames"] = END_FRAME
    return manifest


def sampled_rgb(path, frames, *, scratch):
    select = "+".join(rf"eq(n\,{frame})" for frame in frames)
    # Only downscaled frame observations leave the bounded local decoder.
    raw = ToolRunner().run("ffmpeg", [
        "-nostdin", "-v", "error", "-threads", "2", "-filter_threads", "1",
        "-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0",
        "-i", str(path), "-map", "0:v:0", "-an",
        "-vf", f"select={select},scale=48:80:flags=area,format=rgb24",
        "-frames:v", str(len(frames)), "-fps_mode", "passthrough", "-threads:v", "1", "-f", "rawvideo", "pipe:1",
    ], cwd=scratch, timeout=25, output_limit=SAMPLE_BYTES * len(frames) + 4096)
    if len(raw) != SAMPLE_BYTES * len(frames):
        raise AssertionError("The decoder did not return every selected scene witness frame.")
    return tuple(raw[i:i + SAMPLE_BYTES] for i in range(0, len(raw), SAMPLE_BYTES))


def mean_pixel_difference(first, second):
    return sum(abs(a - b) for a, b in zip(first, second, strict=True)) / SAMPLE_BYTES


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "Hosted native export tools are required.")
class MultiSceneExportTests(unittest.TestCase):
    call = routes.V3Routes.call

    def test_ordinary_worker_renders_the_declared_scene_change_and_deliberate_long_take(self):
        scratch = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"PATH": os.environ.get("PATH", os.defpath),
            "CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1", "CUTLINE_ENABLE_LIVE": "0"}, clear=True))
        no_network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline fixture only")))
        legacy = Store(scratch / "studio")
        self.studio = Studio(legacy, "multiscene-fixture")
        self.auth = self.studio.credential
        scope = TrustedScope("owner", "default")
        graph = V3Store(legacy, scope)
        manifest = two_scene_manifest()
        status, _, preview = self.call("/api/v3/plans", data={
            "api_version": API_VERSION, "mode": "offline", "manifest": manifest})
        self.assertEqual(status, 200, preview)
        status, _, admitted = self.call("/api/v3/runs", data={
            "api_version": API_VERSION, "plan_id": preview["plan_id"],
            "request_id": "two-visible-scenes", "confirmed_offline": True})
        self.assertEqual(status, 201, admitted)
        run_id = admitted["id"]

        WorkspaceWorker(self.studio, None, "default", legacy).v3.run_until_idle(run_id)
        status, _, review = self.call(f"/api/v3/runs/{run_id}")
        self.assertEqual(status, 200, review)
        self.assertEqual(review["state"], "review", review["public_error"])

        original, following = manifest["shots"]
        self.assertEqual([(item["id"], item["scene_id"], item["events"]) for item in review["storyboard"]],
            [(shot["id"], shot["scene_id"], shot["event_ids"]) for shot in (original, following)])
        revision = graph.load_revision(run_id)
        self.assertEqual(revision.manifest["scenes"], manifest["scenes"])
        self.assertEqual(review["execution_digest"], revision.digest)

        assets = AssetStore(graph)
        completed = graph.completed_assets(run_id)
        retained = {name: assets.get(completed[name]) for name in
                    (original["id"], following["id"], "_timeline", "_render", "_verification")}
        paths = {name: assets.path(asset, verify=True) for name, asset in retained.items()}
        timeline = read_timeline(paths["_timeline"])
        self.assertEqual([(clip["asset_id"], clip["start_frame"], clip["duration_frames"])
                          for clip in timeline["video"]],
            [(original["id"], 0, CUT_FRAME), (following["id"], CUT_FRAME, END_FRAME - CUT_FRAME)])
        report = json.loads(paths["_verification"].read_text())
        self.assertEqual(report["video"]["frame_count"], END_FRAME)
        self.assertEqual(report["audio"]["peak_sample"], 0)
        self.assertEqual(report["technical_status"], "pass")
        self.assertEqual(report["creative_status"], "not_reviewed")
        self.assertEqual(report["artifact_sha256"], retained["_render"].sha256)
        self.assertEqual(report["timeline_digest"], retained["_timeline"].sha256)
        for shot in (original, following):
            self.assertEqual(report["source_revisions"][shot["id"]], retained[shot["id"]].revision_id)
        self.assertIn(retained["_render"].revision_id, {item["revision_id"] for item in review["exports"]})

        # Confirm the scene identities in actual decoded frames, not just the labels in the manifest.
        # The ordinary source generator is pinned to 24 fps; the worker outputs 30 fps.
        opening_last_frame = CUT_FRAME * 24 // 30 - 1
        opening, opening_tail = sampled_rgb(paths[original["id"]], (0, opening_last_frame), scratch=scratch)
        closing, = sampled_rgb(paths[following["id"]], (0,), scratch=scratch)
        first, before_cut, boundary, mid_hold = sampled_rgb(
            paths["_render"], (0, CUT_FRAME - 1, CUT_FRAME, CUT_FRAME + 117), scratch=scratch)
        self.assertGreater(mean_pixel_difference(opening, closing), 20)
        self.assertLess(mean_pixel_difference(first, opening) + 8, mean_pixel_difference(first, closing))
        self.assertLess(mean_pixel_difference(before_cut, opening_tail) + 8, mean_pixel_difference(before_cut, closing))
        self.assertLess(mean_pixel_difference(boundary, closing) + 8, mean_pixel_difference(boundary, opening))
        self.assertGreater(mean_pixel_difference(boundary, mid_hold), 1)
        self.assertFalse(any(node["kind"] == "audio" for node in review["nodes"]))
        self.assertFalse(review["provider_dispatch_authorized"])
        with legacy.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        no_network.assert_not_called()
