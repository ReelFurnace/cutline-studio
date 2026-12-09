"""Disposable host configuration and mocked image operations; no Docker access."""
from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cutline.v3 import asset_history
import test_release_deploy as release
import test_v3_runtime as runtime

app = release.app


class Interrupted(BaseException):
    pass


class AssetEpochReleaseTests(unittest.TestCase):
    def case(self):
        case = runtime.RuntimeTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def epochs(self, config, *, asset=True):
        (config / "release.lock").touch()
        names = [app.ACCOUNT_BUDGET_MARKER, app.BUDGET_CONTRACT_MARKER]
        if asset:
            names.append(app.ASSET_HISTORY_MARKER)
        for name in names:
            (config / name).write_text("1\n")

    @contextmanager
    def deployment(self, config, mount, *, previous=release.OLD, prior_asset="1", incoming_asset="1", revision=release.SHA):
        def output(*args):
            if args[:2] == (app.DOCKER, "inspect"):
                if args[3] == "{{.Config.Image}}":
                    return previous
                if args[3] == "{{.Image}}":
                    return "retained-image-id"
            if args[:3] == (app.DOCKER, "image", "inspect"):
                if args[4] == "{{.Id}}":
                    return "retained-image-id"
                if 'org.opencontainers.image.revision' in args[4]:
                    return revision
            if args[:3] == (app.DOCKER, "volume", "inspect"):
                return str(mount)
            raise AssertionError("Unexpected image inspection fixture")

        def label(image, name):
            if name == app.ASSET_HISTORY_LABEL:
                return prior_asset if image == previous else incoming_asset
            self.assertIn(name, (app.GATE_LABEL, app.ACCOUNT_BUDGET_LABEL, app.BUDGET_CONTRACT_LABEL))
            return "1"

        with patch.object(app, "CONFIG", config), patch.object(app.os, "geteuid", return_value=0), \
                patch.object(app, "protected", side_effect=lambda path: path), \
                patch.object(app, "runtime_config", return_value=release.FLAGS), \
                patch.object(app, "output", side_effect=output), patch.object(app, "image_label", side_effect=label), \
                patch.object(app, "assert_gate_mounted"), patch.object(app, "assert_paid_off") as off, \
                patch.object(app, "exclusive_admission") as gate, patch.object(app, "invoke") as invoke, \
                patch.object(app, "switch") as switch, patch.object(app, "verify") as verify:
            yield SimpleNamespace(off=off, gate=gate, invoke=invoke, switch=switch, verify=verify)

    def test_spending_only_protocol_cannot_authorize_the_new_helper(self):
        for protocol in (app.ACCOUNT_BUDGET_PROTOCOL, app.BUDGET_CONTRACT_PROTOCOL):
            with self.subTest(protocol=protocol), patch.object(app.sys, "argv",
                    ["deploy-cutline", protocol, release.SHA, release.DIGEST, "actor"]), \
                    patch.object(app.sys, "stdin", None), patch.object(app, "deploy") as deploy:
                with self.assertRaisesRegex(RuntimeError, "asset-history-v1 protocol"):
                    app.main()
                deploy.assert_not_called()

    def test_image_and_workflow_declare_the_same_capability_and_protocol(self):
        root = Path(__file__).resolve().parents[1]
        self.assertIn(app.ASSET_HISTORY_LABEL + '="1"', (root / "Dockerfile").read_text())
        workflow = (root / ".github/workflows/deploy.yml").read_text()
        self.assertIn(app.ASSET_HISTORY_LABEL, workflow)
        self.assertIn("/usr/local/sbin/deploy-cutline " + app.ASSET_HISTORY_PROTOCOL, workflow)
        self.assertNotIn("/usr/local/sbin/deploy-cutline " + app.BUDGET_CONTRACT_PROTOCOL, workflow)

    def test_activated_epoch_refuses_an_old_reader_before_registry_or_volume_access(self):
        case = self.case()
        app.assert_idle(case.legacy.root, require_contract=True)  # The guard alone is valid.
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            self.epochs(config)
            before = {p.name: p.read_bytes() for p in config.iterdir()}
            with self.deployment(config, case.legacy.root, prior_asset="") as calls:
                with self.assertRaisesRegex(RuntimeError, "activated asset-history contract"):
                    app.deploy(release.SHA, release.DIGEST, "actor", release.TOKEN)
            calls.invoke.assert_not_called()
            calls.gate.assert_not_called()
            calls.switch.assert_not_called()
            self.assertEqual({p.name: p.read_bytes() for p in config.iterdir()}, before)

    def test_spending_compatible_incoming_image_without_reader_capability_is_refused(self):
        case = self.case()
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            self.epochs(config)
            with self.deployment(config, case.legacy.root, incoming_asset="") as calls:
                with self.assertRaisesRegex(RuntimeError, "asset-history reader contract; refusing downgrade"):
                    app.deploy(release.SHA, release.DIGEST, "actor", release.TOKEN)
            calls.gate.assert_not_called()
            calls.switch.assert_not_called()
            self.assertFalse((config / "current.image.json").exists())

    def test_first_asset_transition_requires_actual_paid_off_before_registry(self):
        case = self.case()
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            self.epochs(config, asset=False)
            with self.deployment(config, case.legacy.root, prior_asset="") as calls:
                calls.off.side_effect = RuntimeError("The existing container is not paid-off")
                with self.assertRaisesRegex(RuntimeError, "not paid-off"):
                    app.deploy(release.SHA, release.DIGEST, "actor", release.TOKEN)
            calls.off.assert_called_once()
            calls.invoke.assert_not_called()
            calls.switch.assert_not_called()
            self.assertFalse((config / app.ASSET_HISTORY_MARKER).exists())

    def test_same_image_retry_checks_real_queue_receipt_and_guard_every_time(self):
        for saved_state in ("queued", "accepted", "missing_guard"):
            with self.subTest(saved_state=saved_state), tempfile.TemporaryDirectory() as temp:
                case = self.case()
                if saved_state == "missing_guard":
                    with case.legacy.tx() as cx:
                        cx.execute("DROP TRIGGER " + asset_history.GUARD_NAME)
                else:
                    run = case.create()
                    if saved_state == "accepted":
                        claim = case.store.claim_next(run)
                        case.store.record_fixture_dispatch(claim)
                        case.store.accept_fixture(claim, "retained_synthetic_receipt")
                config = Path(temp)
                self.epochs(config)
                before = case.legacy.db.read_bytes()
                with self.deployment(config, case.legacy.root, previous=release.NEW) as calls:
                    with self.assertRaisesRegex(RuntimeError, "queued or running|receipt remains unresolved|asset-history contract"):
                        app.deploy(release.SHA, release.DIGEST, "actor", release.TOKEN)
                calls.gate.assert_called_once()
                calls.invoke.assert_not_called()
                calls.switch.assert_not_called()
                calls.verify.assert_not_called()
                self.assertEqual(case.legacy.db.read_bytes(), before)
                self.assertFalse((config / "current.image.json").exists())

    def test_compatible_same_image_validates_without_mutating_storage_or_host_epoch(self):
        case = self.case()
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            self.epochs(config)
            before = case.legacy.db.read_bytes(), {p.name: p.read_bytes() for p in config.iterdir()}
            with self.deployment(config, case.legacy.root, previous=release.NEW) as calls:
                app.deploy(release.SHA, release.DIGEST, "actor", release.TOKEN)
            calls.gate.assert_called_once()
            calls.invoke.assert_not_called()
            calls.switch.assert_not_called()
            calls.verify.assert_called_once_with(release.FLAGS)
            self.assertEqual((case.legacy.db.read_bytes(), {p.name: p.read_bytes() for p in config.iterdir()}), before)

    def test_same_image_first_epoch_retains_capable_paid_off_configuration(self):
        case = self.case()
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            self.epochs(config, asset=False)
            with self.deployment(config, case.legacy.root, previous=release.NEW) as calls:
                app.deploy(release.SHA, release.DIGEST, "actor", release.TOKEN)
            calls.off.assert_called()
            calls.invoke.assert_not_called()
            calls.switch.assert_not_called()
            calls.verify.assert_called_once_with(dict(release.FLAGS, **app.PAID_OFF))
            self.assertEqual((config / app.ASSET_HISTORY_MARKER).read_text(), "1\n")
            self.assertEqual((config / app.PAID_ACTIVATION_MARKER).read_text(), "1\n")
            saved = json.loads((config / "current.image.json").read_text())["services"]["studio"]
            self.assertEqual(saved["image"], release.NEW)
            self.assertEqual({k: saved["environment"][k] for k in app.PAID_OFF}, app.PAID_OFF)

    def test_same_image_retry_still_requires_the_exact_verified_revision(self):
        case = self.case()
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            self.epochs(config)
            with self.deployment(config, case.legacy.root, previous=release.NEW, revision="c" * 40) as calls:
                with self.assertRaisesRegex(RuntimeError, "current image revision does not match"):
                    app.deploy(release.SHA, release.DIGEST, "actor", release.TOKEN)
            calls.gate.assert_not_called()
            calls.invoke.assert_not_called()
            calls.verify.assert_not_called()

    def test_asset_epoch_cannot_hide_missing_spending_activation_history(self):
        case = self.case()
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            self.epochs(config)
            (config / app.BUDGET_CONTRACT_MARKER).unlink()
            with self.deployment(config, case.legacy.root, previous=release.NEW) as calls:
                with self.assertRaisesRegex(RuntimeError, "activated asset-history contract"):
                    app.deploy(release.SHA, release.DIGEST, "actor", release.TOKEN)
            calls.gate.assert_not_called()
            calls.invoke.assert_not_called()
            self.assertFalse((config / app.BUDGET_CONTRACT_MARKER).exists())

    def test_corrupt_epoch_or_paid_history_is_not_reset_by_same_image_retry(self):
        case = self.case()
        for name in (app.ASSET_HISTORY_MARKER, app.PAID_ACTIVATION_MARKER):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                config = Path(temp)
                self.epochs(config, asset=False)
                (config / name).write_text("2\n")
                before = {p.name: p.read_bytes() for p in config.iterdir()}
                with self.deployment(config, case.legacy.root, previous=release.NEW) as calls:
                    with self.assertRaisesRegex(RuntimeError, "Invalid asset-history|Invalid paid-feature"):
                        app.deploy(release.SHA, release.DIGEST, "actor", release.TOKEN)
                calls.invoke.assert_not_called()
                calls.gate.assert_not_called()
                self.assertEqual({p.name: p.read_bytes() for p in config.iterdir()}, before)

    def test_first_transition_interruptions_preserve_capable_paused_recovery(self):
        for boundary in ("stop", "up", "readiness"):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory() as temp:
                config = Path(temp)
                self.epochs(config, asset=False)
                commands = []

                def compose(override, *args):
                    item = json.loads(override.read_text())["services"]["studio"]
                    if args[0] != "config":
                        saved = json.loads((config / "current.image.json").read_text())["services"]["studio"]
                        self.assertEqual(saved["image"], release.NEW)
                        self.assertEqual({k: saved["environment"][k] for k in app.PAID_OFF}, app.PAID_OFF)
                        self.assertEqual((config / app.PAID_ACTIVATION_MARKER).read_text(), "1\n")
                        commands.append((item["image"], args[0]))
                    if args[0] == "up":
                        self.assertEqual((config / app.ASSET_HISTORY_MARKER).read_text(), "1\n")
                        self.assertEqual({k: item["environment"][k] for k in app.PAID_OFF}, app.PAID_OFF)
                    return "disposable-compose", args[0]

                def invoke(*args, **kwargs):
                    if args[1] == boundary:
                        raise Interrupted()

                with patch.object(app, "CONFIG", config), patch.object(app, "compose", side_effect=compose), \
                        patch.object(app, "invoke", side_effect=invoke), patch.object(app, "assert_gate_mounted"), \
                        patch.object(app, "assert_paid_off"), \
                        patch.object(app, "verify", side_effect=Interrupted if boundary == "readiness" else None):
                    with self.assertRaises(Interrupted):
                        app.switch(release.NEW, release.OLD, release.FLAGS,
                            prior_budget_compatible=True, budget_activated=True,
                            prior_contract_compatible=True, contract_activated=True,
                            prior_asset_compatible=False, asset_activated=False)
                self.assertNotIn((release.OLD, "up"), commands)
                self.assertEqual((config / app.ASSET_HISTORY_MARKER).exists(), boundary != "stop")

    def test_readiness_failure_never_restarts_the_spending_only_predecessor(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            self.epochs(config, asset=False)
            commands = []

            def compose(override, *args):
                if args[0] != "config":
                    commands.append((json.loads(override.read_text())["services"]["studio"]["image"], args[0]))
                return "disposable-compose",

            with patch.object(app, "CONFIG", config), patch.object(app, "compose", side_effect=compose), \
                    patch.object(app, "invoke"), patch.object(app, "assert_gate_mounted"), \
                    patch.object(app, "assert_paid_off"), patch.object(app, "verify", side_effect=RuntimeError("not ready")):
                with self.assertRaisesRegex(RuntimeError, "not ready"):
                    app.switch(release.NEW, release.OLD, release.FLAGS,
                        prior_budget_compatible=True, budget_activated=True,
                        prior_contract_compatible=True, contract_activated=True,
                        prior_asset_compatible=False, asset_activated=False)
            self.assertEqual(commands, [(release.NEW, "stop"), (release.NEW, "up"), (release.NEW, "stop")])
            self.assertEqual((config / app.ASSET_HISTORY_MARKER).read_text(), "1\n")
            saved = json.loads((config / "current.image.json").read_text())["services"]["studio"]
            self.assertEqual(saved["image"], release.NEW)
            self.assertEqual({k: saved["environment"][k] for k in app.PAID_OFF}, app.PAID_OFF)

    def test_activated_epoch_rejects_an_incompatible_fallback_before_any_write(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            self.epochs(config)
            before = {p.name: p.read_bytes() for p in config.iterdir()}
            with patch.object(app, "CONFIG", config), patch.object(app, "invoke") as invoke, \
                    patch.object(app, "write_override") as override:
                with self.assertRaisesRegex(RuntimeError, "protected asset-history epoch"):
                    app.switch(release.NEW, release.OLD, release.FLAGS,
                        prior_budget_compatible=True, budget_activated=True,
                        prior_contract_compatible=True, contract_activated=True,
                        prior_asset_compatible=False, asset_activated=True)
            invoke.assert_not_called()
            override.assert_not_called()
            self.assertEqual({p.name: p.read_bytes() for p in config.iterdir()}, before)

    def test_predecessor_graph_is_not_auto_upgraded_during_first_transition(self):
        case = self.case()
        with case.legacy.tx() as cx:
            cx.execute("DROP TRIGGER " + asset_history.GUARD_NAME)
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            self.epochs(config, asset=False)
            before = case.legacy.db.read_bytes(), {p.name: p.read_bytes() for p in config.iterdir()}
            with self.deployment(config, case.legacy.root, prior_asset="") as calls:
                with self.assertRaisesRegex(RuntimeError, "asset-history contract"):
                    app.deploy(release.SHA, release.DIGEST, "actor", release.TOKEN)
            calls.gate.assert_called_once()
            calls.switch.assert_not_called()
            self.assertEqual((case.legacy.db.read_bytes(), {p.name: p.read_bytes() for p in config.iterdir()}), before)


if __name__ == "__main__":
    unittest.main()
