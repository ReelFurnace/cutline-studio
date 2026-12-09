"""Independent first-epoch fallback invariant; disposable files, no host calls."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_release_deploy as release


class AssetHostBoundaryReview(unittest.TestCase):
    def test_first_epoch_fallback_to_capable_predecessor_retains_paid_hold(self):
        app = release.app
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            for marker in (app.ACCOUNT_BUDGET_MARKER, app.BUDGET_CONTRACT_MARKER):
                (config / marker).write_text("1\n")
            runtime = config / "runtime.json"
            runtime.write_text(json.dumps(release.FLAGS))
            commands = []

            def compose(override, *args):
                item = json.loads(override.read_text())["services"]["studio"]
                if args[0] != "config":
                    commands.append((item["image"], args[0]))
                    self.assertEqual({key: item["environment"][key] for key in app.PAID_OFF}, app.PAID_OFF)
                    self.assertEqual((config / app.PAID_ACTIVATION_MARKER).read_bytes(), b"1\n")
                if args[0] == "up":
                    for marker in (app.ACCOUNT_BUDGET_MARKER, app.BUDGET_CONTRACT_MARKER, app.ASSET_HISTORY_MARKER):
                        self.assertEqual((config / marker).read_bytes(), b"1\n")
                    saved = json.loads((config / "current.image.json").read_text())["services"]["studio"]
                    self.assertEqual(saved["image"], item["image"])
                    self.assertEqual({key: saved["environment"][key] for key in app.PAID_OFF}, app.PAID_OFF)
                return "disposable-compose", args[0]

            with patch.object(app, "CONFIG", config), patch.object(app, "compose", side_effect=compose), \
                    patch.object(app, "invoke"), patch.object(app, "assert_gate_mounted") as mounted, \
                    patch.object(app, "assert_paid_off") as paid_off, \
                    patch.object(app, "verify", side_effect=[RuntimeError("fixture readiness failure"), None]) as verify:
                with self.assertRaisesRegex(RuntimeError, "fixture readiness failure"):
                    app.switch(release.NEW, release.OLD, release.FLAGS,
                        prior_budget_compatible=True, budget_activated=True,
                        prior_contract_compatible=True, contract_activated=True,
                        prior_asset_compatible=True, asset_activated=False)

            self.assertEqual(commands, [(release.OLD, "stop"), (release.NEW, "up"), (release.OLD, "up")])
            self.assertEqual(mounted.call_count, 2)
            self.assertEqual(paid_off.call_count, 2)
            self.assertEqual(verify.call_count, 2)
            for call in verify.call_args_list:
                self.assertEqual(call.args, (dict(release.FLAGS, **app.PAID_OFF),))
            self.assertEqual(json.loads(runtime.read_text()), release.FLAGS)
            saved = json.loads((config / "current.image.json").read_text())["services"]["studio"]
            self.assertEqual(saved["image"], release.OLD)
            self.assertEqual({key: saved["environment"][key] for key in app.PAID_OFF}, app.PAID_OFF)
            self.assertEqual((config / app.PAID_ACTIVATION_MARKER).read_bytes(), b"1\n")
            self.assertEqual((config / app.ASSET_HISTORY_MARKER).read_bytes(), b"1\n")


if __name__ == "__main__":
    unittest.main()
