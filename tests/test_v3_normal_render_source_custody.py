"""Hosted normal Render source-custody failure evidence, without fabricated inputs."""
from hashlib import sha256
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.long_silent_execution import LONG_SILENT_COMPILER
from cutline.v3.store import V3Store

import test_v3_long_silent_app as existing


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires the hosted native media toolchain")
class NormalRenderSourceCustodyTests(unittest.TestCase):
    call = existing.LongSilentAppTests.call
    setUp = existing.LongSilentAppTests.setUp
    offer = existing.LongSilentAppTests.offer
    admission = existing.LongSilentAppTests.admission

    def _restart(self):
        self.legacy = Store(self.legacy.root, require_existing=True)
        self.studio = Studio(self.legacy, "offline-long-app-fixture")
        self.graph = V3Store(self.legacy, self.scope, initialize=False)
        self.assets = AssetStore(self.graph)

    def _attempts(self, run, kind):
        with self.graph.tx(False) as cx:
            return [tuple(row) for row in cx.execute(
                "SELECT a.id,a.state,a.transport,a.receipt,a.asset_revision_id,a.request_digest "
                "FROM v3_attempts a JOIN v3_nodes n USING (run_id,node_id) "
                "WHERE a.run_id=? AND n.kind=? ORDER BY a.rowid", (run, kind))]

    def test_missing_and_mp4_header_only_sources_hold_actual_render(self):
        draft = existing.draft((299, 377, 338, 367, 420), minimum=1801)
        status, _, plan = self.offer(draft)
        self.assertEqual(status, 200, plan)
        status, _, admitted = self.admission(plan, request="normal-native-source-custody")
        self.assertEqual(status, 201, admitted)
        run = admitted["id"]
        route = f"/api/v3/runs/{run}"
        revision = self.graph.load_revision(run)
        self.assertEqual(revision.compiler_version, LONG_SILENT_COMPILER)
        producer = WorkspaceWorker(self.studio, None, "default", self.legacy)
        for _ in revision.nodes:
            self.assertTrue(producer.tick(), self.graph.get_run(run))
            if "_timeline" in self.graph.completed_assets(run):
                break
        pins = self.graph.completed_assets(run)
        self.assertIn("_timeline", pins)
        self.assertNotIn("_render", pins)
        self.assertNotIn("_verification", pins)
        self.assertEqual(self._attempts(run, "render"), [])
        shots = self._attempts(run, "video")
        self.assertEqual(len(shots), 5)
        self.assertTrue(all(row[1:4] == ("completed", "local", None) for row in shots))

        source = self.assets.get(pins["shot_0"])
        source_path = self.assets.path(source, verify=True)
        with source_path.open("rb") as handle:
            prefix = handle.read(8)
            size = int.from_bytes(prefix[:4], "big")
            self.assertEqual(prefix[4:], b"ftyp")
            self.assertTrue(8 <= size <= 4096 and size < source.size_bytes)
            original_header = prefix + handle.read(size - len(prefix))
        self.assertEqual(len(original_header), size)
        self.assertNotEqual(sha256(original_header).hexdigest(), source.sha256)
        work = self.assets.private_directory("work")
        baseline_work = set(work.iterdir())
        failed = []

        for fault in ("missing", "header_only"):
            with self.subTest(source_fault=fault):
                # Change only the retained bytes, not a single request, asset,
                # producer or measured timeline record. Restore the exact
                # original file even if the product assertion fails.
                backup = source_path.with_suffix(".original-test-fixture")
                source_path.rename(backup)
                try:
                    if fault == "header_only":
                        with source_path.open("xb") as truncated:
                            truncated.write(original_header)
                        self.assertEqual(source_path.stat().st_size, size)
                    else:
                        self.assertFalse(source_path.exists())
                    worker = WorkspaceWorker(self.studio, None, "default", self.legacy)
                    with patch("cutline.v3.media_probe.ToolRunner.run",
                               side_effect=AssertionError("Invalid source cannot reach decode or mux.")) as tools:
                        self.assertTrue(worker.tick(), self.graph.get_run(run))
                    tools.assert_not_called()
                    self.assertEqual(set(work.iterdir()), baseline_work)
                    status, _, result = self.call(route)
                    self.assertEqual(status, 200, result)
                    self.assertEqual(result["state"], "hold", result)
                    self.assertEqual(result["exports"], [])
                    self.assertEqual(self.graph.completed_assets(run), pins)
                    actual = self._attempts(run, "render")
                    self.assertEqual(actual[:-1], failed)
                    self.assertEqual(actual[-1][1:5], ("failed", "local", None, None))
                    if failed:
                        self.assertEqual(actual[-1][5], failed[-1][5])
                    failed = actual
                finally:
                    backup.replace(source_path)
                self._restart()
                self.assertEqual(self.graph.get_run(run)["state"], "hold")
                self.assertEqual(self.assets.get(source.revision_id), source)
                self.assertEqual(self.assets.path(source, verify=True), Path(source_path))
                self.assertEqual(self.graph.completed_assets(run), pins)
                self.assertEqual(self._attempts(run, "video"), shots)
                self.assertEqual(self._attempts(run, "render"), failed)
                status, _, queued = self.call(f"{route}/resume", data={"api_version": API_VERSION})
                self.assertEqual(status, 200, queued)
                self.assertEqual(queued["state"], "queued", queued)
                self.assertEqual(queued["exports"], [])
                self.assertEqual(self.graph.completed_assets(run), pins)
        with self.graph.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT COUNT(*) FROM budget_records").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT COUNT(*) FROM v3_spend_reservations").fetchone()[0], 0)
        self.no_socket.assert_not_called()
