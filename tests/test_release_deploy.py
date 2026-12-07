import importlib.machinery
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / "deploy" / "node404" / "deploy-cutline"
loader = importlib.machinery.SourceFileLoader("release_deploy", str(path))
spec = importlib.util.spec_from_loader(loader.name, loader)
app = importlib.util.module_from_spec(spec)
loader.exec_module(app)
OLD = "cutline-studio-studio:release-1f4682035fa7"
NEW = app.REGISTRY + "@sha256:" + "a" * 64
FLAGS = {"CUTLINE_PUBLIC_SIGNUP":"1","CUTLINE_PUBLIC_LIVE":"0","CUTLINE_ENABLE_TOPIC_SUGGESTIONS":"1"}


class ReleaseDeployTests(unittest.TestCase):
    def test_restricts_image_namespace_and_format(self):
        for image in (OLD, NEW):
            self.assertTrue(app.image_allowed(image))
        for image in ("ubuntu:latest", "ghcr.io/imtusharsingh/reelforge-app:main",
                      app.REGISTRY + ":main", NEW + "x"):
            self.assertFalse(app.image_allowed(image))

    def test_idle_check_includes_member_databases_and_refuses_missing_root(self):
        with tempfile.TemporaryDirectory() as temp:
            mount = Path(temp)
            with self.assertRaisesRegex(RuntimeError, "not found"):
                app.assert_idle(mount)
            member = mount / "members" / "fixture"
            member.mkdir(parents=True)
            for directory, state in ((mount, "hold"), (member, "queued")):
                with sqlite3.connect(directory / "studio.sqlite3") as db:
                    db.execute("CREATE TABLE runs(state TEXT)")
                    db.execute("INSERT INTO runs VALUES (?)", (state,))
            with self.assertRaisesRegex(RuntimeError, "queued or running"):
                app.assert_idle(mount)
            with sqlite3.connect(member / "studio.sqlite3") as db:
                db.execute("UPDATE runs SET state='review'")
            app.assert_idle(mount)

    def test_failed_readiness_restores_previous_local_image_without_changing_flags(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            commands = []
            def command(override, *args):
                data = json.loads(override.read_text())["services"]["studio"]
                self.assertEqual(data["environment"], dict(FLAGS, CUTLINE_ADMISSION_LOCK=app.GATE_TARGET))
                self.assertTrue(data["volumes"][0]["read_only"])
                self.assertFalse(data["volumes"][0]["bind"]["create_host_path"])
                commands.append((data["image"], args))
                return "disposable-compose",
            with patch.multiple(app, CONFIG=config, compose=command), patch.object(app, "invoke"), \
                 patch.object(app, "assert_gate_mounted"), patch.object(app, "verify", side_effect=[RuntimeError("not ready"), None]):
                with self.assertRaisesRegex(RuntimeError, "not ready"):
                    app.switch(NEW, OLD, FLAGS)
            self.assertEqual([image for image, args in commands if args[0] == "up"], [NEW, OLD])
            self.assertFalse((config / "current.image.json").exists())

    def test_missing_legacy_gate_refuses_production_rollout(self):
        with patch.object(app, "output", return_value="[]"):
            with self.assertRaisesRegex(RuntimeError,"controlled bootstrap"):
                app.assert_gate_mounted()

    def test_readiness_retries_startup_connection_reset(self):
        with patch.object(app, "probe", side_effect=[ConnectionResetError(), 200, 200, 401, 200]), patch.object(app.time, "sleep") as sleep:
            app.verify(FLAGS)
        sleep.assert_called_once_with(1)

    def test_verify_never_accepts_anonymous_run_listing(self):
        with patch.object(app, "probe", side_effect=[200, 200, 200]):
            with self.assertRaisesRegex(RuntimeError, "anonymous"):
                app.verify(FLAGS)


if __name__ == "__main__":
    unittest.main()

