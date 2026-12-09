"""Offline tests for non-qualifying timing; no provider or remote requests."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_v3_ci_inventory as fixtures

ci = fixtures.ci


class DiagnosticTimingTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.InventoryQualificationTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def run_one(self, plan, path=None, index=0):
        f = self.fixture
        with patch("sys.stderr", new_callable=io.StringIO):
            return ci.run_shard(f.root, f.sha, plan, index, "timing-run", 1, path)

    def test_exact_result_and_partition_unchanged_with_timing_enabled(self):
        f = self.fixture
        plan = f.plan(1)
        before = json.dumps(plan, sort_keys=True)
        plain = self.run_one(plan)
        timed = self.run_one(plan, f.base / "timing.json")
        self.assertEqual(timed, plain)
        self.assertEqual(json.dumps(plan, sort_keys=True), before)
        self.assertEqual(ci.verify_results(f.root, f.sha, plan, [timed], "timing-run", 1)["tests"], 6)

    def test_intervals_separate_test_callbacks_from_fixture_and_runner_gaps(self):
        f = self.fixture
        plan = f.plan(1)
        path = f.base / "timing.json"
        with patch.object(ci.time, "perf_counter_ns", side_effect=range(100, 240, 10)):
            result = self.run_one(plan, path)
        value = json.loads(path.read_text())
        self.assertEqual(result["status"], "passed")
        self.assertEqual(value["status"], "complete")
        self.assertEqual(value["test_callback_ns"], 60)
        self.assertEqual(value["outside_test_callbacks_ns"], 70)
        self.assertEqual(sum(x["duration_ns"] for x in value["intervals"]), 130)
        self.assertEqual(len(value["events"]), 14)
        self.assertFalse(value["qualifies_acceptance"])
        self.assertTrue(value["diagnostic_only"])

    def test_actual_module_and_class_fixture_work_is_outside_test_callbacks(self):
        f = self.fixture
        f.write_module("clock", "import unittest\nticks=0\n"
                       "def setUpModule():\n    global ticks\n    ticks += 5\n"
                       "def tearDownModule():\n    global ticks\n    ticks += 7\n"
                       "class Clock(unittest.TestCase):\n"
                       "    @classmethod\n    def setUpClass(cls):\n        global ticks\n        ticks += 11\n"
                       "    @classmethod\n    def tearDownClass(cls):\n        global ticks\n        ticks += 13\n"
                       "    def setUp(self):\n        global ticks\n        ticks += 17\n"
                       "    def test_one(self):\n        global ticks\n        ticks += 19\n"
                       "    def tearDown(self):\n        global ticks\n        ticks += 23\n")
        f.commit()
        plan = f.plan(1)
        module = sys.modules[f.prefix + "_clock"]
        path = f.base / "timing.json"
        with patch.object(ci.time, "perf_counter_ns", side_effect=lambda: module.ticks):
            result = self.run_one(plan, path)
        report = json.loads(path.read_text())
        self.assertEqual(result["status"], "passed")
        self.assertEqual(report["test_callback_ns"], 17 + 19 + 23)
        self.assertEqual(report["outside_test_callbacks_ns"], 5 + 11 + 13 + 7)

    def test_source_run_attempt_and_occurrence_identity_are_retained(self):
        f = self.fixture
        plan = f.plan(2)
        path = f.base / "timing.json"
        self.run_one(plan, path, index=1)
        value = json.loads(path.read_text())
        for key in ("source", "inventory_digest"):
            self.assertEqual(value[key], plan[key])
        self.assertEqual((value["run_id"], value["attempt"], value["shard"]), ("timing-run", 1, 1))
        start = len(plan["shards"][0]["test_ids"])
        self.assertEqual(value["occurrence_start"], start)
        self.assertEqual(value["assigned_test_ids"], plan["shards"][1]["test_ids"])
        self.assertEqual([e["occurrence"] for e in value["events"] if e["event"] == "test_start"],
                         list(range(start, len(plan["test_ids"]))))

    def test_A_B_A_module_class_fixtures_and_repeated_occurrences_unchanged(self):
        f = self.fixture
        baseline, expected, module = f.reentrant_fixture()
        plan = f.plan(1)
        path = f.base / "timing.json"
        result = self.run_one(plan, path)
        self.assertEqual(module.events, expected)
        self.assertEqual(result["tests_run"], baseline.testsRun)
        self.assertEqual(result["started_ids"], plan["test_ids"])
        value = json.loads(path.read_text())
        self.assertEqual(value["status"], "complete")
        self.assertEqual([e["test_id"] for e in value["events"] if e["event"] == "test_start"], plan["test_ids"])
        self.assertEqual(len({e["occurrence"] for e in value["events"] if e["event"] == "test_start"}), 3)

    def test_fixture_failure_remains_rejected_and_diagnostics_incomplete(self):
        f = self.fixture
        baseline, expected, module = f.reentrant_fixture(fail_second=True)
        plan = f.plan(1)
        path = f.base / "timing.json"
        result = self.run_one(plan, path)
        self.assertEqual(module.events, expected)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["problems"]["errors"], len(baseline.errors))
        self.assertEqual(json.loads(path.read_text())["status"], "incomplete")
        with self.assertRaises(ci.QualificationError):
            ci.verify_results(f.root, f.sha, plan, [result], "timing-run", 1)

    def outcomes(self):
        f = self.fixture
        f.write_module("outcomes", "import unittest\nclass Outcomes(unittest.TestCase):\n"
                       "    def test_failed(self): self.fail('fixture failure')\n"
                       "    def test_error(self): raise RuntimeError('fixture error')\n"
                       "    @unittest.skip('fixture skip')\n    def test_skipped(self): pass\n"
                       "    @unittest.expectedFailure\n    def test_expected(self): self.fail('expected')\n"
                       "    @unittest.expectedFailure\n    def test_unexpected(self): pass\n")
        f.commit()
        return f.plan(1)

    def assert_outcomes_rejected(self, plan, result):
        f = self.fixture
        self.assertEqual(result["status"], "failed")
        for field in ("failures", "errors", "skipped", "expectedFailures", "unexpectedSuccesses"):
            self.assertEqual(result["problems"][field], 1)
        with self.assertRaises(ci.QualificationError):
            ci.verify_results(f.root, f.sha, plan, [result], "timing-run", 1)

    def test_clock_failure_never_masks_unittest_failures_errors_or_skips(self):
        f = self.fixture
        plan = self.outcomes()
        path = f.base / "timing.json"
        with patch.object(ci.time, "perf_counter_ns", side_effect=RuntimeError("clock broken")):
            result = self.run_one(plan, path)
        self.assert_outcomes_rejected(plan, result)
        value = json.loads(path.read_text())
        self.assertEqual(value["status"], "incomplete")
        self.assertTrue(value["measurement_error"])

    def test_timing_write_failure_never_masks_nonpassing_result(self):
        f = self.fixture
        plan = self.outcomes()
        result = self.run_one(plan, f.base / "missing" / "timing.json")
        self.assert_outcomes_rejected(plan, result)

    def test_existing_timing_artifact_never_overwritten_or_changes_result(self):
        f = self.fixture
        path = f.base / "timing.json"
        path.write_text("prior")
        result = self.run_one(f.plan(1), path)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(path.read_text(), "prior")

    def test_clock_reversal_is_incomplete_not_a_negative_duration_measurement(self):
        f = self.fixture
        path = f.base / "timing.json"
        with patch.object(ci.time, "perf_counter_ns", side_effect=[100, 90]):
            result = self.run_one(f.plan(1), path)
        self.assertEqual(result["status"], "passed")
        value = json.loads(path.read_text())
        self.assertEqual(value["status"], "incomplete")
        self.assertTrue(value["measurement_error"])
        self.assertEqual(value["intervals"], [])

    def test_timing_cannot_substitute_for_qualifying_result(self):
        f = self.fixture
        path = f.base / "timing.json"
        plan = f.plan(1)
        self.run_one(plan, path)
        with self.assertRaises(ci.QualificationError):
            ci.verify_results(f.root, f.sha, plan, [json.loads(path.read_text())], "timing-run", 1)

    def test_timing_path_inside_checkout_is_rejected_before_execution(self):
        f = self.fixture
        with self.assertRaisesRegex(ci.QualificationError, "outside checkout"):
            self.run_one(f.plan(1), f.root / "timing.json")
        self.assertFalse((f.root / "timing.json").exists())

    def test_cli_preserves_failed_exit_and_result_when_timing_write_fails(self):
        f = self.fixture
        plan = self.outcomes()
        plan_path = f.base / "plan.json"
        result_path = f.base / "result.json"
        plan_path.write_text(json.dumps(plan))
        command = [sys.executable, str(fixtures.TOOL), "run", "--root", str(f.root),
                   "--expected-commit", f.sha, "--plan", str(plan_path), "--shard", "0",
                   "--run-id", "timing-run", "--attempt", "1", "--output", str(result_path),
                   "--timing-output", str(f.base / "missing" / "timing.json")]
        done = subprocess.run(command, env={**os.environ, "PYTHONDONTWRITEBYTECODE":"1"},
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 1)
        self.assert_outcomes_rejected(plan, json.loads(result_path.read_text()))
        self.assertIn("timing diagnostics unavailable", done.stderr)

    def test_cli_timing_cannot_alias_plan_or_result(self):
        f = self.fixture
        plan_path = f.base / "plan.json"
        plan_path.write_text(json.dumps(f.plan(1)))
        result_path = f.base / "result.json"
        result_path.write_text("preserve")
        for path in (plan_path, result_path):
            with self.subTest(path=path), patch("sys.stderr", new_callable=io.StringIO):
                code = ci.main(["run", "--root", str(f.root), "--expected-commit", f.sha,
                                "--plan", str(plan_path), "--shard", "0", "--run-id", "run",
                                "--attempt", "1", "--output", str(result_path), "--timing-output", str(path)])
                self.assertEqual(code, 1)
        self.assertEqual(result_path.read_text(), "preserve")


if __name__ == "__main__":
    unittest.main()
