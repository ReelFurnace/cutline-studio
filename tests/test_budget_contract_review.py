"""Independent process-death and writer-fence regressions; disposable data only."""
import json
import os
from pathlib import Path
import select
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline import budget_contract
from cutline.db import Conflict, ROOT, Store
import test_budget_contract as fixtures
import test_release_deploy as release


class BudgetContractBoundaryReview(unittest.TestCase):
    def kill_at_checkpoint(self, script, path):
        read_fd, write_fd = os.pipe()
        child = None
        checkout = Path(__file__).resolve().parents[1]
        child_environment = dict(os.environ)
        child_environment["PYTHONPATH"] = os.pathsep.join(
            [str(checkout), str(checkout / "tests"), child_environment.get("PYTHONPATH", "")])
        try:
            child = subprocess.Popen(
                [sys.executable, "-c", script, str(path), str(write_fd)],
                cwd=checkout, env=child_environment,
                pass_fds=(write_fd,), stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            os.close(write_fd)
            write_fd = None
            readable, _, _ = select.select([read_fd], [], [], 8)
            self.assertTrue(readable, "Disposable child did not reach its checkpoint")
            self.assertEqual(os.read(read_fd, 16), b"ready")
            child.kill()
            stdout, stderr = child.communicate(timeout=8)
            self.assertEqual(child.returncode, -signal.SIGKILL, stderr.decode(errors="replace"))
            self.assertEqual(stdout, b"")
            self.assertEqual(stderr, b"")
        finally:
            os.close(read_fd)
            if write_fd is not None:
                os.close(write_fd)
            if child is not None and child.poll() is None:
                child.kill()
                child.communicate(timeout=8)

    def test_sigkill_before_contract_commit_preserves_history_and_holds_reopen(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            old = fixtures.legacy_db.Store(path)
            rid = fixtures.ready(old)
            old.dispatch(rid, "fixture")
            old.transition(rid, "fixture", "accepted", receipt="existing-operation")
            with fixtures.raw(old.db) as cx:
                before = {name: list(cx.execute("SELECT * FROM " + name))
                          for name in ("runs", "steps", "budget_records")}
            script = """
import os, signal, sys
from cutline import budget_contract
from cutline.db import Store
def before_commit(cx, root):
    os.write(int(sys.argv[2]), b'ready')
    signal.pause()
budget_contract.finish_install = before_commit
Store(sys.argv[1], require_existing=True)
"""
            self.kill_at_checkpoint(script, path)
            self.assertEqual((path / budget_contract.MARKER).read_bytes(), b"1\n")
            with fixtures.raw(old.db) as cx:
                self.assertEqual(before, {name: list(cx.execute("SELECT * FROM " + name)) for name in before})
                self.assertIsNone(cx.execute("SELECT 1 FROM sqlite_master WHERE name=?",
                                             (budget_contract.TABLE,)).fetchone())
            with self.assertRaisesRegex(Conflict, "spending writer contract"):
                Store(path, require_existing=True)
            with fixtures.raw(old.db) as cx:
                self.assertEqual(cx.execute("SELECT state,request_id FROM steps WHERE run_id=?", (rid,)).fetchone(),
                                 ("accepted", "existing-operation"))
                self.assertEqual(cx.execute("SELECT sum(ceiling) FROM budget_records").fetchone()[0], 20)

    def test_current_write_snapshot_excludes_historical_view_replacement(self):
        with TemporaryDirectory() as temp:
            current = Store(temp)
            original_connect = sqlite3.connect

            def bounded_connect(*args, **kwargs):
                kwargs["timeout"] = 0.02
                return original_connect(*args, **kwargs)

            with current.tx() as cx:
                original_view = cx.execute("SELECT sql FROM sqlite_master WHERE name='all_exposure'").fetchone()[0]
                with patch.object(fixtures.legacy_db.sqlite3, "connect", side_effect=bounded_connect):
                    with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                        fixtures.legacy_db.Store(temp, require_existing=True)
                self.assertEqual(cx.execute("SELECT sql FROM sqlite_master WHERE name='all_exposure'").fetchone()[0],
                                 original_view)
            with current.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT sql FROM sqlite_master WHERE name='all_exposure'").fetchone()[0],
                                 original_view)

    def test_changed_trigger_sql_is_held_without_repairing_the_authority(self):
        with TemporaryDirectory() as temp:
            store = Store(temp)
            with fixtures.raw(store.db) as cx:
                cx.execute("DROP TRIGGER cutline_budget_v3_dispatch")
                cx.execute("CREATE TRIGGER cutline_budget_v3_dispatch BEFORE UPDATE OF state "
                           "ON v3_spend_reservations BEGIN SELECT 1; END")
                before = list(cx.execute("SELECT name,sql FROM sqlite_master ORDER BY name"))
            for action in (lambda: store.workspace(), lambda: Store(temp, require_existing=True)):
                with self.assertRaisesRegex(Conflict, "spending writer contract"):
                    action()
            with fixtures.raw(store.db) as cx:
                self.assertEqual(list(cx.execute("SELECT name,sql FROM sqlite_master ORDER BY name")), before)

    def test_precontract_v3_schema_with_hidden_exposure_cannot_install_an_epoch(self):
        with TemporaryDirectory() as temp:
            old = fixtures.legacy_db.Store(temp)
            with fixtures.raw(old.db) as cx:
                # Build the recognized pre-contract V3 schema, then reproduce
                # the old constructor's thin view before contract activation.
                cx.executescript((ROOT / "schema.sql").read_text())
                cx.execute("DROP VIEW all_exposure")
                cx.execute(budget_contract.LEGACY_EXPOSURE_SQL)
                before = list(cx.execute("SELECT name,sql FROM sqlite_master ORDER BY name"))
            with self.assertRaisesRegex(Conflict, "spending writer contract"):
                Store(temp, require_existing=True)
            self.assertFalse((Path(temp) / budget_contract.MARKER).exists())
            with fixtures.raw(old.db) as cx:
                self.assertEqual(list(cx.execute("SELECT name,sql FROM sqlite_master ORDER BY name")), before)

    def test_sigkill_before_incoming_start_keeps_only_capable_paused_override(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            script = """
import os, signal, sys
from pathlib import Path
from unittest.mock import patch
import test_release_deploy as release
app = release.app
def command(override, *args):
    if args[0] == 'up':
        os.write(int(sys.argv[2]), b'ready')
        signal.pause()
    return ('disposable-compose',)
with patch.object(app, 'CONFIG', Path(sys.argv[1])), patch.object(app, 'compose', side_effect=command), patch.object(app, 'invoke'):
    app.switch(release.NEW, release.OLD, release.FLAGS,
        prior_budget_compatible=False, budget_activated=False,
        prior_contract_compatible=False, contract_activated=False,
        prior_asset_compatible=False, asset_activated=False)
"""
            self.kill_at_checkpoint(script, path)
            saved = json.loads((path / "current.image.json").read_text())["services"]["studio"]
            self.assertEqual(saved["image"], release.NEW)
            self.assertEqual({key: saved["environment"][key] for key in release.app.PAID_OFF}, release.app.PAID_OFF)
            for marker in (release.app.ACCOUNT_BUDGET_MARKER, release.app.BUDGET_CONTRACT_MARKER,
                           release.app.ASSET_HISTORY_MARKER, release.app.PAID_ACTIVATION_MARKER):
                self.assertEqual((path / marker).read_bytes(), b"1\n")

    def test_sigkill_after_first_launch_cannot_leave_paid_incoming_configuration(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            script = """
import os, signal, sys
from pathlib import Path
from unittest.mock import patch
import test_release_deploy as release
app = release.app
root = Path(sys.argv[1])
def command(override, *args):
    if args[0] == 'up':
        app.write_production_file(root / 'launched.json', override.read_text())
    return ('disposable-compose',)
def before_readiness_finishes(runtime):
    os.write(int(sys.argv[2]), b'ready')
    signal.pause()
with patch.object(app, 'CONFIG', root), patch.object(app, 'compose', side_effect=command), patch.object(app, 'invoke'), patch.object(app, 'assert_gate_mounted'), patch.object(app, 'assert_paid_off'), patch.object(app, 'verify', side_effect=before_readiness_finishes):
    app.switch(release.NEW, release.OLD, release.FLAGS,
        prior_budget_compatible=False, budget_activated=False,
        prior_contract_compatible=False, contract_activated=False,
        prior_asset_compatible=False, asset_activated=False)
"""
            self.kill_at_checkpoint(script, path)
            launched = json.loads((path / "launched.json").read_text())["services"]["studio"]
            self.assertEqual(launched["image"], release.NEW)
            self.assertEqual({key: launched["environment"].get(key) for key in release.app.PAID_OFF},
                             release.app.PAID_OFF)
            saved = json.loads((path / "current.image.json").read_text())["services"]["studio"]
            self.assertEqual({key: saved["environment"].get(key) for key in release.app.PAID_OFF},
                             release.app.PAID_OFF)
            self.assertEqual((path / release.app.PAID_ACTIVATION_MARKER).read_bytes(), b"1\n")

    def test_unknown_activation_hold_cannot_be_reset_by_first_transition(self):
        app = release.app
        with TemporaryDirectory() as temp:
            path = Path(temp)
            marker = path / app.PAID_ACTIVATION_MARKER
            marker.write_text("2\n")
            with patch.object(app, "CONFIG", path), patch.object(app, "protected", side_effect=lambda p: p), \
                    patch.object(app, "compose", return_value=("disposable-compose",)) as compose, \
                    patch.object(app, "invoke") as invoke, patch.object(app, "assert_gate_mounted"), \
                    patch.object(app, "assert_paid_off"), patch.object(app, "verify"):
                with self.assertRaisesRegex(RuntimeError, "activation hold"):
                    app.switch(release.NEW, release.OLD, release.FLAGS,
                        prior_budget_compatible=False, budget_activated=False,
                        prior_contract_compatible=False, contract_activated=False,
                        prior_asset_compatible=False, asset_activated=False)
            self.assertEqual(marker.read_text(), "2\n")
            self.assertFalse((path / "current.image.json").exists())
            compose.assert_not_called()
            invoke.assert_not_called()
