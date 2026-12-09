"""Deterministic synthetic lifecycle protocol tests; no managed activation."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import socket
import select
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.reader_authority import ReaderAuthorityUnavailable
from cutline.v3.execution import TrustedScope, compile_execution
from cutline.v3.registry import offline_profiles
from cutline.v3.store import V3Store
from tools.v3_lifecycle_handshake_fixture import (
    FixtureLifecycle, FixtureProtocolError, GateBusy, OwnerBusy, MARKER, host_exclusion)

BASE = Path(__file__).resolve().parents[1]


class LifecycleHandshakeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="lifecycle-handshake-fixture-", dir=BASE)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "FIXTURE_ONLY").write_bytes(MARKER)
        for name in ("owner.lock", "release.lock"):
            (self.root / name).write_bytes(b"")
            (self.root / name).chmod(0o600)
        (self.root / "authority").mkdir(mode=0o700)
        self.document = {"schema_version": "cutline.reader-authority.v1",
                         "authority_id": "a" * 32, "generation": 3,
                         "required_contracts": ["cutline.execution.v1", "cutline.director-execution.v1"]}
        self.policy = {"expected_identity": "a" * 32, "minimum_generation": 3,
                       "minimum_contracts": frozenset(self.document["required_contracts"]),
                       "supported_contracts": frozenset(self.document["required_contracts"]),
                       "expected_owner": os.getuid()}
        self.write_authority()
        self.legacy = Store(self.root / "data")
        self.enterContext(patch.dict(os.environ, {"PATH": os.defpath, "CUTLINE_ENABLE_LIVE": "0",
            "CUTLINE_PUBLIC_LIVE": "0", "CUTLINE_ENABLE_TOPIC_SUGGESTIONS": "0",
            "PYTHONDONTWRITEBYTECODE": "1"}, clear=True))
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("No network")))

    def write_authority(self):
        path = self.root / "authority/reader-floor.json"
        path.write_text(json.dumps(self.document))
        path.chmod(0o600)

    def owner(self):
        owner = FixtureLifecycle(self.root, self.policy)
        self.addCleanup(owner.quiesce)
        owner.begin()
        return owner

    def ready(self):
        owner = self.owner()
        self.assertTrue(owner.poll_startup(lambda: Store(self.legacy.root, require_existing=True)))
        return owner

    def reject_before_store(self, expected):
        owner = self.owner()
        before = self.legacy.db.read_bytes()
        with patch("sqlite3.connect", side_effect=AssertionError("SQLite opened")) as sql, \
             patch.object(V3Store, "recover_interrupted", side_effect=AssertionError("Recovery ran")) as recovery, \
             patch("cutline.db.Store.__init__", side_effect=AssertionError("Store constructed")) as store:
            with self.assertRaises(ReaderAuthorityUnavailable) as error:
                owner.poll_startup(lambda: Store(self.legacy.root, require_existing=True))
            self.assertEqual(error.exception.code, expected)
            sql.assert_not_called(); recovery.assert_not_called(); store.assert_not_called()
        self.assertEqual(owner.state, "failed")
        self.assertEqual(before, self.legacy.db.read_bytes())

    def test_host_exclusive_boot_has_control_ack_without_store_or_deadlock(self):
        calls = []
        with host_exclusion(self.root):
            owner = self.owner()
            self.assertTrue(owner.status()["control_ready"])
            self.assertFalse(owner.status()["mutation_ready"])
            for _ in range(3):
                self.assertFalse(owner.poll_startup(lambda: calls.append("Store")))
            self.assertEqual(calls, [])
        self.assertTrue(owner.poll_startup(lambda: calls.append("Store")))
        self.assertEqual(calls, ["Store"])
        self.assertTrue(owner.status()["mutation_ready"])

    def test_unsupported_and_missing_authority_refuse_before_mutation(self):
        self.document["required_contracts"] = ["cutline.execution.v2"]
        self.write_authority()
        self.reject_before_store("CONTRACT_UNSUPPORTED")

    def test_missing_authority_is_never_created(self):
        (self.root / "authority/reader-floor.json").unlink()
        self.reject_before_store("AUTHORITY_UNAVAILABLE")
        self.assertFalse((self.root / "authority/reader-floor.json").exists())

    def test_initial_weakened_floor_refuses(self):
        self.document["generation"] = 2
        self.write_authority()
        self.reject_before_store("AUTHORITY_WEAKENED")

    def test_stale_owner_refuses_worker_after_host_changes_floor(self):
        owner = self.ready()
        with host_exclusion(self.root):
            self.document["generation"] += 1
            self.write_authority()
        before = self.legacy.db.read_bytes()
        with patch.object(V3Store, "recover_interrupted") as recovery, \
             patch("sqlite3.connect") as sql:
            with self.assertRaises(ReaderAuthorityUnavailable):
                owner.mutate(lambda: recovery())
            recovery.assert_not_called(); sql.assert_not_called()
        self.assertEqual(owner.state, "failed")
        self.assertEqual(before, self.legacy.db.read_bytes())

    def test_second_owner_cannot_start_or_mutate(self):
        first = self.ready()
        second = FixtureLifecycle(self.root, self.policy)
        with self.assertRaises(OwnerBusy):
            second.begin()
        with self.assertRaises(FixtureProtocolError):
            second.poll_startup(lambda: self.fail("duplicate Store"))
        self.assertTrue(first.quiesce())
        replacement = self.ready()
        self.assertTrue(replacement.status()["mutation_ready"])

    def test_external_process_sees_owner_exclusion(self):
        owner = self.ready()
        script = "import fcntl,os,sys; f=os.open(sys.argv[1],os.O_RDONLY);\ntry:\n fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)\nexcept BlockingIOError:\n print('blocked')\nelse:\n print('acquired')\n"
        result = subprocess.run([sys.executable, "-c", script, str(self.root / "owner.lock")],
                                capture_output=True, text=True, timeout=5, check=True)
        self.assertEqual(result.stdout.strip(), "blocked")
        owner.quiesce()
        result = subprocess.run([sys.executable, "-c", script, str(self.root / "owner.lock")],
                                capture_output=True, text=True, timeout=5, check=True)
        self.assertEqual(result.stdout.strip(), "acquired")

    def test_cancel_while_waiting_never_opens_store(self):
        with host_exclusion(self.root):
            owner = self.owner()
            self.assertFalse(owner.poll_startup(lambda: self.fail("Store while host excluded")))
            self.assertTrue(owner.quiesce())
        with self.assertRaises(FixtureProtocolError):
            owner.poll_startup(lambda: self.fail("Store after cancellation"))
        self.assertEqual(owner.state, "stopped")

    def test_active_mutation_blocks_host_and_drain_preserves_owner_until_complete(self):
        owner = self.ready()
        entered, finish = threading.Event(), threading.Event()
        errors = []
        def work():
            try:
                owner.mutate(lambda: (entered.set(), finish.wait(5)))
            except BaseException as error:
                errors.append(error)
        thread = threading.Thread(target=work)
        thread.start()
        try:
            self.assertTrue(entered.wait(2))
            with self.assertRaises(GateBusy):
                with host_exclusion(self.root):
                    self.fail("Host changed authority during mutation")
            self.assertFalse(owner.quiesce(timeout=0))
            with self.assertRaises(FixtureProtocolError):
                owner.mutate(lambda: self.fail("new work after drain"))
            other = FixtureLifecycle(self.root, self.policy)
            with self.assertRaises(OwnerBusy):
                other.begin()
        finally:
            finish.set(); thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(owner.quiesce(timeout=1))
        self.assertEqual(owner.status()["active_leases"], 0)
        with host_exclusion(self.root):
            pass

    def test_startup_store_callback_is_also_excluded_from_host_changes(self):
        owner = self.owner()
        def open_store():
            with self.assertRaises(GateBusy):
                with host_exclusion(self.root):
                    self.fail("Store bootstrap is unprotected")
            Store(self.legacy.root, require_existing=True)
        self.assertTrue(owner.poll_startup(open_store))

    def test_actual_v1_recovery_runs_only_under_lease_and_keeps_original_receipt(self):
        scope = TrustedScope("owner", "default")
        graph = V3Store(self.legacy, scope)
        draft = (BASE / "tests/fixtures/v3_manifest/2_shots.json").read_text()
        revision = compile_execution(draft, capabilities=offline_profiles(), scope=scope).revision
        rid = graph.create(revision, request_id="lease-fixture")
        claim = graph.claim_next(rid)
        graph.record_fixture_dispatch(claim)
        graph.accept_fixture(claim, "original-offline-receipt")
        interrupted_run = graph.create(revision, request_id="interrupted-local-fixture")
        interrupted = graph.claim_next(interrupted_run)
        owner = self.ready()
        with host_exclusion(self.root):
            with self.assertRaises(GateBusy):
                owner.mutate(graph.recover_interrupted)
        with graph.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT state FROM v3_attempts WHERE id=?", (interrupted.attempt_id,)).fetchone()[0], "running")
        owner.mutate(graph.recover_interrupted)
        with graph.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT receipt,state FROM v3_attempts WHERE id=?", (claim.attempt_id,)).fetchone()[:],
                             ("original-offline-receipt", "accepted"))
            self.assertEqual(cx.execute("SELECT state FROM v3_attempts WHERE id=?", (interrupted.attempt_id,)).fetchone()[0], "interrupted")
            self.assertEqual(cx.execute("SELECT state FROM v3_nodes WHERE run_id=? AND node_id=?", (interrupted_run, interrupted.node_id)).fetchone()[0], "pending")
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

    def test_lock_replacement_before_callback_refuses(self):
        owner = self.ready()
        replacement = self.root / "replacement"
        replacement.write_bytes(b""); replacement.chmod(0o600)
        os.replace(replacement, self.root / "release.lock")
        with self.assertRaises(FixtureProtocolError):
            owner.mutate(lambda: self.fail("replaced lock accepted"))
        self.assertEqual(owner.state, "failed")

    def test_failed_callback_requires_quiesce_and_cannot_retry_automatically(self):
        owner = self.ready()
        with self.assertRaisesRegex(RuntimeError, "fixture failure"):
            owner.mutate(lambda: (_ for _ in ()).throw(RuntimeError("fixture failure")))
        self.assertEqual(owner.state, "failed")
        with self.assertRaises(FixtureProtocolError):
            owner.mutate(lambda: self.fail("automatic retry"))
        self.assertTrue(owner.quiesce())
        self.assertTrue(self.ready().status()["mutation_ready"])

    def test_killed_control_owner_releases_kernel_lock_without_touching_data(self):
        before = self.legacy.db.read_bytes()
        script = """import json,sys,os
from tools.v3_lifecycle_handshake_fixture import FixtureLifecycle
p=json.loads(sys.argv[2])
p['minimum_contracts']=frozenset(p['minimum_contracts'])
p['supported_contracts']=frozenset(p['supported_contracts'])
o=FixtureLifecycle(sys.argv[1],p);o.begin()
print('control-ready',flush=True)
sys.stdin.readline()
"""
        policy = {k: sorted(v) if isinstance(v, frozenset) else v for k,v in self.policy.items()}
        child = subprocess.Popen([sys.executable, "-u", "-c", script, str(self.root), json.dumps(policy)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, cwd=BASE, close_fds=True)
        try:
            self.assertTrue(select.select([child.stdout], [], [], 3)[0], "Child control acknowledgement timed out")
            self.assertEqual(child.stdout.readline().strip(), "control-ready")
            blocked = FixtureLifecycle(self.root, self.policy)
            with self.assertRaises(OwnerBusy):
                blocked.begin()
            child.kill()
            child.communicate(timeout=5)
            replacement = self.ready()
            self.assertTrue(replacement.status()["mutation_ready"])
        finally:
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=5)
        self.assertEqual(before, self.legacy.db.read_bytes())

    def test_unmarked_root_or_missing_lock_never_bootstraps_itself(self):
        (self.root / "FIXTURE_ONLY").unlink()
        with self.assertRaises((FixtureProtocolError, OSError)):
            FixtureLifecycle(self.root, self.policy)
        self.assertFalse((self.root / "FIXTURE_ONLY").exists())
        (self.root / "FIXTURE_ONLY").write_bytes(MARKER)
        (self.root / "owner.lock").unlink()
        with self.assertRaises(OSError):
            FixtureLifecycle(self.root, self.policy)
        self.assertFalse((self.root / "owner.lock").exists())


if __name__ == "__main__":
    unittest.main()
