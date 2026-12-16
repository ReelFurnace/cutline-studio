"""Deny-only #76 service entry: real helper branches, no Docker or listener."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from cutline import server, restore_gate
from cutline.db import Store
from cutline.worker_supervisor import Supervisor
from tools.v3_restore_inventory import (RecoveryError, check_enrollment, create_fixture_controls, inventory,
                                        read_json, restore_exclusion)
from tools.v3_restore_rehearsal import offline_environment, PASSWORD
import test_release_deploy as release
import test_release_asset_epoch as epoch
import test_v3_restore_rehearsal as fixtures

host = release.app


class RestoreEntry(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.network = self.enterContext(offline_environment())
        self.config = self.root / "controls"
        create_fixture_controls(self.config)
        self.data = self.root / "data"
        self.data.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"CUTLINE_REQUIRE_EXISTING_DATA": "1",
                                                 "CUTLINE_ADMISSION_LOCK": str(self.config / "admission.lock")}))
        self.enterContext(patch.object(host, "CONFIG", self.config))
        self.enterContext(patch.object(host, "invoke", side_effect=AssertionError("No host command")))
        self.enterContext(patch.object(host, "probe", side_effect=AssertionError("No HTTP probe")))
        self.enterContext(patch.object(os, "umask"))
        self.assertEqual((host.RESTORE_EPOCH, host.RESTORE_VOLUME), (restore_gate.HOST_EPOCH, restore_gate.VOLUME_MARKER))

    def tearDown(self):
        self.network.assert_not_called()

    def assert_before_store(self, data=None):
        errors = io.StringIO()
        with patch.object(sys, "argv", ["cutline.server", "--data", str(data or self.data)]), \
             patch.object(server, "Store", side_effect=AssertionError("No Store on held data")) as store, \
             patch.object(sqlite3, "connect", side_effect=AssertionError("No database reads")) as connect, \
             patch.object(server, "make_server", side_effect=AssertionError("No listener")) as listener, \
             patch.object(threading.Thread, "start", side_effect=AssertionError("No worker")) as start, \
             redirect_stderr(errors), self.assertRaises(SystemExit) as error:
            server.main()
        self.assertEqual(error.exception.code, 2)
        self.assertIn(restore_gate.HOLD, errors.getvalue())
        for call in (store, connect, listener, start):
            call.assert_not_called()

    def test_both_sides_deny_even_empty_incomplete_directory_or_broken_link(self):
        for path in (self.config / host.RESTORE_EPOCH, self.data / host.RESTORE_VOLUME,
                     self.data / "RESTORE_HOLD.json", self.root / "RESTORE_HOLD.json"):
            for kind in ("empty", "partial", "directory", "broken_symlink"):
                with self.subTest(marker=path, kind=kind):
                    if kind == "directory":
                        path.mkdir()
                    elif kind == "broken_symlink":
                        path.symlink_to(self.root / "absent")
                    else:
                        path.write_bytes(b"" if kind == "empty" else b'{"dispatch_held":')
                    self.assert_before_store()
                    with patch.object(sqlite3, "connect", side_effect=AssertionError("No SQLite")), \
                         self.assertRaisesRegex(host.RestoreHeld, "forward repair"):
                        host.assert_idle(self.data)
                    if kind == "directory":
                        path.rmdir()
                    else:
                        path.unlink()

    def test_external_epoch_refuses_before_any_host_or_registry_access(self):
        (self.config / host.RESTORE_EPOCH).touch(mode=0o600)
        with patch.object(host.os, "geteuid", return_value=0), patch.object(host, "protected", side_effect=lambda p: p), \
             patch.object(host, "output", side_effect=AssertionError("No container inspection")), \
             patch.object(host, "runtime_config", side_effect=AssertionError("No launch configuration")), \
             patch.object(host, "write_production_file", side_effect=AssertionError("No override")), \
             self.assertRaisesRegex(host.RestoreHeld, "forward repair"):
            host.deploy(release.SHA, release.DIGEST, "actor", release.TOKEN)

    def test_volume_alone_refuses_real_incoming_and_same_image_before_activation(self):
        marker = self.data / host.RESTORE_VOLUME
        marker.write_bytes(b"unreadable")
        for image in (release.OLD, release.NEW):
            with self.subTest(previous=image), epoch.AssetEpochReleaseTests().deployment(
                    self.config, self.data, previous=image) as calls, \
                 patch.object(host, "write_production_file", side_effect=AssertionError("No override")), \
                 patch.object(sqlite3, "connect", side_effect=AssertionError("No SQLite")):
                with self.assertRaisesRegex(host.RestoreHeld, "forward repair"):
                    host.deploy(release.SHA, release.DIGEST, "actor", release.TOKEN)
                calls.invoke.assert_not_called()
                calls.switch.assert_not_called()
                calls.verify.assert_not_called()
                self.assertFalse((self.config / "current.image.json").exists())
        # Simulate a second managed release attempting to roll back.
        with patch.object(host, "compose", side_effect=AssertionError("No Compose")), \
             self.assertRaisesRegex(host.RestoreHeld, "forward repair"):
            host.switch(release.NEW, release.OLD, release.FLAGS, prior_budget_compatible=True, budget_activated=True,
                        prior_contract_compatible=True, contract_activated=True, prior_asset_compatible=True,
                        asset_activated=True, mount=self.data)

    def test_new_epoch_during_readiness_never_starts_an_older_fallback(self):
        # Simulated administrative interference, not cleanup qualification.
        actions = []
        def verify(runtime):
            (self.config / host.RESTORE_EPOCH).touch(mode=0o600)
            raise RuntimeError("Readiness failed")
        def compose(path, action, *args):
            actions.append((path.name, action))
            return ("inert",)
        with patch.multiple(host, compose=compose, verify=verify, assert_gate_mounted=lambda: None,
                            assert_paid_off=lambda: None, paid_activation_required=lambda: True,
                            invoke=lambda cmd: self.assertEqual(cmd, "inert")), \
             self.assertRaisesRegex(host.RestoreHeld, "forward repair"):
            host.switch(release.NEW, release.OLD, release.FLAGS, prior_budget_compatible=True, budget_activated=True,
                        prior_contract_compatible=True, contract_activated=True, prior_asset_compatible=True,
                        asset_activated=True, mount=self.data)
        self.assertEqual(actions, [("incoming.json", "config"), ("rollback.json", "config"), ("incoming.json", "up")])
        self.assertFalse((self.config / "current.image.json").exists())

    def test_unmarked_native_main_reaches_real_healthy_worker_cycle_with_in_process_wsgi(self):
        store = Store(self.data, allow_legacy_key=False)
        studio = server.Studio(store, PASSWORD)
        Supervisor(studio)
        studio.tenants.admission.bootstrap()
        with store.tx() as cx:
            cx.execute("INSERT INTO worker_workspace_health(account,workspace,failures,retry_epoch,code) "
                       "VALUES('owner','default',1,0,'DATABASE_UNAVAILABLE')")
        host.assert_idle(self.data, require_contract=True)
        owner = self
        class Listener:
            def __init__(self, host_name, port, app, **kwargs):
                self.app = app
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def serve_forever(self):
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    status = []
                    body = b"".join(self.app({"PATH_INFO": "/healthz", "REQUEST_METHOD": "GET"},
                                             lambda code, headers: status.append(code)))
                    with store.tx(False) as cx:
                        recovered = cx.execute("SELECT count(*) FROM worker_health_events WHERE account='owner' "
                                               "AND workspace='default' AND event='recovered' AND code='HEALTHY'").fetchone()[0]
                    if recovered == 1 and json.loads(body) == {"status": "ok", "worker": "ready", "deferred_workspaces": 0}:
                        owner.assertEqual(status, ["200 OK"])
                        owner.assertTrue(self.app.worker.is_alive())
                        owner.assertIn((None, "default"), self.app.supervisor.workers)
                        owner.assertIsNone(self.app.supervisor.fatal_reason)
                        owner.healthy = True
                        break
                    time.sleep(0.025)
                raise KeyboardInterrupt
        self.healthy = False
        started = set(threading.enumerate())
        with patch.object(sys, "argv", ["cutline.server", "--data", str(self.data)]), \
             patch.object(server, "make_server", Listener), redirect_stdout(io.StringIO()):
            server.main()
        for thread in set(threading.enumerate()) - started:
            thread.join(4)
            self.assertFalse(thread.is_alive())
        self.assertTrue(self.healthy)
        with store.tx(False) as cx:
            self.assertEqual([tuple(r) for r in cx.execute("SELECT event,code FROM worker_health_events")],
                             [("recovered", "HEALTHY")])
            self.assertEqual([tuple(r) for r in cx.execute("SELECT failures,retry_epoch,code FROM worker_workspace_health")],
                             [(0, 0, "HEALTHY")])

    def owned(self):
        case = fixtures.RestoreFixtures()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def test_real_fixture_stays_held_before_during_and_after_receipt_replay(self):
        case = self.owned()
        data = case.destination / "data"
        with patch.object(host, "CONFIG", case.controls):
            for name in ("release.lock", "admission.lock"):
                with self.subTest(name=name), host.exclusive_admission(case.controls / name):
                    with self.assertRaisesRegex(RecoveryError, "RESTORE_BUSY"):
                        case.restore()
                    self.assertFalse(case.destination.exists())
            def interrupted(point):
                if point in ("external_epoch", "volume_hold"):
                    with self.assertRaisesRegex(host.RestoreHeld, "forward repair"):
                        host.refuse_restored()
                    for name in ("release.lock", "admission.lock"):
                        with self.assertRaisesRegex(RuntimeError, "active"):
                            with host.exclusive_admission(case.controls / name):
                                self.fail("restore did not own the lease")
                    if point == "volume_hold":
                        self.assertFalse((data / "studio.sqlite3").exists())
                        self.assert_before_store(data)
            case.restore(checkpoint=interrupted)
            before = inventory(data, case.fixture.contract)
            with host.exclusive_admission(case.controls / "admission.lock"), self.assertRaisesRegex(RecoveryError, "RESTORE_BUSY"):
                case.reconcile()
            self.assertEqual(inventory(data, case.fixture.contract), before)
            self.assert_before_store(data)
            case.reconcile()
            for path in (data, data / "members" / case.fixture.member_id, case.destination):
                self.assert_before_store(path)
            with self.assertRaisesRegex(host.RestoreHeld, "forward repair"):
                host.assert_idle(data)
            self.assertTrue(read_json(case.destination / "reconciled.json")["dispatch_held"])
            raw = self.root / "detached"
            shutil.copytree(data, raw)
            self.assert_before_store(raw)
            with restore_exclusion(case.controls) as lease, self.assertRaisesRegex(RecoveryError, "RESTORE_ENROLLMENT_MISMATCH"):
                check_enrollment(case.controls, raw, case.backup["manifest_sha256"], lease)

    def test_replaced_lock_or_copied_authority_never_reopens_receipt_replay(self):
        case = self.owned()
        case.restore()
        copy = self.root / "copied-controls"
        shutil.copytree(case.controls, copy)
        data = case.destination / "data"
        with restore_exclusion(case.controls) as lease:
            with self.assertRaisesRegex(RecoveryError, "RESTORE_RESOURCE_CHANGED"):
                check_enrollment(copy, data, case.backup["manifest_sha256"], lease)
        with self.assertRaisesRegex(RecoveryError, "RESTORE_LEASE_ENDED"):
            check_enrollment(case.controls, data, case.backup["manifest_sha256"], lease)

        def substitute(point):
            if point == "legacy_receipt":
                lock = case.controls / "admission.lock"
                lock.rename(case.controls / "retained.lock")
                lock.touch(mode=0o600)
        with self.assertRaisesRegex(RecoveryError, "RESTORE_RESOURCE_CHANGED"):
            case.reconcile(checkpoint=substitute)
        self.assert_before_store(data)
        with patch("tools.v3_restore_rehearsal.open_restored") as opened:
            with self.assertRaisesRegex(RecoveryError, "RESTORE_ENROLLMENT_MISMATCH"):
                case.reconcile()
            opened.assert_not_called()
        self.assertFalse((case.destination / "reconciled.json").exists())

    def test_interrupted_enrollment_no_partial_copy_is_launchable_or_reconcilable(self):
        case = self.owned()
        for point in ("external_epoch", "volume_hold"):
            def stop(current):
                if current == point:
                    raise OSError("Synthetic interruption")
            with self.subTest(point=point), self.assertRaisesRegex(OSError, "Synthetic interruption"):
                case.restore(checkpoint=stop)
            self.assertTrue((case.controls / host.RESTORE_EPOCH).is_file())
            if point == "external_epoch":
                self.assertFalse(case.destination.exists())
            else:
                self.assert_before_store(case.destination / "data")
            with self.assertRaisesRegex(RecoveryError, "RESTORE_NOT_VERIFIED"):
                case.reconcile()
        case.destination = case.directory / "fresh"
        case.restore()
        for path in (case.controls / host.RESTORE_EPOCH, case.destination / "data" / host.RESTORE_VOLUME):
            raw = path.read_bytes()
            with self.subTest(path=path), patch("tools.v3_restore_rehearsal.open_restored") as opened:
                path.write_bytes(b"{")
                with self.assertRaises(RecoveryError):
                    case.reconcile()
                path.unlink()
                with self.assertRaises(OSError):
                    case.reconcile()
                opened.assert_not_called()
                self.assertFalse((case.destination / "reconciled.json").exists())
                path.write_bytes(raw)
        case.reconcile()
