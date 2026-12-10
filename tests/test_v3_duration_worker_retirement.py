"""Linux offline process/lock interleavings with a hash-pinned historical V3 worker."""
from contextlib import contextmanager
import fcntl
import multiprocessing
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest

from cutline.db import Conflict, Store
from cutline.server import admission_lock
from cutline.public_accounts import Tenants
from cutline.workspaces import Workspaces
from cutline.worker_supervisor import Supervisor
from historical_v3_reader import predecessor_modules
import test_v3_duration_intent_integration as fixture


@contextmanager
def exclusive(path):
    with path.open("a+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def old_process(conn, root, gate):
    # Keep the same reader alive between the capacity check and the tick.
    try:
        legacy = Store(Path(root))
        with predecessor_modules(unittest.TestCase()) as (api, integration):
            try:
                graph = api.V3Store(legacy, integration.TrustedScope("owner", "default"))
            except Conflict:
                conn.send("reader_refused")
                return
            worker = sys.modules["cutline.v3.worker"].Worker(graph, handlers={})
            # Real global admission authority stays healthy while an individual
            # disposable workspace is replaced. This is independent of its marker.
            manager = Store(legacy.root.parent/"supervisor")
            tenants = Tenants(manager, Workspaces(manager))
            tenants.admission.bootstrap()
            supervisor = Supervisor(SimpleNamespace(store=manager, tenants=tenants))
            with supervisor.fence(), admission_lock(gate) as admitted:
                if not admitted:
                    raise RuntimeError("fixture failed to enter a legacy cycle")
                integration.capacity_snapshot(legacy)
                conn.send("between_check_and_tick")
                command = conn.recv()
                if command == "tick":
                    supervisor.check_fence()
                    conn.send(("tick", worker.tick()))
                elif command != "retire":
                    raise ValueError("unexpected fixture command")
    finally:
        conn.close()


class RetirementTests(unittest.TestCase):
    def setUp(self):
        fixture.IntentBoundary.setUp(self)
        self.candidate = fixture.IntentBoundary.sealed_workspace(self, 2)
        self.gate = self.root/"host-admission.lock"
        self.gate.touch()

    def launch(self, gate=None):
        ctx = multiprocessing.get_context("spawn")
        parent, child = ctx.Pipe()
        p = ctx.Process(target=old_process, args=(child, self.store.root, gate))
        p.start()
        child.close()

        def clean():
            parent.close()
            if p.is_alive():
                p.terminate()
            p.join(10)
            if p.is_alive():
                p.kill()
                p.join(5)
            p.close()
        self.addCleanup(clean)
        return p, parent

    def receive(self, conn):
        self.assertTrue(conn.poll(20), "timed out waiting for the isolated process")
        return conn.recv()

    def wait_exit(self, child):
        child.join(20)
        self.assertFalse(child.is_alive(), "old worker has not retired")
        self.assertEqual(child.exitcode, 0)

    def replace_test_authority(self):
        # Disposable SQLite backup between two scratch fixture DBs: not a live
        # migration and not a rename of the worker lock inode or database path.
        src = sqlite3.connect(self.candidate.db.as_uri()+"?mode=ro", uri=True)
        dst = sqlite3.connect(self.store.db.as_uri()+"?mode=rw", uri=True)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

    def test_schema_alone_does_not_stop_cached_worker_after_last_capacity_check(self):
        child, conn = self.launch()  # actual unpaired admission_lock(None)
        self.assertEqual(self.receive(conn), "between_check_and_tick")
        self.replace_test_authority()
        before = fixture.snapshot(self.store)
        conn.send("tick")
        self.assertEqual(self.receive(conn), ("tick", False))
        self.wait_exit(child)
        self.assertNotEqual(fixture.snapshot(self.store), before)
        with self.store.tx(False) as cx:
            state, error = cx.execute("SELECT state,public_error FROM v3_runs").fetchone()
            self.assertEqual(state, "hold")
            self.assertIn("EXECUTION_RECORD_INVALID", error)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_attempts").fetchone()[0], 0)

    def test_tick_lease_blocks_cached_worker_before_recovery_or_hold(self):
        child, conn = self.launch()
        self.assertEqual(self.receive(conn), "between_check_and_tick")
        with exclusive(self.store.root/"v3-worker.lock"):
            self.replace_test_authority()
            before = fixture.snapshot(self.store)
            conn.send("tick")
            self.assertEqual(self.receive(conn), ("tick", False))
            self.wait_exit(child)
            self.assertEqual(fixture.snapshot(self.store), before)

    def test_paired_admission_excludes_cutover_then_retired_reader_cannot_return(self):
        child, conn = self.launch(self.gate)
        self.assertEqual(self.receive(conn), "between_check_and_tick")
        before = fixture.snapshot(self.store)
        for held in (self.gate, self.root/"supervisor"/"worker.lock"):
            with self.assertRaises(BlockingIOError), exclusive(held):
                self.fail("old cycle is still live")
        self.assertEqual(fixture.snapshot(self.store), before)
        conn.send("retire")
        self.wait_exit(child)
        # Only now can a coordinator hold both lifetime and cycle locks.
        with exclusive(self.gate), exclusive(self.root/"supervisor"/"worker.lock"), exclusive(self.store.root/"v3-worker.lock"):
            self.replace_test_authority()
            after = fixture.snapshot(self.store)
        restarted, fresh = self.launch(self.gate)
        self.assertEqual(self.receive(fresh), "reader_refused")
        self.wait_exit(restarted)
        self.assertEqual(fixture.snapshot(self.store), after)
