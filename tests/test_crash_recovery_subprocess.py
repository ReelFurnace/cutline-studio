"""Offline POSIX fixture for one replacement per current deployment epoch.

Neither process is Cutline. READY means the child opened the same synthetic
ledger, not an authenticated START/COMMIT, HTTP health or worker recovery.
The local host fence is cooperative; racing controllers are threads with
separate lock and SQLite handles. The interruption after claim is a simulated
exception, not a host crash. Only the temporary directory identity and synthetic
JSON ledger bytes are checked. No native image, mounts, or service are tested.
"""
import concurrent.futures
import contextlib
import hashlib
import json
import os
from pathlib import Path
import selectors
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid

if os.name == "posix":
    import fcntl


def read_ledger(volume):
    path = volume / "fixture-ledger.json"
    blob = path.read_bytes()
    stat = volume.stat()
    return ((stat.st_dev, stat.st_ino, hashlib.sha256(blob).hexdigest()),
            json.loads(blob))


def child(volume):
    identity, _ = read_ledger(volume)
    print(json.dumps([os.getpid(), uuid.uuid4().hex, *identity]), flush=True)
    sys.stdin.buffer.read()  # No queue, network, ledger writes or provider.
    return 0


def launch(volume):
    return subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve()),
                             "--synthetic-child", str(volume)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)


def ready(process, timeout=5):
    # Accept exactly one bounded newline-terminated JSON greeting. A partial
    # write or a trickle of bytes must not reset the deadline.
    deadline = time.monotonic() + timeout
    frame = bytearray()
    limit = 512
    fd = process.stdout.fileno()
    os.set_blocking(fd, False)
    with selectors.DefaultSelector() as events:
        events.register(fd, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not events.select(remaining):
                raise TimeoutError("incomplete synthetic child greeting")
            try:
                data = os.read(fd, limit - len(frame))
            except BlockingIOError:
                continue
            if not data:
                raise ValueError("EOF before complete synthetic child greeting")
            frame.extend(data)
            if b"\n" in frame:
                if frame.index(b"\n") != len(frame) - 1:
                    raise ValueError("unexpected bytes after synthetic child greeting")
                break
            if len(frame) == limit:
                raise ValueError("synthetic child greeting too large")
    pid, incarnation, *identity = json.loads(frame)
    if pid != process.pid or uuid.UUID(hex=incarnation).hex != incarnation:
        raise ValueError("invalid synthetic child greeting")
    process.fixture_incarnation = incarnation
    return [pid, *identity]


def reap(process):
    try:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
    finally:
        try:
            process.stdin.close()
        finally:
            process.stdout.close()


class FenceTimeout(TimeoutError):
    """No host authority was obtained."""


class HostFixture:
    """Separated host state; one operator/recovery fence across decision + spawn."""

    def __init__(self, host, lock_timeout=5):
        self.host = host
        self.lock_timeout = lock_timeout

    @contextlib.contextmanager
    def fence(self):
        with (self.host / "fixture.lock").open("a+b") as lock:
            deadline = time.monotonic() + self.lock_timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise FenceTimeout("fixture host fence deadline exceeded")
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(min(0.01, remaining))
            with contextlib.closing(sqlite3.connect(self.host / "fixture.db")) as db:
                yield db

    def initialize(self, volume, process):
        with self.fence() as db, db:
            db.execute("""CREATE TABLE current_service(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), epoch INTEGER NOT NULL,
                desired TEXT NOT NULL, original_pid INTEGER NOT NULL, incarnation TEXT NOT NULL,
                device INTEGER NOT NULL, inode INTEGER NOT NULL, digest TEXT NOT NULL,
                consumed INTEGER NOT NULL CHECK(consumed IN (0,1)))""")
            db.execute("INSERT INTO current_service VALUES(1,1,'running',?,?,?,?,?,0)",
                       (process.pid, process.fixture_incarnation, *read_ledger(volume)[0]))

    def operator_stop(self):
        with self.fence() as db, db:
            db.execute("UPDATE current_service SET desired='stopped'")

    def supersede(self, volume, process):
        with self.fence() as db, db:
            db.execute("""UPDATE current_service SET epoch=epoch+1, desired='running',
                       original_pid=?, incarnation=?, device=?, inode=?, digest=?, consumed=0""",
                       (process.pid, process.fixture_incarnation, *read_ledger(volume)[0]))

    def recover(self, epoch, predecessor, volume, register, after_claim=None):
        """Requires the original Popen/wait handle, not a caller-supplied exit code."""
        with contextlib.ExitStack() as stack:
            try:
                db = stack.enter_context(self.fence())
            except FenceTimeout:
                return "hold"
            # No fresh observation from this fixture means no claim. Clean exit
            # never qualifies. This narrowly models an observed SIGKILL only.
            if predecessor is None or predecessor.poll() != -signal.SIGKILL:
                return "hold"
            try:
                identity, ledger = read_ledger(volume)
                settled = ledger["receipt"]["state"] == "settled"
            except (OSError, ValueError, TypeError, KeyError):
                return "hold"
            if not settled:
                return "hold"
            with db:
                changed = db.execute("""UPDATE current_service SET consumed=1
                    WHERE singleton=1 AND epoch=? AND desired='running' AND consumed=0
                    AND original_pid=? AND incarnation=? AND device=? AND inode=? AND digest=?""",
                    (epoch, predecessor.pid, predecessor.fixture_incarnation, *identity)).rowcount
            if changed != 1:
                return "hold"
            # Claim is durable before attempting any child launch. Intentionally
            # forfeit availability on an interrupted attempt rather than reissue.
            if after_claim:
                after_claim()
            register(launch(volume))
            return "launched-not-qualified"


@unittest.skipUnless(os.name == "posix", "requires POSIX SIGKILL, flock and selectable pipes")
class SubprocessRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.volume = root / "synthetic-volume"
        self.volume.mkdir()
        self.ledger = self.volume / "fixture-ledger.json"
        self.receipt = {"receipt": {"id": "synthetic-r1", "state": "settled"},
                        "pinned_credential": "synthetic-key-version-1",
                        "reserved_cents": 476, "provider_submissions": 0}
        self.ledger.write_text(json.dumps(self.receipt), encoding="utf-8")
        self.baseline = self.ledger.read_bytes()
        self.identity = read_ledger(self.volume)[0]
        self.host = HostFixture(root)
        self.launched = []
        self.old = launch(self.volume)
        self.addCleanup(reap, self.old)
        self.assertEqual(ready(self.old), [self.old.pid, *self.identity])
        self.host.initialize(self.volume, self.old)

    def register(self, proc):
        self.launched.append(proc)
        self.addCleanup(reap, proc)

    def crash(self, proc):
        proc.kill()
        self.assertEqual(proc.wait(timeout=5), -signal.SIGKILL)

    def attempt(self, predecessor=None, epoch=1, volume=None, **kwargs):
        return HostFixture(self.host.host).recover(
            epoch, self.old if predecessor is None else predecessor,
            self.volume if volume is None else volume, self.register, **kwargs)

    def assert_unchanged(self):
        self.assertEqual(self.ledger.read_bytes(), self.baseline)
        self.assertEqual(read_ledger(self.volume), (self.identity, self.receipt))

    def test_crash_then_single_launch_with_lost_ack_and_replacement_crash(self):
        self.crash(self.old)
        self.attempt()  # deliberately discard the controller acknowledgement
        self.assertEqual(len(self.launched), 1)
        replacement, = self.launched
        self.assertEqual(ready(replacement), [replacement.pid, *self.identity])
        self.assertEqual(self.attempt(), "hold")
        self.crash(replacement)
        self.assertEqual(self.attempt(predecessor=replacement), "hold")
        self.assertEqual(self.attempt(), "hold")
        self.assertEqual(len(self.launched), 1)
        self.assert_unchanged()

    def test_partial_greeting_times_out_without_assigning_identity(self):
        # Finite child lifetime also keeps a regressed blocking reader from
        # hanging this test indefinitely. Ensure the first byte has arrived.
        proc = subprocess.Popen([sys.executable, "-I", "-B", "-c",
                                 "import os,time; os.write(1,b'['); time.sleep(1)"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(reap, proc)
        with selectors.DefaultSelector() as events:
            events.register(proc.stdout, selectors.EVENT_READ)
            self.assertTrue(events.select(5), "child did not send partial greeting")
        with self.assertRaisesRegex(TimeoutError, "incomplete"):
            ready(proc, timeout=0.04)
        self.assertFalse(hasattr(proc, "fixture_incarnation"))

    def test_contended_host_fence_expires_without_claim_or_launch(self):
        self.crash(self.old)
        locked, release = threading.Event(), threading.Event()

        def hold_lock():
            with self.host.fence():
                locked.set()
                release.wait(timeout=2)  # even a regressed waiter cannot hang CI

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            holder = pool.submit(hold_lock)
            try:
                self.assertTrue(locked.wait(timeout=5))
                contender = HostFixture(self.host.host, lock_timeout=0.04)
                self.assertEqual(contender.recover(1, self.old, self.volume, self.register),
                                 "hold")
                self.assertEqual(self.launched, [])
            finally:
                release.set()
            holder.result(timeout=5)
        # A timeout didn't consume the claim. Only actual authority can launch.
        self.assertEqual(self.attempt(), "launched-not-qualified")
        proc, = self.launched
        self.assertEqual(ready(proc), [proc.pid, *self.identity])
        self.assert_unchanged()

    def test_lost_claim_before_launch_is_not_reissued(self):
        self.crash(self.old)

        def interrupted():
            raise InterruptedError("simulated controller interruption after commit")

        with self.assertRaises(InterruptedError):
            self.attempt(after_claim=interrupted)
        self.assertEqual(self.attempt(), "hold")
        self.assertEqual(self.launched, [])
        self.assert_unchanged()

    def test_intended_stop_holds_even_if_original_is_killed(self):
        self.host.operator_stop()
        self.crash(self.old)
        self.assertEqual(self.attempt(), "hold")
        self.assertEqual(self.launched, [])
        self.assert_unchanged()

    def test_superseded_epoch_cannot_claim_even_for_same_volume(self):
        self.crash(self.old)
        new = launch(self.volume)  # separate intentional deployment
        self.addCleanup(reap, new)
        self.assertEqual(ready(new), [new.pid, *self.identity])
        self.host.supersede(self.volume, new)
        self.assertEqual(self.attempt(), "hold")
        self.assertEqual(self.attempt(predecessor=self.old, epoch=2), "hold")
        self.assertEqual(self.attempt(predecessor=new, epoch=2), "hold")  # alive
        self.crash(new)
        self.assertEqual(self.attempt(predecessor=new, epoch=1), "hold")
        self.assertEqual(self.attempt(predecessor=new, epoch=2), "launched-not-qualified")
        replacement, = self.launched
        self.assertEqual(ready(replacement), [replacement.pid, *self.identity])
        self.assert_unchanged()

    def test_two_controllers_observing_same_exit_launch_one_child(self):
        self.crash(self.old)
        barrier = threading.Barrier(2)
        processes = []

        def contend(_index):
            host = HostFixture(self.host.host)
            barrier.wait(timeout=5)
            return host.recover(1, self.old, self.volume, processes.append)

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(contend, range(2)))
            self.assertEqual(sorted(results), ["hold", "launched-not-qualified"])
            proc, = processes
            self.assertEqual(ready(proc), [proc.pid, *self.identity])
            self.assert_unchanged()
        finally:
            for proc in processes:
                reap(proc)

    def test_clean_exit_and_missing_original_handle_do_not_authorize(self):
        self.old.stdin.close()
        self.assertEqual(self.old.wait(timeout=5), 0)
        self.assertEqual(self.attempt(), "hold")
        self.assertEqual(self.host.recover(1, None, self.volume, self.register), "hold")
        self.assertEqual(self.launched, [])
        self.assert_unchanged()

    def test_other_volume_and_changed_or_uncertain_receipt_hold(self):
        self.crash(self.old)
        other = self.volume.parent / "other"
        other.mkdir()
        (other / self.ledger.name).write_bytes(self.baseline)
        self.assertEqual(self.attempt(volume=other), "hold")
        self.assertEqual(self.attempt(volume=other / "missing"), "hold")
        for field, value in (("reserved_cents", 477), ("pinned_credential", "other")):
            self.ledger.write_text(json.dumps({**self.receipt, field: value}))
            self.assertEqual(self.attempt(), "hold")
        pending = {**self.receipt, "receipt": {"id": "synthetic-r1", "state": "uncertain"}}
        self.ledger.write_text(json.dumps(pending))
        self.assertEqual(self.attempt(), "hold")
        self.assertEqual(self.launched, [])


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--synthetic-child":
        sys.exit(child(Path(sys.argv[2])))
    unittest.main()
