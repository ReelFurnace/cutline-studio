"""Paired offline process proof, not installed helper/native startup qualification."""
from contextlib import ExitStack
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from cutline.db import Store
from tools import v3_paired_readiness_fixture as protocol
from tools.v3_lifecycle_handshake_fixture import MARKER, open_lock

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/v3_paired_readiness_fixture.py"


class PairedReadinessTests(unittest.TestCase):
    def setUp(self):
        protocol.verify_dependencies()
        self.stack = self.enterContext(ExitStack())
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="paired-readiness-", dir=ROOT)))
        (self.root / "FIXTURE_ONLY").write_bytes(MARKER)
        for name in ("outer.lock", "owner.lock", "release.lock"):
            (self.root / name).touch(mode=0o600)
        (self.root / "authority").mkdir(mode=0o700)
        self.document = {"schema_version": "cutline.reader-authority.v1", "authority_id": "a" * 32,
                         "generation": 3, "required_contracts": sorted(protocol.CONTRACTS)}
        self.authority = self.root / "authority/reader-floor.json"
        self.write_authority()
        self.expected_digest = hashlib.sha256(self.authority.read_bytes()).hexdigest()
        self.env = {"PATH": os.defpath, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
                    "CUTLINE_ENABLE_LIVE": "0", "CUTLINE_PUBLIC_LIVE": "0",
                    "CUTLINE_ENABLE_TOPIC_SUGGESTIONS": "0", "CUTLINE_PUBLIC_SIGNUP": "0",
                    "CUTLINE_ADMISSION_LOCK": str(self.root / "release.lock")}
        self.stack.enter_context(patch.dict(os.environ, self.env, clear=True))
        self.stack.enter_context(patch.object(socket, "socket", side_effect=AssertionError("No parent network")))
        self.store = Store(self.root / "data")
        with self.store.tx() as cx:
            cx.execute("CREATE TABLE fixture_retained (value TEXT NOT NULL)")
            cx.execute("INSERT INTO fixture_retained VALUES ('synthetic-no-provider-exposure')")
        self.outer = open_lock(self.root / "outer.lock")
        fcntl.flock(self.outer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.gate = None
        self.rehold_gate()
        self.session = secrets.token_hex(16)
        self.children = []
        self.tickets = {}
        self.active = None
        self.addCleanup(self.close_host)

    def write_authority(self):
        self.authority.write_text(json.dumps(self.document)); self.authority.chmod(0o600)

    def close_host(self):
        for proc in self.children:
            if proc.poll() is None:
                if not proc.stdin.closed:
                    proc.stdin.close()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill(); proc.wait(timeout=3)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if not stream.closed:
                    stream.close()
        self.release_gate()
        os.close(self.outer)

    def release_gate(self):
        if self.gate is not None:
            os.close(self.gate); self.gate = None

    def rehold_gate(self):
        if self.gate is None:
            self.gate = open_lock(self.root / "release.lock")
            fcntl.flock(self.gate, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def ticket(self):
        now = time.monotonic()
        return {"schema": "cutline.paired-fixture.v1", "session": self.session,
                "attempt": secrets.token_hex(16), "candidate": protocol.CANDIDATE,
                "policy": protocol.POLICY_ID, "root": str(self.root), "locks": protocol.lock_stamps(self.root),
                "authority": {"id": "a" * 32, "generation": 3, "digest": self.expected_digest},
                "issued": now, "expires": now + 25}

    def launch(self, ticket=None, cleanup_fault=False):
        ticket = self.ticket() if ticket is None else ticket
        proc = subprocess.Popen([sys.executable, str(TOOL), str(self.root), *(["--fault-cleanup"] if cleanup_fault else [])],
                                cwd=ROOT, env=self.env, text=True, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=1)
        self.children.append(proc)
        self.tickets[proc.pid] = copy.deepcopy(ticket)
        protocol.send(proc.stdin, ticket)
        return proc, ticket, protocol.read_message(proc.stdout)

    def command(self, proc, ticket, op):
        protocol.send(proc.stdin, {"op": op, "ticket": ticket})
        return protocol.read_message(proc.stdout)

    def start(self, proc, ticket, ack):
        if self.active is not None or self.gate is None or proc.poll() is not None:
            raise protocol.ProtocolError("Host not ready for a new candidate")
        protocol.validate_ack(ack, ticket, proc.pid, self.root)
        self.active = proc
        self.release_gate()  # The only positive path: accepted ACK, then explicit START.
        return self.command(proc, ticket, "start")

    def finish(self, proc, message):
        if message.get("ticket") != self.tickets[proc.pid] or message.get("pid") != proc.pid:
            raise protocol.ProtocolError("Cleanup acknowledgement session mismatch")
        if message["phase"] != "stopped" and not (message["phase"] == "error" and message["cleaned"]):
            raise protocol.ProtocolError("Candidate cleanup not acknowledged")
        self.assertEqual(proc.wait(timeout=3), 0)
        self.assertFalse(protocol.exclusive_blocked(self.root / "owner.lock"))
        if self.active is proc:
            self.active = None

    def assert_outer_held(self):
        code = "import fcntl,os,sys; f=os.open(sys.argv[1],os.O_RDONLY);\ntry: fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)\nexcept BlockingIOError: print('held')\nelse: print('free')\nfinally: os.close(f)"
        result = subprocess.run([sys.executable, "-c", code, str(self.root / "outer.lock")],
                                env=self.env, capture_output=True, text=True, timeout=3, check=True)
        self.assertEqual(result.stdout.strip(), "held")

    def zero(self, message):
        self.assertEqual(message["counts"], {"store": 0, "sqlite": 0, "recovery": 0})

    def test_partial_pipe_line_has_a_real_deadline_and_duplicate_keys_refuse(self):
        for payload, reason in ((b'{"partial":', "deadline"), (b'{"op":1,"op":2}\n', "Duplicate")):
            reader, writer = os.pipe()
            try:
                os.write(writer, payload)
                with os.fdopen(reader, "r") as stream:
                    reader = None
                    with self.assertRaisesRegex(protocol.ProtocolError, reason):
                        protocol.read_message(stream, timeout=0.02)
            finally:
                if reader is not None:
                    os.close(reader)
                os.close(writer)

    def test_two_phase_actual_services_and_clean_same_image_successor(self):
        before = self.store.db.read_bytes()
        proc, ticket, ack = self.launch()
        self.assertEqual(ack["phase"], "control-ready"); self.zero(ack)
        self.assertEqual(before, self.store.db.read_bytes()); self.assert_outer_held()
        ready = self.start(proc, ticket, ack)
        self.assertEqual(ready["phase"], "data-ready")
        self.assertEqual(ready["counts"]["store"], 1)
        self.assertGreater(ready["counts"]["sqlite"], 0)
        self.assertTrue(ready["outer_held"]); self.assertTrue(ready["readiness"]["services_ready"])
        self.assert_outer_held()
        with self.assertRaises(protocol.ProtocolError):
            self.start(proc, ticket, ack)  # Duplicate ACK cannot trigger another bootstrap.
        self.finish(proc, self.command(proc, ticket, "stop")); self.assert_outer_held()
        self.rehold_gate()
        successor, next_ticket, next_ack = self.launch()
        self.assertNotEqual(ticket["attempt"], next_ticket["attempt"])
        with self.assertRaises(protocol.ProtocolError):
            self.start(successor, next_ticket, ack)  # Same image, wrong invocation.
        self.assertEqual(self.start(successor, next_ticket, next_ack)["phase"], "data-ready")
        self.finish(successor, self.command(successor, next_ticket, "stop"))
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT value FROM fixture_retained").fetchone()[0],
                             "synthetic-no-provider-exposure")

    def test_rejected_ack_and_dropped_ex_never_implicitly_grant_start(self):
        proc, ticket, ack = self.launch()
        invalid = [None, {}, {**ack, "pid": proc.pid + 1},
                   {**ack, "counts": {"store": False, "sqlite": 0, "recovery": 0}},
                   {**ack, "ticket": {**ticket, "attempt": "b" * 32}},
                   {**ack, "ticket": {**ticket, "expires": ticket["issued"] - 1}}]
        for changed in invalid:
            with self.assertRaises(protocol.ProtocolError):
                self.start(proc, ticket, changed)
            self.assertIsNotNone(self.gate)
        self.release_gate()  # Simulate aborted host dropping EX without a START grant.
        status = self.command(proc, ticket, "status")
        self.zero(status); self.assertFalse(status["readiness"]["services_ready"])
        self.assertTrue(status["outer_held"])
        self.finish(proc, self.command(proc, ticket, "cancel")); self.assert_outer_held()

    def test_stale_or_wrong_candidate_ticket_refuses_before_control_and_store(self):
        for change in ({"candidate": "b" * 40}, {"expires": time.monotonic() - 1}, {"policy": "foreign"}):
            ticket = self.ticket(); ticket.update(change)
            proc, _, result = self.launch(ticket)
            self.assertEqual(result["phase"], "error"); self.zero(result)
            self.finish(proc, result)

    def test_missing_or_incompatible_authority_refuses_before_control_and_store(self):
        for mode in ("missing", "incompatible"):
            if mode == "missing":
                self.authority.unlink()
            else:
                self.document["required_contracts"] = ["cutline.execution.v2"]; self.write_authority()
            proc, _, result = self.launch()
            self.assertEqual(result["phase"], "error"); self.zero(result)
            self.finish(proc, result)

    def test_authority_changed_after_ack_refuses_inside_startup_sh_before_store(self):
        proc, ticket, ack = self.launch()
        self.document["generation"] = 4; self.write_authority()
        result = self.start(proc, ticket, ack)
        self.assertEqual(result["phase"], "error"); self.zero(result)
        self.finish(proc, result)

    def test_replaced_lock_after_ack_rejected_before_host_releases_old_ex(self):
        proc, ticket, ack = self.launch()
        (self.root / "release.lock").rename(self.root / "old-release.lock")
        (self.root / "release.lock").touch(mode=0o600)
        with self.assertRaises(protocol.ProtocolError):
            self.start(proc, ticket, ack)
        self.assertIsNotNone(self.gate)
        stopped = self.command(proc, ticket, "cancel"); self.zero(stopped)
        self.finish(proc, stopped)

    def test_duplicate_process_cannot_ack_while_first_owns_lifecycle(self):
        first, ticket, ack = self.launch(); self.zero(ack)
        second, _, error = self.launch()
        self.assertEqual(error["phase"], "error"); self.zero(error)
        self.assertEqual(second.wait(timeout=3), 0)
        self.assertTrue(protocol.exclusive_blocked(self.root / "owner.lock"))
        self.finish(first, self.command(first, ticket, "cancel"))

    def test_timeout_or_host_pipe_eof_does_not_open_store(self):
        before = self.store.db.read_bytes()
        proc, ticket, ack = self.launch(); self.zero(ack)
        with self.assertRaises(protocol.ProtocolError):
            protocol.read_message(proc.stdout, timeout=0)  # No data-ready before grant.
        proc.stdin.close(); self.assertEqual(proc.wait(timeout=3), 0)
        self.assertEqual(before, self.store.db.read_bytes())
        self.assertFalse(protocol.exclusive_blocked(self.root / "owner.lock"))
        self.assert_outer_held()

    def test_withheld_initial_ticket_host_timeout_then_eof_never_opens_store(self):
        before = self.store.db.read_bytes()
        proc = subprocess.Popen([sys.executable, str(TOOL), str(self.root)], cwd=ROOT, env=self.env,
                                text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, bufsize=1)
        self.children.append(proc); self.tickets[proc.pid] = None
        with self.assertRaises(protocol.ProtocolError):
            protocol.read_message(proc.stdout, timeout=0)
        proc.stdin.close()
        error = protocol.read_message(proc.stdout)
        self.assertEqual(error["phase"], "error"); self.zero(error)
        self.finish(proc, error)
        self.assertEqual(before, self.store.db.read_bytes()); self.assert_outer_held()

    def test_cleanup_failure_bars_fallback_until_real_fence_cleanup_and_exit(self):
        first, ticket, ack = self.launch(cleanup_fault=True)
        self.assertEqual(self.start(first, ticket, ack)["phase"], "data-ready")
        failed = self.command(first, ticket, "stop")
        self.assertEqual(failed["phase"], "cleanup-failed"); self.assertTrue(failed["owner_retained"])
        with self.assertRaises(protocol.ProtocolError):
            self.finish(first, failed)
        self.assertTrue(protocol.exclusive_blocked(self.root / "data/worker.lock"))
        self.rehold_gate(); self.assert_outer_held()
        blocked, _, error = self.launch()
        self.assertEqual(error["phase"], "error"); self.zero(error)
        self.assertEqual(blocked.wait(timeout=3), 0)
        self.finish(first, self.command(first, ticket, "repair-stop"))
        self.document["required_contracts"] = ["cutline.execution.v2"]; self.write_authority()
        unsupported, _, refusal = self.launch()
        self.assertEqual(refusal["phase"], "error"); self.zero(refusal)
        self.finish(unsupported, refusal)
        self.assertIsNotNone(self.gate); self.assert_outer_held()
        self.document["required_contracts"] = sorted(protocol.CONTRACTS); self.write_authority()
        fallback, next_ticket, next_ack = self.launch()
        self.assertEqual(self.start(fallback, next_ticket, next_ack)["phase"], "data-ready")
        self.finish(fallback, self.command(fallback, next_ticket, "stop")); self.assert_outer_held()


if __name__ == "__main__":
    unittest.main()
