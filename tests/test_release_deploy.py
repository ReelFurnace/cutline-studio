import importlib.machinery
import importlib.util
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from cutline.db import Store

path = Path(__file__).resolve().parents[1] / "deploy" / "node404" / "deploy-cutline"
loader = importlib.machinery.SourceFileLoader("release_deploy", str(path))
spec = importlib.util.spec_from_loader(loader.name, loader)
app = importlib.util.module_from_spec(spec)
loader.exec_module(app)
OLD = "cutline-studio-studio:release-1f4682035fa7"
NEW = app.REGISTRY + "@sha256:" + "a" * 64
FLAGS = {"CUTLINE_PUBLIC_SIGNUP":"1","CUTLINE_PUBLIC_LIVE":"1","CUTLINE_ENABLE_TOPIC_SUGGESTIONS":"1"}
PAID_OFF = {
    "CUTLINE_ENABLE_LIVE": "0",
    "CUTLINE_PUBLIC_LIVE": "0",
    "CUTLINE_ENABLE_TOPIC_SUGGESTIONS": "0",
}
SHA = "b" * 40
DIGEST = NEW.partition("@")[2]
TOKEN = "x" * 32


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
                store = Store(directory)
                rid = store.create("Disposable deployment fixture", "Kore", "fixture", 0)
                with store.tx() as db:
                    db.execute("UPDATE runs SET state=? WHERE id=?", (state, rid))
            with self.assertRaisesRegex(RuntimeError, "queued or running"):
                app.assert_idle(mount)
            with sqlite3.connect(member / "studio.sqlite3") as db:
                db.execute("UPDATE runs SET state='review'")
            app.assert_idle(mount)

    def exercise_switch(self, *, legacy, activated, verify_effect, expected_error="not ready"):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            marker = config / app.ACCOUNT_BUDGET_MARKER
            if activated:
                marker.write_text("1\n")
            if activated and not legacy:
                (config / app.BUDGET_CONTRACT_MARKER).write_text("1\n")
                (config / app.ASSET_HISTORY_MARKER).write_text("1\n")
            runtime = config / "runtime.json"
            runtime.write_text(json.dumps(FLAGS))
            commands = []
            current = config / "current.image.json"
            def command(override, *args):
                data = json.loads(override.read_text())["services"]["studio"]
                self.assertEqual(data["environment"]["CUTLINE_ADMISSION_LOCK"], app.GATE_TARGET)
                self.assertEqual(data["environment"]["CUTLINE_REQUIRE_EXISTING_DATA"], "1")
                self.assertTrue(data["volumes"][0]["read_only"])
                self.assertFalse(data["volumes"][0]["bind"]["create_host_path"])
                commands.append((data["image"], args[0], data["environment"], marker.exists()))
                if args[0] == "up" and data["image"] == NEW:
                    self.assertTrue(marker.exists(), "Epoch must persist before any capable app runs")
                    self.assertTrue((config / app.BUDGET_CONTRACT_MARKER).exists())
                    self.assertTrue((config / app.ASSET_HISTORY_MARKER).exists())
                    if legacy:
                        saved = json.loads(current.read_text())["services"]["studio"]
                        self.assertEqual(saved["image"], NEW)
                        self.assertEqual(saved["environment"],
                                         dict(FLAGS, **PAID_OFF, CUTLINE_ADMISSION_LOCK=app.GATE_TARGET,
                                              CUTLINE_REQUIRE_EXISTING_DATA="1"))
                return "disposable-compose",
            with patch.multiple(app, CONFIG=config, compose=command), patch.object(app, "invoke"), \
                 patch.object(app, "assert_gate_mounted"), patch.object(app, "verify", side_effect=verify_effect), \
                 patch.object(app, "assert_paid_off") as assert_off:
                with self.assertRaisesRegex(RuntimeError, expected_error):
                    app.switch(NEW, OLD, FLAGS, prior_budget_compatible=not legacy,
                               budget_activated=activated, prior_contract_compatible=not legacy,
                               contract_activated=activated and not legacy,
                               prior_asset_compatible=not legacy, asset_activated=activated and not legacy)
            self.assertTrue(marker.exists())
            self.assertEqual(json.loads(runtime.read_text()), FLAGS)
            self.assertEqual(assert_off.call_count, 1 if legacy else 0)
            self.assertEqual(json.loads(current.read_text())["services"]["studio"]["image"], NEW if legacy else OLD)
            return commands, json.loads(current.read_text())["services"]["studio"]["environment"]

    def test_first_rollout_stops_legacy_before_epoch_and_never_reopens_it(self):
        commands, env = self.exercise_switch(legacy=True, activated=False,
                                             verify_effect=[RuntimeError("not ready")])
        self.assertEqual([(image, command, epoch) for image, command, _, epoch in commands if command != "config"],
                         [(NEW, "stop", False), (NEW, "up", True), (NEW, "stop", True)])
        self.assertEqual({k: env[k] for k in PAID_OFF}, PAID_OFF)
        self.assertEqual(env["CUTLINE_PUBLIC_SIGNUP"], "1")

    def test_compatible_fallback_keeps_rollout_flags(self):
        commands, env = self.exercise_switch(legacy=False, activated=True,
                                             verify_effect=[RuntimeError("not ready"), None])
        self.assertEqual([(image, command) for image, command, _, _ in commands if command != "config"],
                         [(NEW, "up"), (OLD, "up")])
        self.assertEqual({k: env[k] for k in FLAGS}, FLAGS)
        self.assertNotIn("CUTLINE_ENABLE_LIVE", env)

    def test_failed_compatible_fallback_readiness_stops_before_releasing_lock(self):
        commands, env = self.exercise_switch(legacy=False, activated=True,
                                             verify_effect=[RuntimeError("not ready"), RuntimeError("unsafe")],
                                             expected_error="unsafe")
        self.assertEqual([(image, command) for image, command, _, _ in commands if command != "config"],
                         [(NEW, "up"), (OLD, "up"), (OLD, "stop")])
        self.assertEqual({k: env[k] for k in FLAGS}, FLAGS)

    def test_first_contract_transition_keeps_actual_and_saved_paid_features_off(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            (config / app.ACCOUNT_BUDGET_MARKER).write_text("1\n")
            original_runtime = config / "runtime.json"
            original_runtime.write_text(json.dumps(FLAGS))
            app.write_override(config / "current.image.json", OLD, dict(FLAGS, **PAID_OFF))
            with patch.object(app, "CONFIG", config), patch.object(app, "compose", return_value=("fake",)), \
                 patch.object(app, "invoke"), patch.object(app, "assert_gate_mounted"), patch.object(app, "verify"), \
                 patch.object(app, "assert_paid_off") as assert_off:
                app.switch(NEW, OLD, FLAGS, prior_budget_compatible=True, budget_activated=True,
                           prior_contract_compatible=False, contract_activated=False,
                           prior_asset_compatible=False, asset_activated=False)
            self.assertEqual(json.loads(original_runtime.read_text()), FLAGS)
            current = json.loads((config / "current.image.json").read_text())["services"]["studio"]
            self.assertEqual(current["image"], NEW)
            self.assertEqual({k: current["environment"][k] for k in PAID_OFF}, PAID_OFF)
            self.assertEqual((config / app.PAID_ACTIVATION_MARKER).read_text(), "1\n")
            assert_off.assert_called_once()

    def test_rejects_legacy_invocation_before_registry_or_host_access(self):
        with patch.object(app.sys, "argv", ["deploy-cutline", SHA, DIGEST, "actor"]), \
             patch.object(app.sys, "stdin", None), patch.object(app, "deploy") as deploy:
            with self.assertRaisesRegex(RuntimeError, "asset-history-v1 protocol"):
                app.main()
        deploy.assert_not_called()

    def test_accepts_exact_capability_protocol(self):
        argv = ["deploy-cutline", app.ASSET_HISTORY_PROTOCOL, SHA, DIGEST, "actor"]
        with patch.object(app.sys, "argv", argv), patch.object(app.sys, "stdin", io.StringIO(TOKEN + "\n")), \
             patch.object(app, "deploy") as deploy, patch.object(app.os, "umask"):
            app.main()
        deploy.assert_called_once_with(SHA, DIGEST, "actor", TOKEN)

    def test_refuses_paid_legacy_before_registry_or_activation(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            with patch.object(app, "CONFIG", config), patch.object(app, "runtime_config", return_value=FLAGS), \
                 patch.object(app.os, "geteuid", return_value=0), patch.object(app, "protected"), \
                 patch.object(app, "output", side_effect=[OLD, "image-id", "image-id", ""]), \
                 patch.object(app, "image_label", side_effect=["1", "", "", ""]), \
                 patch.object(app, "assert_gate_mounted"), patch.object(app, "invoke") as invoke, \
                 patch.object(app, "exclusive_admission") as gate, patch.object(app, "switch") as switch:
                with self.assertRaisesRegex(RuntimeError, "did not disable paid features"):
                    app.deploy(SHA, DIGEST, "actor", TOKEN)
            invoke.assert_not_called()
            gate.assert_not_called()
            switch.assert_not_called()
            self.assertFalse((config / app.ACCOUNT_BUDGET_MARKER).exists())
            self.assertFalse((config / "current.image.json").exists())

    def test_refuses_immutable_downgrade_before_switch(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(app, "CONFIG", Path(temp)), patch.object(app, "runtime_config", return_value=FLAGS), \
                 patch.object(app.os, "geteuid", return_value=0), patch.object(app, "protected"), \
                 patch.object(app, "output", side_effect=[OLD, "image-id", "image-id", "/disposable", SHA, "/disposable"]), \
                 patch.object(app, "image_label", side_effect=["1", "1", "1", "1", "1", ""]), \
                 patch.object(app, "assert_gate_mounted"), patch.object(app, "assert_paid_off"), patch.object(app, "invoke"), \
                 patch.object(app, "exclusive_admission") as gate, patch.object(app, "switch") as switch:
                with self.assertRaisesRegex(RuntimeError, "refusing downgrade"):
                    app.deploy(SHA, DIGEST, "actor", TOKEN)
            gate.assert_not_called()
            switch.assert_not_called()

    def test_override_is_last_and_all_paid_off_flags_are_verified(self):
        with patch.object(app, "protected", side_effect=lambda p: p):
            compose = app.compose(Path("/disposable/override.json"), "config", "--quiet")
        self.assertEqual(compose[-4:], ("-f", "/disposable/override.json", "config", "--quiet"))
        with patch.object(app, "output", side_effect=["yes", "yes", "yes"]) as inspect:
            app.assert_paid_off()
        self.assertEqual(inspect.call_count, 3)
        for call, name in zip(inspect.call_args_list, PAID_OFF):
            self.assertIn(name + "=0", call.args[-2])
        with patch.object(app, "output", side_effect=["yes", "", "yes"]):
            with self.assertRaisesRegex(RuntimeError, "did not disable"):
                app.assert_paid_off()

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

