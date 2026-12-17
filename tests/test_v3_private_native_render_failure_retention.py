"""Hosted proof of native Render faults and retention through a real Worker (#86)."""
from pathlib import Path
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.v3.api import APIError, V3API
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.media_probe import MediaError, ToolRunner, disk_preflight, probe_video
from cutline.v3.private_claimed_export import _load, private_claimed_export_handlers, reopen_private_claimed_export
from cutline.v3.private_claimed_revision import compile_private_claimed_export
from cutline.v3.registry import offline_profiles
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from test_v3_private_native_decoded_clipping import _make_visual
from tools.v3_render_fixture import fixture_manifest


def _manifest():
    data = fixture_manifest(2)
    data["duration_policy"].update(target_frames=450, minimum_frames=450)
    data["timeline"].update(duration_frames=450)
    data["timeline"]["video"][0].update(start_frame=0, duration_frames=224)
    data["timeline"]["video"][1].update(start_frame=224, duration_frames=226)
    data["timeline"]["audio"][0]["duration_frames"] = 450
    data["audio"][0]["planned_duration_frames"] = 450
    return data


def _is_candidate(argv):
    return tuple(argv[-1:]) == ("candidate.mp4",) and "mixed.wav" in argv and "-c:a" in argv


@unittest.skipUnless(all(shutil.which(name) for name in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires hosted native media")
class PrivateRenderFailureRetentionHostedTest(unittest.TestCase):
    def test_native_render_disk_timeout_and_child_cancellation_preserve_prior_export(self):
        network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        root = Path(self.enterContext(TemporaryDirectory()))
        scope = TrustedScope("owner", "default")
        legacy = Store(root / "workspace", allow_legacy_key=False)
        store = V3Store(legacy, scope, private_claimed_worker=True)
        assets = AssetStore(store)
        originals = {}
        for name, marker in (("shot_0", 4), ("shot_1", 1)):
            path = _make_visual(root, name, marker)
            originals[name] = assets.ingest(path, asset_id=name, kind="video", metadata=probe_video(path),
                                            provenance="synthetic_offline")
        compiled = compile_private_claimed_export(canonical(_manifest()), capabilities=offline_profiles(), scope=scope,
            asset_bindings={name: asset.revision_id for name, asset in originals.items()})
        self.assertTrue(compiled.valid, compiled.issues)
        render, = (node for node in compiled.revision.nodes if node.kind == "render")
        verify, = (node for node in compiled.revision.nodes if node.kind == "verify")

        def completed(key):
            run = store.create(compiled.revision, request_id=key)
            Worker(store, handlers=private_claimed_export_handlers()).run_until_idle(run)
            status = store.get_run(run)
            self.assertEqual(status["state"], "review", status["public_error"])
            with store.tx(False) as cx:
                attempt, = cx.execute("SELECT id FROM v3_attempts WHERE run_id=? AND node_id=? AND state='completed'",
                                      (run, verify.node_id)).fetchone()
            receipt = reopen_private_claimed_export(store, run, attempt)
            self.assertIsNotNone(receipt)
            self.assertFalse(receipt["publication_authorized"])
            return run, attempt, receipt

        def snapshot(run, receipt):
            keys = ("_render", "_captions", "_timeline", "_verification")
            retained = {}
            for name in keys:
                asset = assets.get(store.artifact_for_run(run, name))
                wire = assets.path(asset, verify=True).read_bytes()
                retained[name] = (asset.revision_id, asset.sha256, wire)
            self.assertEqual(retained["_render"][:2], (receipt["assets"]["_render"]["asset_revision_id"],
                                                       receipt["assets"]["_render"]["sha256"]))
            return retained

        prior_run, prior_verify, prior_receipt = completed("renderer-before-native-faults")
        prior = snapshot(prior_run, prior_receipt)
        for mode, code, resulting_state in (("disk", "MEDIA_DISK_SPACE", "hold"),
                                            ("timeout", "MEDIA_TIMEOUT", "hold"),
                                            ("cancel", "MEDIA_CANCELLED", "cancelled")):
            with self.subTest(mode=mode):
                run = store.create(compiled.revision, request_id="renderer-native-fault-" + mode)
                self._fault(store, run, render.node_id, verify.node_id, mode, code, resulting_state)
                # Reopen from the real retained workspace, not a cached object.
                reopened = V3Store(Store(legacy.root, allow_legacy_key=False, require_existing=True),
                                   scope, initialize=False, private_claimed_worker=True)
                self.assertEqual(reopen_private_claimed_export(reopened, prior_run, prior_verify), prior_receipt)
                self.assertEqual(snapshot(prior_run, prior_receipt), prior)
                for name, original in originals.items():
                    self.assertEqual(reopened.artifact_for_run(run, name), original.revision_id)
                    AssetStore(reopened).path(original, verify=True)
                with self.assertRaises(Conflict):
                    reopened.resume(run)  # a native private failed/cancelled run must not be reused
                self.assertEqual(reopened.get_run(run)["state"], resulting_state)
                self.assertEqual(reopened.get_run(run)["cancel_requested"], int(mode == "cancel"))
                self.assertIsNone(reopened.artifact_for_run(run, "_render"))

        fresh, fresh_verify, fresh_receipt = completed("renderer-fresh-native-after-faults")
        self.assertNotEqual(fresh, prior_run)
        self.assertNotEqual(fresh_verify, prior_verify)
        self.assertNotEqual(fresh_receipt["assets"]["_render"]["asset_revision_id"], prior["_render"][0])
        for name, original in originals.items():
            self.assertEqual(store.artifact_for_run(fresh, name), original.revision_id)
            assets.path(original, verify=True)
        self.assertEqual(reopen_private_claimed_export(store, prior_run, prior_verify), prior_receipt)
        self.assertEqual(snapshot(prior_run, prior_receipt), prior)
        with store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            self.assertEqual([tuple(row) for row in cx.execute(
                "SELECT DISTINCT transport FROM v3_attempts")], [("local",)])
        network.assert_not_called()

    def _fault(self, store, run, render_node, verify_node, mode, code, resulting_state):
        actual_run, actual_popen = ToolRunner.run, subprocess.Popen
        disc, launched, work, fault = [], [], [], []
        worker = Worker(store, handlers=private_claimed_export_handlers())
        native_render = worker.handlers["render"]

        def record_stage(context, destination):
            self.assertEqual(context.run_id, run)
            work.append(destination.parent)
            try:
                return native_render(context, destination)
            except MediaError as error:
                fault.append((context.claim, error.code))
                raise

        def simulate_disk(path, *, required_bytes=0, limits):
            path = Path(path)
            if mode != "disk" or not (path / "mixed.wav").is_file() or (path / "candidate.mp4").exists():
                return disk_preflight(path, required_bytes=required_bytes, limits=limits)
            # Only final native pre-encode headroom, after the real normalized
            # slots and mix already exist. Use the real guard and error.
            self.assertEqual(len(list(path.glob("normalized_*.mp4"))), 2)
            self.assertGreater(required_bytes, 0)
            disc.append(path)
            with patch("cutline.v3.media_probe.shutil.disk_usage", return_value=shutil._ntuple_diskusage(1, 1, 0)):
                return disk_preflight(path, required_bytes=required_bytes, limits=limits)

        def paced_render(runner, tool, argv, **kwargs):
            if tool == "ffmpeg" and _is_candidate(argv) and mode in ("timeout", "cancel"):
                # Slow only this real test input deterministically so FFmpeg
                # cannot finish before the deadline or cancellation check.
                inputs = list(argv)
                inputs.insert(inputs.index("-i"), "-re")
                if mode == "timeout":
                    self.assertGreater(kwargs["timeout"], 0.5)
                    kwargs["timeout"] = 0.5
                return actual_run(runner, tool, inputs, **kwargs)
            return actual_run(runner, tool, argv, **kwargs)

        def observe_child(argv, *args, **kwargs):
            child = actual_popen(argv, *args, **kwargs)
            if _is_candidate(argv):
                launched.append((child, Path(kwargs["cwd"])))
                if mode == "cancel":
                    store.cancel(run)  # real cancellation committed after the actual child starts
            return child

        worker.handlers["render"] = record_stage
        with patch("cutline.v3.hard_cut_native_mux.disk_preflight", simulate_disk), patch.object(
                ToolRunner, "run", paced_render), patch.object(subprocess, "Popen", observe_child):
            worker.run_until_idle(run)
        view = store.get_run(run)
        self.assertEqual(view["state"], resulting_state, view["public_error"])
        self.assertIn(code, view["public_error"])
        self.assertEqual(len(work), 1)
        self.assertFalse(work[0].exists())
        if mode == "disk":
            scratch, = disc
            self.assertEqual(launched, [])
        else:
            self.assertEqual(disc, [])
            (child, scratch), = launched
            self.assertEqual(child.returncode, -signal.SIGKILL)
        self.assertFalse(scratch.exists())
        self.assertEqual(list(worker.work_directory.glob("hard-cut-normalize-*")), [])
        self.assertIsNotNone(store.artifact_for_run(run, "_timeline"))
        self.assertIsNone(store.artifact_for_run(run, "_render"))
        self.assertIsNone(store.artifact_for_run(run, "_verification"))
        self.assertEqual(len(fault), 1)
        claim, error_code = fault[0]
        self.assertEqual((claim.run_id, claim.node_id, claim.state, error_code), (run, render_node, "running", code))
        with store.tx(False) as cx:
            history = cx.execute("SELECT id,state,asset_revision_id,transport,receipt,revision_id,request_digest "
                                 "FROM v3_attempts WHERE run_id=? AND node_id=? ORDER BY rowid",
                                 (run, render_node)).fetchall()
            self.assertEqual([tuple(row) for row in history], [
                (claim.attempt_id, "failed", None, "local", None, claim.revision_id, claim.request_digest)])
            self.assertIsNone(_load(cx, claim.attempt_id))
            self.assertEqual(cx.execute("SELECT id FROM v3_attempts WHERE run_id=? AND node_id=?",
                                        (run, verify_node)).fetchall(), [])
        self.assertIsNone(reopen_private_claimed_export(store, run, claim.attempt_id))
        with self.assertRaises(APIError) as unlisted:
            V3API(store.legacy, store.scope, enabled=True).run(run)
        self.assertEqual(unlisted.exception.code, "RUN_UNAVAILABLE")
