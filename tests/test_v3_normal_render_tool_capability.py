"""Hosted failure injection for the real private Render capability preflight."""
import shutil
import unittest
from unittest.mock import patch

from cutline.v3.api import API_VERSION
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.long_silent_execution import LONG_SILENT_COMPILER
from cutline.v3.media_probe import ToolRunner

import test_v3_long_silent_app as app
import test_v3_normal_render_source_custody as custody


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires the hosted native media toolchain")
class NormalRenderToolCapabilityTests(unittest.TestCase):
    call = app.LongSilentAppTests.call
    setUp = app.LongSilentAppTests.setUp
    offer = app.LongSilentAppTests.offer
    admission = app.LongSilentAppTests.admission
    _restart = custody.NormalRenderSourceCustodyTests._restart
    _attempts = custody.NormalRenderSourceCustodyTests._attempts

    def test_missing_required_filter_or_encoder_stops_before_normalization(self):
        draft = app.draft((299, 377, 338, 367, 420), minimum=1801)
        status, _, plan = self.offer(draft)
        self.assertEqual(status, 200, plan)
        status, _, result = self.admission(plan, request="normal-native-tool-capability")
        self.assertEqual(status, 201, result)
        run = result["id"]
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
        sources = {logical: self.assets.get(asset_id) for logical, asset_id in pins.items()}
        shots = self._attempts(run, "video")
        self.assertEqual(len(shots), 5)
        self.assertTrue(all(row[1:4] == ("completed", "local", None) for row in shots))
        failed = self._attempts(run, "render")
        self.assertEqual(failed, [])
        work = self.assets.private_directory("work")
        baseline_work = set(work.iterdir())
        real_run = ToolRunner.run

        for flag, capability, commands in (
            ("-filters", b"setpts", ("-filters",)),
            ("-encoders", b"libx264", ("-filters", "-encoders")),
        ):
            with self.subTest(missing=capability):
                queried = []
                removed = []

                def with_missing_capability(runner, tool, args, **options):
                    # Run the genuine bounded discovery processes; conceal only the
                    # selected row from the production preflight. Never replace
                    # retained media, reports, timings, or expected digests.
                    self.assertEqual(tool, "ffmpeg")
                    self.assertEqual(len(args), 3, args)
                    self.assertEqual(list(args[:2]), ["-v", "error"])
                    self.assertIn(args[2], commands)
                    self.assertEqual(options["cwd"].parent, work)
                    queried.append(args[2])
                    output = real_run(runner, tool, args, **options)
                    if args[2] != flag:
                        return output
                    lines = output.splitlines(keepends=True)
                    matching = [line for line in lines if line.split()[1:2] == [capability]]
                    self.assertEqual(len(matching), 1, capability)
                    removed.append(capability)
                    return b"".join(line for line in lines if line != matching[0])

                worker = WorkspaceWorker(self.studio, None, "default", self.legacy)
                with patch.object(ToolRunner, "run", new=with_missing_capability):
                    self.assertTrue(worker.tick(), self.graph.get_run(run))
                self.assertEqual(tuple(queried), commands)
                self.assertEqual(removed, [capability])
                self.assertEqual(set(work.iterdir()), baseline_work)
                held = self.graph.get_run(run)
                self.assertEqual(held["state"], "hold", held)
                self.assertTrue(held["public_error"].startswith("TOOL_CAPABILITY:"), held["public_error"])
                status, _, visible = self.call(route)
                self.assertEqual(status, 200, visible)
                self.assertEqual(visible["exports"], [])
                self.assertEqual(self.graph.completed_assets(run), pins)
                attempts = self._attempts(run, "render")
                self.assertEqual(attempts[:-1], failed)
                self.assertEqual(attempts[-1][1:5], ("failed", "local", None, None))
                if failed:
                    self.assertEqual(attempts[-1][5], failed[-1][5])
                failed = attempts

                self._restart()
                self.assertEqual(self.graph.get_run(run)["state"], "hold")
                self.assertEqual(self._attempts(run, "video"), shots)
                self.assertEqual(self._attempts(run, "render"), failed)
                self.assertEqual(self._attempts(run, "audio"), [])
                self.assertEqual(self.graph.completed_assets(run), pins)
                for logical, asset_id in pins.items():
                    asset = self.assets.get(asset_id)
                    self.assertEqual(asset, sources[logical])
                    self.assets.path(asset, verify=True)
                status, _, queued = self.call(f"{route}/resume", data={"api_version": API_VERSION})
                self.assertEqual(status, 200, queued)
                self.assertEqual(queued["state"], "queued", queued)
                self.assertEqual(queued["exports"], [])
                self.assertEqual(self.graph.completed_assets(run), pins)
        with self.graph.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT COUNT(*) FROM budget_records").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT COUNT(*) FROM v3_spend_reservations").fetchone()[0], 0)
        self.no_socket.assert_not_called()
