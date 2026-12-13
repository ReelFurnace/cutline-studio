"""Linux-only synthetic #213 launch/kill and accounting witnesses; never a live entrypoint."""
import os
from pathlib import Path
import resource
import signal
import sys
import threading
import time
import unittest

from cutline.db import Conflict
import test_v3_director_attempt as fixture


CHILD = Path(__file__).with_name("director_supervisor_child.py").resolve()


def execute(root, scenario, limit, *, probe=False):
    # One synthetic launch per fresh fixture. Existing launch records are not
    # cleared on errors. This is not trusted lease storage for a deployed node.
    started = time.monotonic_ns()
    deadline = started + limit * 1_000_000_000
    if threading.active_count() != 1:
        raise RuntimeError("Only the single-threaded isolated fixture can fork.")
    args = [sys.executable, "-I", "-B", "-S", str(CHILD)]
    if probe:
        args.append("--check-fence")
    else:
        with (root / "launch").open("x", encoding="ascii") as f:
            f.write(scenario)
    # Fork only this credential-free test process. The deadline starts before
    # fork, and the parent does not wait for exec, imports, DNS or HTTP.
    pid = os.fork()
    if not pid:
        try:
            if scenario == "presession" and not probe:
                (root / "before-setsid").touch(exist_ok=False)
                time.sleep(120)
            os.setsid()
            os.chdir(root)
            fd = os.open(os.devnull, os.O_RDWR)
            for n in range(3):
                os.dup2(fd, n, inheritable=True)
            os.closerange(3, os.sysconf("SC_OPEN_MAX"))
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            os.execve(sys.executable, args, {})
        finally:
            os._exit(82)
    status = None
    try:
        if not probe:
            permit = root / "pending"
            permit.write_text(f"{os.getpid()} {pid} {deadline}", encoding="ascii")
            permit.rename(root / "lease")
        while time.monotonic_ns() < deadline:
            finished, code = os.waitpid(pid, os.WNOHANG)
            if finished:
                status = os.waitstatus_to_exitcode(code)
                break
            time.sleep(0.005)
    finally:
        if status is None:
            # Never signal a reaped PID. Before setsid the new group does not
            # exist yet; the direct child still must be stopped and collected.
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                os.kill(pid, signal.SIGKILL)
            _, code = os.waitpid(pid, 0)
            status = os.waitstatus_to_exitcode(code)
        if not probe:
            (root / "lease").unlink(missing_ok=True)
    return pid, status, (time.monotonic_ns() - started) / 1e9


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux process-group deadline witness")
class SupervisorTests(unittest.TestCase):
    def setUp(self):
        case = self.case = fixture.DirectorAttemptTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.root = case.legacy.root.parent
        (self.root / "FIXTURE_ONLY").write_bytes(b"Director disposable child v1")
        case.authz.reserve()

    def witness(self, scenario, expected, *, stall=None, opened=True):
        limit = 3 if stall else 15
        pid, status, elapsed = execute(self.root, scenario, limit)
        with self.assertRaises(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)
        with self.assertRaises(ProcessLookupError):
            os.killpg(pid, 0)
        if stall:
            self.assertTrue((self.root / stall).exists(), (scenario, status))
            self.assertEqual(status, -signal.SIGKILL)
            self.assertLess(elapsed, limit + 2)
        else:
            self.assertEqual(status, 0 if expected == "accepted" else 10)
        hits = self.root / "connections"
        self.assertEqual(hits.read_bytes() if hits.exists() else b"", b"1" if opened else b"")

        # No body or result pipe to interpret. Inspect the existing ledger after
        # the child is gone. A crash is never evidence of either success or zero cost.
        case = self.case
        recovery = fixture.reopen(*case.args)
        row = recovery.ledger.inspect(case.attempt)
        if scenario in {"before_custody", "after_custody", "wrong_binding"}:
            case.inspect("dispatching", ["dispatch", "director_opening"])
            custody = self.root / "private-effect"
            self.assertEqual(custody.exists(), scenario != "before_custody")
            if custody.exists():
                self.assertEqual(custody.stat().st_mode & 0o777, 0o600)
                self.assertFalse((self.root / "private-effect.pending").exists())
        if row["state"] == "prepared":
            recovery.current_approval = lambda cx: None
            self.assertIsNone(recovery._issue(case.store.scope, case.quote.request_digest, "create"))
        # Recovery has no credential/opener; only this fresh exec may read the
        # private fixture effect and record an interrupted dispatch outcome.
        self.assertEqual(execute(self.root, scenario, 15, probe=True)[1], 0)
        self.assertEqual(hits.read_bytes() if hits.exists() else b"", b"1" if opened else b"")
        actions = ["director_invalidated"] if expected == "prepared" else ["dispatch"]
        if opened:
            actions.append("director_opening")
        if expected != "prepared":
            actions.append(expected)
        entry = case.inspect(expected, actions)
        for marker in ("fixture_prism_1", fixture.MARKER, "version-test", "project-test"):
            self.assertNotIn(marker, fixture.canonical(entry))
        if expected == "accepted":
            self.assertRegex(entry["audit"][-1]["evidence_ref"], r"^sha256:[a-f0-9]{64}$")
        # A fresh supervisor and reconstructed authority cannot reopen the
        # same attempt, even with the original non-expired fixture approval.
        with self.assertRaises(FileExistsError):
            execute(self.root, "completed", 15)
        self.assertEqual(execute(self.root, scenario, 15, probe=True)[1], 0)
        restored = fixture.reopen(*case.args)
        with self.assertRaises(Conflict):
            restored.reserve()
        case.refuse_generic_mutation()
        self.assertEqual(restored.ledger.inspect(case.attempt), entry)

    def test_pre_session_stall_uses_direct_child_kill_and_reap(self):
        self.witness("presession", "prepared", stall="before-setsid", opened=False)

    def test_interpreter_stall_consumes_launch_before_claim(self):
        self.witness("startup", "prepared", stall="boot", opened=False)

    def test_resolver_stall_keeps_full_exposure(self):
        self.witness("dns", "uncertain", stall="resolving")

    def test_read_stall_keeps_full_exposure(self):
        self.witness("read", "uncertain", stall="reading")

    def test_redirect_does_not_make_second_request(self):
        self.witness("redirect", "uncertain")

    def test_invalid_status_is_not_acceptance(self):
        self.witness("status", "uncertain")

    def test_unrecognized_receipt_is_not_acceptance(self):
        self.witness("receipt", "uncertain")

    def test_lease_revoked_after_claim_denies_open(self):
        self.witness("revoked", "uncertain", opened=False)

    def test_accepted_only_under_manual_review(self):
        self.witness("completed", "accepted")

    def test_received_before_custody_cannot_prove_acceptance_on_restart(self):
        self.witness("before_custody", "uncertain", stall="received")

    def test_private_effect_survives_kill_before_ledger_and_recovers_once(self):
        self.witness("after_custody", "accepted", stall="stored")

    def test_different_approval_never_attests_matching_response_bytes(self):
        self.witness("wrong_binding", "uncertain", stall="stored")

    def test_lost_ack_does_not_downgrade_durably_accepted_to_uncertain(self):
        self.witness("lost_ack", "accepted", stall="accepted")
