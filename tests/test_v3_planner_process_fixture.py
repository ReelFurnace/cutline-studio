from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.costing import BudgetLedger
from cutline.workspaces import Workspaces
from tools import v3_planner_canary_fixture as entry
from tools import v3_planner_process_fixture as transport


class PlannerProcessFixture(unittest.TestCase):
    def setUp(self):
        for target in ("socket.socket", "socket.getaddrinfo"):
            denial = patch(target, side_effect=AssertionError("External I/O is forbidden"))
            denial.start()
            self.addCleanup(denial.stop)

    def run_fixture(self, case):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(entry.main(["--exercise-fixture", case]), 0)
        raw = output.getvalue()
        report = json.loads(raw)
        self.assertNotIn("synthetic-untrusted-packet", raw)
        self.assertEqual(report["provider_requests"], 0)
        self.assertFalse(report["dispatch_authorized"])
        self.assertIsNone(report["executable_quote_cents"])
        exercise = report["exercise"]
        self.assertEqual(exercise["synthetic_claim_count"], 1)
        self.assertFalse(exercise["claim_after_restart"])
        self.assertEqual(exercise["fixture_reserved_cents"], 1)
        self.assertEqual(exercise["fixture_disposition"], "reserved")
        return exercise

    def test_simulated_dns_and_read_stalls_timeout_and_keep_hold(self):
        for case, boundary in (("dns-stall", "fake_dns_wait"), ("read-stall", "fake_read_wait")):
            with self.subTest(case=case):
                started = time.monotonic()
                exercise = self.run_fixture(case)
                self.assertLess(time.monotonic() - started, 5)
                info = exercise["process_fixture"]
                self.assertTrue(info["timed_out"])
                self.assertTrue(info["child_started"])
                self.assertTrue(info["child_reaped"])
                self.assertEqual(info["boundary"], boundary)
                self.assertEqual(exercise["fixture_audit"], ["reserve", "dispatch", "uncertain"])

    def test_child_receipt_is_closed_and_returned_as_fixed_classification_only(self):
        report = self.run_fixture("process-accepted")
        info = report["process_fixture"]
        self.assertTrue(info["child_reaped"])
        self.assertFalse(info["timed_out"])
        self.assertEqual(info["boundary"], "fake_receipt")
        self.assertEqual(report["fixture_state"], "accepted")
        self.assertEqual(set(info), {"outcome", "boundary", "child_started", "child_reaped",
                                    "timed_out", "elapsed_ms"})

    def test_altered_child_packet_returns_only_uncertain_classification(self):
        report = self.run_fixture("untrusted-packet")
        self.assertEqual(report["process_fixture"]["boundary"], "unexpected_child_result")
        self.assertEqual(report["fixture_state"], "uncertain")

    def test_launch_failure_after_committed_intent_is_uncertain_no_retry(self):
        with patch.object(subprocess, "Popen", side_effect=OSError("do-not-expose-private-detail")) as launch:
            report = self.run_fixture("read-stall")
        launch.assert_called_once()
        self.assertEqual(report["fixture_state"], "uncertain")
        self.assertEqual(report["process_fixture"]["boundary"], "child_unavailable")
        self.assertFalse(report["process_fixture"]["child_started"])
        self.assertIsNone(report["process_fixture"]["child_reaped"])

    @unittest.skipUnless(os.name == "posix", "uses POSIX waitpid to verify reaping")
    def test_reaped_after_deadline_and_no_environment_or_payload_forwarded(self):
        processes = []
        original = subprocess.Popen
        def capture(args, **kwargs):
            self.assertEqual(kwargs["env"], {})
            self.assertEqual(args[1:4], ["-I", "-S", "-B"])
            self.assertEqual(len(args), 6)
            self.assertEqual(Path(args[4]).name, "v3_planner_process_fixture.py")
            self.assertEqual(args[5], "read-stall")
            proc = original(args, **kwargs)
            processes.append(proc)
            return proc
        with patch.object(subprocess, "Popen", side_effect=capture):
            self.run_fixture("read-stall")
        self.assertEqual(len(processes), 1)
        self.assertIsNotNone(processes[0].returncode)
        with self.assertRaises(ChildProcessError):
            os.waitpid(processes[0].pid, os.WNOHANG)

    def test_fresh_interpreter_refuses_claim_after_timeout(self):
        with TemporaryDirectory(prefix="cut73-process-restart-") as root:
            store = Store(Path(root) / "fixture")
            Workspaces(store)
            ledger = BudgetLedger(store, "owner/default")
            _, _, raw = entry._fixture()
            quote = entry._quote(raw)
            consent = entry.FixtureConsent(quote.request_digest, quote.digest, quote.ceiling_cents)
            self.assertEqual(entry._prepare_fixture(
                ledger, raw=raw, terms=entry.TERMS, consent=consent, now=entry.TEST_TIME), "prepared")
            self.assertTrue(ledger.mark_dispatching(entry.ATTEMPT))
            result = transport.supervise_fixture("read-stall")
            self.assertTrue(result["timed_out"])
            self.assertTrue(result["child_reaped"])
            # Simulate parent death immediately after the child timeout by
            # leaving only the durable intent, with no outcome written.
            source = ("import json, socket, sys; "
                      "socket.socket=lambda *a, **k: (_ for _ in ()).throw(AssertionError()); "
                      "socket.getaddrinfo=socket.socket; "
                      "from cutline.db import Store; from cutline.v3.costing import BudgetLedger; "
                      "ledger=BudgetLedger(Store(sys.argv[1], require_existing=True), 'owner/default'); "
                      "doc=ledger.inspect(sys.argv[2]); "
                      "print(json.dumps([ledger.mark_dispatching(sys.argv[2]), doc['state'], doc['ceiling']]))")
            result = subprocess.run(
                [sys.executable, "-B", "-c", source, str(store.root), entry.ATTEMPT],
                env={}, cwd=entry.ROOT, capture_output=True, timeout=5, check=True)
            self.assertEqual(json.loads(result.stdout), [False, "dispatching", 1])

    def test_unknown_child_case_does_not_create_process(self):
        with patch.object(subprocess, "Popen") as launch:
            with self.assertRaisesRegex(ValueError, "Unknown fixed process"):
                transport.supervise_fixture("https://example.invalid")
        launch.assert_not_called()
