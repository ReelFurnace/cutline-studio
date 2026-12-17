"""Hosted-only #84 duration and #86 resource/recovery evidence; no capability expansion."""
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.long_silent_execution import LONG_SILENT_COMPILER
from cutline.v3.long_silent_run import SIDECAR
from cutline.v3.media_probe import ToolRunner, disk_preflight
from cutline.v3.store import V3Store

import test_v3_long_silent_app as existing

_LOWER = (299, 377, 338, 367, 420)
_INTERIOR = (317, 386, 329, 365, 420)


def _box_contents(source, start, end, kind):
    """Find a real ISO BMFF box by bounds, not an unscoped byte substring."""
    matches = []
    while start < end:
        if end - start < 8:
            raise AssertionError("Incomplete MP4 box header")
        size = int.from_bytes(source[start:start + 4], "big")
        name = source[start + 4:start + 8]
        header = 8
        if size == 1:
            if end - start < 16:
                raise AssertionError("Incomplete extended MP4 box header")
            size = int.from_bytes(source[start + 8:start + 16], "big")
            header = 16
        elif size == 0:
            size = end - start
        if not header <= size <= end - start:
            raise AssertionError("MP4 box ends outside its parent")
        if name == kind:
            matches.append((start + header, start + size))
        start += size
    result, = matches
    return result


def _movie_timescale(data):
    movie = _box_contents(data, 0, len(data), b"moov")
    header, end = _box_contents(data, *movie, b"mvhd")
    if end - header < 24 or data[header] not in (0, 1):
        raise AssertionError("Missing supported MP4 movie header")
    offset = header + (12 if data[header] == 0 else 20)
    return int.from_bytes(data[offset:offset + 4], "big")


class LongSilentDurationEdgePlanTests(unittest.TestCase):
    call = existing.LongSilentAppTests.call
    setUp = existing.LongSilentAppTests.setUp
    offer = existing.LongSilentAppTests.offer

    def test_floor_shortfall_is_rejected_before_plan_or_queue_write(self):
        def saved_count():
            with self.graph.tx(False) as cx:
                exists = cx.execute("SELECT 1 FROM sqlite_master WHERE name='v3_api_plans' AND type='table'").fetchone()
                return cx.execute("SELECT count(*) FROM v3_api_plans").fetchone()[0] if exists else 0

        before = saved_count()
        too_short = existing.draft((298, *_LOWER[1:]), minimum=1801)
        planned_below_floor = existing.draft(_INTERIOR, minimum=1818)
        for manifest in (too_short, planned_below_floor):
            with self.subTest(frames=manifest["timeline"]["duration_frames"]):
                status, _, response = self.offer(manifest)
                self.assertEqual(status, 422, response)
                self.assertEqual(response["code"], "LONG_SILENT_PROFILE")
        self.assertEqual(saved_count(), before)
        with self.graph.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
        self.assertEqual(self.graph.list_runs(), [])
        self.no_socket.assert_not_called()


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires the hosted native media toolchain")
class LongSilentDurationEdgeNativeHostedTests(unittest.TestCase):
    call = existing.LongSilentAppTests.call
    setUp = existing.LongSilentAppTests.setUp
    offer = existing.LongSilentAppTests.offer
    admission = existing.LongSilentAppTests.admission

    def test_actual_1801_frame_floor_recovers_low_disk_and_process_timeout(self):
        self._check_native_edge(_LOWER, floor=1801, frames=1801, low_disk=True)

    def test_actual_1817_frame_interior_retains_1811_minimum_after_restart(self):
        self._check_native_edge(_INTERIOR, floor=1811, frames=1817, cancel_later_mux=True)

    def _restart(self):
        self.legacy = Store(self.legacy.root, require_existing=True)
        self.studio = Studio(self.legacy, "offline-long-app-fixture")
        self.graph = V3Store(self.legacy, self.scope, initialize=False)
        self.assets = AssetStore(self.graph)

    def _pins(self, run):
        return {logical: (asset_id, self.assets.get(asset_id).sha256)
                for logical, asset_id in self.graph.completed_assets(run).items()}

    def _check_low_disk_resume(self, worker, run, revision):
        observed = []
        work = self.assets.private_directory("work")

        def with_exhausted_volume(directory, *, required_bytes, limits):
            self.assertEqual(directory, work)
            self.assertGreater(required_bytes, 0)
            pins = self._pins(run)
            shots = {key for key in pins if key.startswith("shot_")}
            self.assertEqual(len(shots), 5)
            self.assertIn("_timeline", pins)
            self.assertNotIn("_render", pins)
            self.assertNotIn("_verification", pins)
            observed.append(pins)
            # Simulate only free space. Run the real native preflight, which
            # must reject insufficient capacity before creating a candidate.
            with patch("cutline.v3.media_probe.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
                return disk_preflight(directory, required_bytes=required_bytes, limits=limits)

        baseline_work = set(work.iterdir())
        with patch("cutline.v3.hard_cut_native_long_silent.disk_preflight", side_effect=with_exhausted_volume):
            for _ in range(len(revision.nodes)):
                self.assertTrue(worker.tick(), self.graph.get_run(run))
                if self.graph.get_run(run)["state"] == "hold":
                    break
        expected, = observed
        held = self.graph.get_run(run)
        self.assertEqual(held["state"], "hold", held)
        self.assertIn("MEDIA_DISK_SPACE", held["public_error"])
        self.assertEqual(self._pins(run), expected)
        self.assertEqual(set(work.iterdir()), baseline_work)
        self.assertEqual(self.call(f"/api/v3/runs/{run}")[2]["exports"], [])
        with self.graph.tx(False) as cx:
            attempts = cx.execute("SELECT a.state,a.transport,a.receipt,a.asset_revision_id "
                                  "FROM v3_attempts a JOIN v3_nodes n USING (run_id,node_id) "
                                  "WHERE a.run_id=? AND n.kind='render'", (run,)).fetchall()
            self.assertEqual([tuple(row) for row in attempts], [("failed", "local", None, None)])

        self._restart()
        self.assertEqual(self.graph.get_run(run)["state"], "hold")
        self.assertEqual(self.graph.get_run(run)["attempt_count"], held["attempt_count"])
        self.assertEqual(self._pins(run), expected)
        for asset_id, _ in expected.values():
            self.assets.path(self.assets.get(asset_id), verify=True)
        self.assertEqual(self.call(f"/api/v3/runs/{run}")[2]["exports"], [])
        status, _, resumed = self.call(f"/api/v3/runs/{run}/resume", data={"api_version": API_VERSION})
        self.assertEqual(status, 200, resumed)
        self.assertEqual(self._pins(run), expected)
        return expected

    def _suspend_exact_ffmpeg(self, command, process, kwargs):
        self.assertTrue(kwargs["start_new_session"])
        executable = shutil.which("ffmpeg")
        self.assertIsNotNone(executable)
        expected = Path(executable).resolve(strict=True)
        self.assertEqual(Path(command[command.index("--") + 1]).resolve(strict=True), expected)
        exe = Path("/proc") / str(process.pid) / "exe"
        deadline = time.monotonic() + 1.0
        # Popen initially returns the prlimit wrapper. Pin only the actual
        # FFmpeg program image once the same PID has performed exec.
        while time.monotonic() < deadline and process.poll() is None:
            try:
                if exe.samefile(expected):
                    self.assertEqual(os.getpgid(process.pid), process.pid)
                    os.killpg(process.pid, signal.SIGSTOP)
                    self.assertIsNone(process.poll())
                    self.assertTrue(exe.samefile(expected))
                    return
            except FileNotFoundError:
                pass
            time.sleep(0.005)
        self.fail("The native FFmpeg process did not reach its verified executable before the fixture deadline.")

    def _check_normalize_process_timeout(self, worker, run, expected):
        # Keep the real first normalize command, process creation and pipe
        # handling. Reduce only its per-process budget and suspend this new
        # process group so a fast runner cannot finish before that deadline.
        work = self.assets.private_directory("work")
        baseline_work = set(work.iterdir())
        process_budget = 2.0
        real_run = ToolRunner.run
        real_popen = subprocess.Popen
        observed = []

        def live_process(runner, tool, args, **kwargs):
            if tool != "ffmpeg" or args[-1] != "normalized_000.mp4":
                return real_run(runner, tool, args, **kwargs)
            self.assertGreater(kwargs["timeout"], process_budget)
            self.assertEqual(kwargs["cwd"].parent, work)
            return real_run(runner, tool, args, **{**kwargs, "timeout": process_budget})

        def suspend_normalizer(command, **kwargs):
            process = real_popen(command, **kwargs)
            if command[-1] != "normalized_000.mp4":
                return process
            try:
                self._suspend_exact_ffmpeg(command, process, kwargs)
                observed.append(process)
                return process
            except BaseException:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
                process.stdout.close()
                process.stderr.close()
                raise

        before_attempts = self.graph.get_run(run)["attempt_count"]
        with patch.object(ToolRunner, "run", new=live_process), patch(
                "cutline.v3.media_probe.subprocess.Popen", side_effect=suspend_normalizer):
            self.assertTrue(worker.tick(), self.graph.get_run(run))
        normalizer, = observed
        self.assertEqual(normalizer.returncode, -signal.SIGKILL)
        self.assertTrue(normalizer.stdout.closed)
        self.assertTrue(normalizer.stderr.closed)
        self.assertEqual(set(work.iterdir()), baseline_work)
        self._restart()
        held = self.graph.get_run(run)
        self.assertEqual(held["state"], "hold", held)
        self.assertIn("MEDIA_TIMEOUT", held["public_error"])
        self.assertFalse(held["cancel_requested"])
        self.assertEqual(held["attempt_count"], before_attempts + 1)
        self.assertEqual(self._pins(run), expected)
        self.assertEqual(self.call(f"/api/v3/runs/{run}")[2]["exports"], [])
        for asset_id, _ in expected.values():
            self.assets.path(self.assets.get(asset_id), verify=True)
        with self.graph.tx(False) as cx:
            failed = cx.execute("SELECT a.state,a.transport,a.receipt,a.asset_revision_id "
                                "FROM v3_attempts a JOIN v3_nodes n USING (run_id,node_id) "
                                "WHERE a.run_id=? AND n.kind='render' ORDER BY a.rowid", (run,)).fetchall()
            self.assertEqual([tuple(row) for row in failed], [("failed", "local", None, None)] * 2)
        status, _, resumed = self.call(f"/api/v3/runs/{run}/resume", data={"api_version": API_VERSION})
        self.assertEqual(status, 200, resumed)
        self.assertEqual(self._pins(run), expected)

    def _check_active_mux_cancel(self, prior_run, prior_pins, prior_review_path, prior_review_data, prior_review):
        # A separate, differently pinned run must not replace the already
        # technically verified prior output or rewrite its Review evidence.
        status, _, plan = self.offer(existing.draft(_LOWER, minimum=1801))
        self.assertEqual(status, 200, plan)
        status, _, admitted = self.admission(plan, request="normal-native-mux-cancellation")
        self.assertEqual(status, 201, admitted)
        run = admitted["id"]
        self.assertNotEqual(run, prior_run)
        worker = WorkspaceWorker(self.studio, None, "default", self.legacy)
        revision = self.graph.load_revision(run)
        work = self.assets.private_directory("work")
        baseline_work = set(work.iterdir())
        real_popen = subprocess.Popen
        observed = []

        def cancel_at_live_mux(command, **kwargs):
            process = real_popen(command, **kwargs)
            # This exact internal alias identifies the real serial mux, not
            # fixture generation, normalization, probes or Verify.
            if "normalized.ffconcat" not in command:
                return process
            try:
                self.assertEqual(Path(kwargs["cwd"]).parent, work)
                self._suspend_exact_ffmpeg(command, process, kwargs)
                pins = self._pins(run)
                self.assertEqual(len([key for key in pins if key.startswith("shot_")]), 5)
                self.assertIn("_timeline", pins)
                self.assertNotIn("_render", pins)
                self.assertNotIn("_verification", pins)
                status, _, cancelled = self.call(f"/api/v3/runs/{run}/cancel", data={"api_version": API_VERSION})
                self.assertEqual(status, 200, cancelled)
                self.assertIsNone(process.poll())
                observed.append((process, pins))
                return process
            except BaseException:
                # An assertion/fixture failure before ToolRunner receives the
                # handle must not leave a suspended subprocess behind.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
                process.stdout.close()
                process.stderr.close()
                raise

        with patch("cutline.v3.media_probe.subprocess.Popen", side_effect=cancel_at_live_mux):
            for _ in revision.nodes:
                self.assertTrue(worker.tick(), self.graph.get_run(run))
                if self.graph.get_run(run)["state"] in ("hold", "cancelled"):
                    break
        (mux, retained), = observed
        self.assertEqual(mux.returncode, -signal.SIGKILL)
        self.assertTrue(mux.stdout.closed)
        self.assertTrue(mux.stderr.closed)
        self.assertEqual(set(work.iterdir()), baseline_work)
        self._restart()
        stopped = self.graph.get_run(run)
        self.assertEqual(stopped["state"], "cancelled", stopped)
        self.assertIn("MEDIA_CANCELLED", stopped["public_error"])
        self.assertEqual(self._pins(run), retained)
        self.assertEqual(self.call(f"/api/v3/runs/{run}")[2]["exports"], [])
        self.assertEqual(self._pins(prior_run), prior_pins)
        status, _, old = self.call(f"/api/v3/runs/{prior_run}")
        self.assertEqual(status, 200, old)
        self.assertEqual(old["state"], "review")
        files = {item["label"]: item for item in old["exports"]}
        for label, logical in (("Clean video", "_render"), ("Captions", "_captions"),
                               ("Technical evidence", "_verification")):
            with self.subTest(prior_output=label):
                item = files[label]
                revision_id, digest = prior_pins[logical]
                self.assertEqual(item["revision_id"], revision_id)
                exact = self.assets.path(self.assets.get(revision_id), verify=True).read_bytes()
                self.assertEqual(hashlib.sha256(exact).hexdigest(), digest)
                fetch, _, body = self.call(item["url"])
                self.assertEqual(fetch, 200)
                self.assertEqual(body, json.loads(exact) if logical == "_verification" and isinstance(body, dict) else exact)
        status, _, replay = self.call(prior_review_path, data=prior_review_data)
        self.assertEqual(status, 200, replay)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["session_id"], prior_review["session_id"])
        self.assertEqual(replay["binding"], prior_review["binding"])

        status, _, resumed = self.call(f"/api/v3/runs/{run}/resume", data={"api_version": API_VERSION})
        self.assertEqual(status, 200, resumed)
        worker = WorkspaceWorker(self.studio, None, "default", self.legacy)
        for _ in revision.nodes:
            self.assertTrue(worker.tick(), self.graph.get_run(run))
            if self.graph.get_run(run)["state"] == "review":
                break
        self.assertEqual(self.graph.get_run(run)["state"], "review")
        final_pins = self._pins(run)
        self.assertEqual({key: final_pins[key] for key in retained}, retained)
        self.assertNotEqual(final_pins["_render"], prior_pins["_render"])
        self.assertEqual(self._pins(prior_run), prior_pins)
        with self.graph.tx(False) as cx:
            attempts = cx.execute("SELECT a.state,a.transport,a.receipt,a.asset_revision_id "
                                  "FROM v3_attempts a JOIN v3_nodes n USING (run_id,node_id) "
                                  "WHERE a.run_id=? AND n.kind='render' ORDER BY a.rowid", (run,)).fetchall()
            self.assertEqual([tuple(row) for row in attempts], [
                ("failed", "local", None, None), ("completed", "local", None, final_pins["_render"][0])])
            shot_attempts = cx.execute("SELECT COUNT(*) FROM v3_attempts a JOIN v3_nodes n USING (run_id,node_id) "
                                       "WHERE a.run_id=? AND n.kind='video'", (run,)).fetchone()[0]
            self.assertEqual(shot_attempts, 5)

    def _check_native_edge(self, lengths, *, floor, frames, low_disk=False, cancel_later_mux=False):
        self.assertEqual(sum(lengths), frames)
        draft = existing.draft(lengths, minimum=floor)
        status, _, plan = self.offer(draft)
        self.assertEqual(status, 200, plan)
        self.assertEqual(plan["summary"], {"duration_frames": frames, "fps": 30, "shots": 5})
        self.assertFalse(plan["provider_dispatch_authorized"])
        self.assertEqual(plan["cost"]["provider_calls"], 0)
        request = f"native-long-duration-{frames}"
        status, _, admitted = self.admission(plan, request=request)
        self.assertEqual(status, 201, admitted)
        run = admitted["id"]
        revision = self.graph.load_revision(run)
        self.assertEqual(revision.compiler_version, LONG_SILENT_COMPILER)
        self.assertEqual(revision.manifest["duration_policy"], {"minimum_frames": floor,
                                                               "target_frames": None, "maximum_frames": None})

        worker = WorkspaceWorker(self.studio, None, "default", self.legacy)
        retained = {}
        if low_disk:
            retained = self._check_low_disk_resume(worker, run, revision)
            worker = WorkspaceWorker(self.studio, None, "default", self.legacy)
            self._check_normalize_process_timeout(worker, run, retained)
            worker = WorkspaceWorker(self.studio, None, "default", self.legacy)
        for _ in range(len(revision.nodes)):
            before = self._pins(run)
            if {"_render", "_timeline", "_captions"} <= before.keys():
                break
            self.assertTrue(worker.tick(), self.graph.get_run(run))
        else:
            self.fail("The real worker did not reach the pre-Verify native custody boundary.")
        self.assertEqual({key: before[key] for key in retained}, retained)
        if low_disk:
            with self.graph.tx(False) as cx:
                render_states = cx.execute("SELECT a.state FROM v3_attempts a JOIN v3_nodes n USING (run_id,node_id) "
                                           "WHERE a.run_id=? AND n.kind='render' ORDER BY a.rowid", (run,)).fetchall()
                self.assertEqual([row[0] for row in render_states], ["failed", "failed", "completed"])
        before_attempts = self.graph.get_run(run)["attempt_count"]
        self.assertNotIn("_verification", before)
        self.assertEqual(len({before[n][0] for n in before if n.startswith("shot_")}), 5)
        self.assertEqual(self.call(f"/api/v3/runs/{run}")[2]["exports"], [])

        # Restart after real Media Render and Captions, but before Verify.
        # No media bytes or receipts are injected and no source is rendered again.
        self._restart()
        self.assertEqual(self.graph.load_revision(run), revision)
        self.assertEqual(self._pins(run), before)
        self.assertEqual(self.graph.get_run(run)["attempt_count"], before_attempts)
        self.assertEqual(self.call(f"/api/v3/runs/{run}")[2]["exports"], [])
        worker = WorkspaceWorker(self.studio, None, "default", self.legacy)
        self.assertTrue(worker.tick(), self.graph.get_run(run))
        self.assertEqual(self.graph.get_run(run)["state"], "review", self.graph.get_run(run))
        self.assertEqual(self.graph.get_run(run)["attempt_count"], before_attempts + 1)
        after = self._pins(run)
        self.assertEqual({k: v for k, v in after.items() if k != "_verification"}, before)

        status, _, result = self.call(f"/api/v3/runs/{run}")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["state"], "review")
        exported = {record["label"]: record for record in result["exports"]}
        self.assertEqual(exported["Clean video"]["revision_id"], before["_render"][0])
        self.assertEqual(exported["Captions"]["revision_id"], before["_captions"][0])
        self.assertEqual(exported["Technical evidence"]["revision_id"], after["_verification"][0])
        report_asset = self.assets.get(after["_verification"][0])
        report = json.loads(self.assets.path(report_asset, verify=True).read_bytes())
        native = report["long_silent_native"]
        self.assertEqual((native["video_frames"], native["exclusive_video_end_ticks"],
                          native["program_samples_per_channel"]), (frames, frames * 512, frames * 1600))
        self.assertEqual(native["slot_frames"], list(lengths))
        self.assertTrue(frames * 1600 <= native["decoded_samples_per_channel"] <= frames * 1600 + 1024)
        self.assertEqual(Fraction(report["video"]["duration_num"], report["video"]["duration_den"]),
                         Fraction(frames, 30))
        self.assertEqual(report["artifact_sha256"], before["_render"][1])
        self.assertEqual(report["timeline_digest"], before["_timeline"][1])
        self.assertEqual((report["technical_status"], report["creative_status"]), ("pass", "not_reviewed"))
        self.assertEqual(len(report["motion_samples"]), 5)
        self.assertTrue(all(item["different_samples"] for item in report["motion_samples"]))

        # Compare route output to durable exact bytes, then restart a second
        # time after Review and replay the same idempotent Review request.
        video_status, _, payload = self.call(exported["Clean video"]["url"])
        self.assertEqual(video_status, 200)
        self.assertEqual(len(payload), native["candidate_bytes"])
        self.assertEqual(hashlib.sha256(payload).hexdigest(), before["_render"][1])
        self.assertEqual(_movie_timescale(payload), 384_000)
        cap_status, _, caps = self.call(exported["Captions"]["url"])
        self.assertEqual((cap_status, caps), (200, SIDECAR))
        review_path = f"/api/v3/runs/{run}/review-sessions"
        review_data = {"api_version": API_VERSION, "request_id": f"check-native-review-{frames}"}
        status, _, review = self.call(review_path, data=review_data)
        self.assertEqual(status, 201, review)
        self.assertEqual(review["binding"]["context"]["frames"], frames)
        self.assertFalse(review["quality_accepted"])
        self.assertFalse(review["provider_dispatch_authorized"])
        self._restart()
        self.assertEqual(self._pins(run), after)
        status, _, replay = self.call(review_path, data=review_data)
        self.assertEqual(status, 200, replay)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["session_id"], review["session_id"])
        self.assertEqual(replay["binding"], review["binding"])
        self.assertEqual(self.graph.get_run(run)["attempt_count"], before_attempts + 1)
        if cancel_later_mux:
            self._check_active_mux_cancel(run, after, review_path, review_data, review)
        with self.graph.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
        self.no_socket.assert_not_called()
