"""Focused offline qualification tests; no repository workflow is changed."""

from collections import Counter
from copy import deepcopy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import uuid


TOOL = Path(__file__).resolve().parents[1] / "tools" / "v3_ci_inventory.py"
spec = importlib.util.spec_from_file_location("ci_inventory_candidate", TOOL)
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)


class InventoryQualificationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "repo"
        (self.root / "tests").mkdir(parents=True)
        self.prefix = "test_fixture_" + uuid.uuid4().hex
        self.paths = list(sys.path)
        self.addCleanup(lambda: setattr(sys, "path", self.paths))
        self.addCleanup(self.clear_modules)
        self.addCleanup(patch.stopall)
        patch.object(sys, "dont_write_bytecode", True).start()
        for suffix, count in (("a", 3), ("b", 2), ("c", 1)):
            self.write_module(suffix, "import unittest\nclass Cases(unittest.TestCase):\n" +
                              "".join(f"    def test_{i}(self): self.assertTrue(True)\n" for i in range(count)))
        self.git("init", "-q")
        self.commit()

    def clear_modules(self):
        for name in list(sys.modules):
            if name.startswith(self.prefix):
                del sys.modules[name]

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True, stderr=subprocess.DEVNULL).strip()

    def write_module(self, suffix, text):
        (self.root / "tests" / f"{self.prefix}_{suffix}.py").write_text(text)

    def commit(self):
        self.git("add", ".")
        self.git("-c", "user.name=Offline Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", "Synthetic fixture")
        self.sha = self.git("rev-parse", "HEAD")

    def plan(self, shards=2):
        return ci.make_plan(self.root, self.sha, shards)[0]

    def results(self, plan):
        with patch("sys.stderr", new_callable=io.StringIO):
            return [ci.run_shard(self.root, self.sha, plan, i, "run-123", 2)
                    for i in range(len(plan["shards"]))]

    def verify(self, plan, results):
        return ci.verify_results(self.root, self.sha, plan, results, "run-123", 2)

    def test_deterministic_complete_module_preserving_partition(self):
        plan = self.plan()
        self.assertEqual(plan, self.plan())
        self.assertEqual(len(plan["test_ids"]), 6)
        self.assertEqual([len(s["test_ids"]) for s in plan["shards"]], [3, 3])
        modules = [m for s in plan["shards"] for m in s["modules"]]
        self.assertEqual(len(modules), len(set(modules)))
        self.assertEqual(Counter(t for s in plan["shards"] for t in s["test_ids"]), Counter(plan["test_ids"]))
        self.assertEqual([t for shard in plan["shards"] for t in shard["test_ids"]], plan["test_ids"])
        for shard in plan["shards"]:
            self.assertTrue(all(any(t.startswith(m + ".") for m in shard["modules"]) for t in shard["test_ids"]))
        results = self.results(plan)
        self.assertEqual(self.verify(plan, results)["tests"], 6)
        self.assertEqual(self.verify(plan, list(reversed(results)))["status"], "passed")

    def test_missing_duplicate_unknown_and_nonpassing_shards_fail_closed(self):
        plan = self.plan()
        results = self.results(plan)
        variants = [results[:-1], results + [results[0]], [results[0], results[0]]]
        for status in ("failed", "skipped", "cancelled", "in_progress"):
            changed = deepcopy(results)
            changed[0]["status"] = status
            variants.append(changed)
        changed = deepcopy(results)
        changed[0]["shard"] = 99
        variants.append(changed)
        for changed in variants:
            with self.subTest(changed=changed), self.assertRaises(ci.QualificationError):
                self.verify(plan, changed)

    def test_exact_execution_multiplicities_not_just_sets_or_counts(self):
        plan = self.plan()
        results = self.results(plan)
        variants = []
        for field in ("started_ids", "passed_ids"):
            for operation in ("missing", "duplicate", "substitute", "extra"):
                changed = deepcopy(results)
                ids = changed[0][field]
                if operation == "missing": ids.pop()
                elif operation == "duplicate": ids.append(ids[0])
                elif operation == "substitute": ids[-1] = ids[0]
                else: ids.append("not_in_inventory.Case.test_extra")
                variants.append(changed)
        for changed in variants:
            with self.subTest(changed=changed), self.assertRaises(ci.QualificationError):
                self.verify(plan, changed)

    def test_source_inventory_run_attempt_and_module_binding(self):
        plan = self.plan()
        results = self.results(plan)
        variants = []
        for field, value in (("run_id", "old-run"), ("attempt", 1),
                             ("inventory_digest", "0" * 64), ("modules", []), ("tests_run", 0)):
            changed = deepcopy(results)
            changed[0][field] = value
            variants.append(changed)
        for field in ("commit", "tree", "runner_sha256", "python"):
            changed = deepcopy(results)
            changed[0]["source"][field] = "wrong-source"
            variants.append(changed)
        for changed in variants:
            with self.subTest(changed=changed), self.assertRaises(ci.QualificationError):
                self.verify(plan, changed)

    def test_skipped_failure_and_incomplete_problem_evidence_cannot_claim_pass(self):
        plan = self.plan()
        results = self.results(plan)
        for name in ("failures", "errors", "skipped", "expectedFailures", "unexpectedSuccesses"):
            changed = deepcopy(results)
            changed[0]["problems"][name] = 1
            with self.subTest(name=name), self.assertRaises(ci.QualificationError):
                self.verify(plan, changed)
        for name in ("problems", "started_ids", "passed_ids"):
            changed = deepcopy(results)
            del changed[0][name]
            with self.subTest(missing=name), self.assertRaises(ci.QualificationError):
                self.verify(plan, changed)

    def test_changed_inventory_fails_even_with_recomputed_self_digest(self):
        plan = self.plan()
        for mutate in (
            lambda p: p["shards"][0]["modules"].append(p["shards"][0]["modules"][0]),
            lambda p: p["test_ids"].pop(),
            lambda p: p["shards"][0]["test_ids"].pop(),
        ):
            changed = deepcopy(plan)
            mutate(changed)
            changed["inventory_digest"] = ci._digest({k: v for k, v in changed.items() if k != "inventory_digest"})
            with self.assertRaises(ci.QualificationError):
                ci.validate_plan(self.root, self.sha, changed)

    def test_new_source_test_module_invalidates_old_plan(self):
        plan = self.plan()
        self.write_module("new", "import unittest\nclass New(unittest.TestCase):\n    def test_new(self): pass\n")
        self.commit()
        self.assertEqual(len(self.plan()["test_ids"]), 7)
        with self.assertRaises(ci.QualificationError):
            ci.validate_plan(self.root, self.sha, plan)

    def test_wrong_sha_dirty_checkout_and_empty_shards_fail_closed(self):
        with self.assertRaisesRegex(ci.QualificationError, "Wrong source"):
            ci.make_plan(self.root, "0" * 40, 2)
        for count in (0, 4, True):
            with self.assertRaises(ci.QualificationError):
                self.plan(count)
        (self.root / "unexpected.txt").write_text("dirty")
        with self.assertRaisesRegex(ci.QualificationError, "Dirty"):
            self.plan()

    def test_import_failure_fails_discovery(self):
        self.write_module("bad", "raise RuntimeError('offline synthetic import failure')\n")
        self.commit()
        with self.assertRaisesRegex(ci.QualificationError, "discovery/import"):
            self.plan()

    def test_imported_ids_preserve_multiplicity_and_defining_module_order(self):
        self.write_module("imported", f"from {self.prefix}_a import Cases as ImportedCases\n")
        self.commit()
        plan = self.plan(shards=1)
        with self.assertRaisesRegex(ci.QualificationError, "safe nonempty"):
            self.plan(shards=2)
        counts = Counter(plan["test_ids"])
        self.assertEqual(len(plan["test_ids"]), 9)
        self.assertEqual(len(counts), 6)
        self.assertEqual(sorted(counts.values()), [1, 1, 1, 2, 2, 2])
        defining_module = self.prefix + "_a"
        assigned = [s for s in plan["shards"] if defining_module in s["modules"]]
        self.assertEqual(len(assigned), 1)
        self.assertEqual(len(assigned[0]["test_ids"]), 9)
        results = self.results(plan)
        self.assertEqual(self.verify(plan, results)["tests"], 9)
        result = results[assigned[0]["index"]]
        original_order = [f"{defining_module}.Cases.test_{i}" for i in range(3)]
        middle = [f"{self.prefix}_b.Cases.test_{i}" for i in range(2)] + [f"{self.prefix}_c.Cases.test_0"]
        self.assertEqual(result["started_ids"], original_order + middle + original_order)
        for field in ("started_ids", "passed_ids"):
            for operation in ("missing", "extra"):
                changed = deepcopy(results)
                ids = changed[assigned[0]["index"]][field]
                if operation == "missing": ids.pop()
                else: ids.append(ids[0])
                with self.subTest(field=field, operation=operation), self.assertRaises(ci.QualificationError):
                    self.verify(plan, changed)

    def reentrant_fixture(self, fail_second=False):
        (self.root / "tests" / f"{self.prefix}_c.py").unlink()
        self.write_module("a", "import unittest\nevents=[]\nactivations=0\n"
                          "def setUpModule():\n    global activations\n    activations+=1\n"
                          "    events.append('A.setup')\n"
                          f"    if activations == 2 and {fail_second!r}: raise RuntimeError('second setup rejected')\n"
                          "def tearDownModule(): events.append('A.teardown')\n"
                          "class Cases(unittest.TestCase):\n"
                          "    @classmethod\n    def setUpClass(cls): events.append('A.class.setup')\n"
                          "    @classmethod\n    def tearDownClass(cls): events.append('A.class.teardown')\n"
                          "    def test_one(self): events.append('A.test')\n")
        self.write_module("b", f"import unittest\nimport {self.prefix}_a as shared\n"
                          "def setUpModule(): shared.events.append('B.setup')\n"
                          "def tearDownModule(): shared.events.append('B.teardown')\n"
                          "class Other(unittest.TestCase):\n"
                          "    @classmethod\n    def setUpClass(cls): shared.events.append('B.class.setup')\n"
                          "    @classmethod\n    def tearDownClass(cls): shared.events.append('B.class.teardown')\n"
                          "    def test_one(self): shared.events.append('B.test')\n")
        self.write_module("z_imported", f"from {self.prefix}_a import Cases as Repeated\n")
        self.commit()
        loader = unittest.TestLoader()
        baseline = loader.discover(str(self.root / "tests"))
        self.assertEqual(loader.errors, [])
        outcome = unittest.TestResult()
        baseline.run(outcome)
        module = sys.modules[self.prefix + "_a"]
        events = list(module.events)
        module.events.clear()
        module.activations = 0
        return outcome, events, module

    def test_ordinary_unittest_A_B_A_module_and_class_fixture_parity(self):
        baseline, expected, module = self.reentrant_fixture()
        self.assertTrue(baseline.wasSuccessful())
        self.assertEqual(baseline.testsRun, 3)
        self.assertEqual(expected.count("A.setup"), 2)
        self.assertEqual(expected.count("A.class.setup"), 2)
        plan = self.plan(shards=1)
        with self.assertRaisesRegex(ci.QualificationError, "safe nonempty"):
            self.plan(shards=2)
        results = self.results(plan)
        self.assertEqual(self.verify(plan, results)["tests"], baseline.testsRun)
        self.assertEqual(module.events, expected)
        self.assertEqual(results[0]["started_ids"], plan["test_ids"])

    def test_second_A_setup_failure_is_not_hidden_by_sharding(self):
        baseline, expected, module = self.reentrant_fixture(fail_second=True)
        self.assertEqual(len(baseline.errors), 1)
        self.assertEqual(baseline.testsRun, 2)
        plan = self.plan(shards=1)
        results = self.results(plan)
        self.assertEqual(results[0]["status"], "failed")
        self.assertEqual(results[0]["problems"]["errors"], 1)
        self.assertEqual(results[0]["tests_run"], baseline.testsRun)
        self.assertEqual(module.events, expected)
        with self.assertRaises(ci.QualificationError):
            self.verify(plan, results)

    def test_overlapping_module_intervals_coalesce_and_only_safe_cuts_remain(self):
        classes = {m: type("Cases", (unittest.TestCase,), {"__module__": m, "test_one": lambda self: None})
                   for m in ("A", "B", "C", "D", "E")}
        cases = [classes[m]("test_one") for m in ("A", "B", "A", "C", "B", "D", "E")]
        groups = ci.partition(cases, 3)
        self.assertEqual([g["modules"] for g in groups], [["A", "B", "C"], ["D"], ["E"]])
        self.assertEqual([t for group in groups for t in group["test_ids"]], [c.id() for c in cases])
        with self.assertRaisesRegex(ci.QualificationError, "safe nonempty"):
            ci.partition(cases, 4)

    def test_same_execution_counts_in_wrong_order_fail_closed(self):
        plan = self.plan()
        results = self.results(plan)
        for field in ("started_ids", "passed_ids"):
            changed = deepcopy(results)
            changed[0][field] = list(reversed(changed[0][field]))
            self.assertEqual(Counter(changed[0][field]), Counter(results[0][field]))
            with self.subTest(field=field), self.assertRaisesRegex(ci.QualificationError, "occurrence order"):
                self.verify(plan, changed)

    def test_actual_failed_and_skipped_tests_make_shards_fail(self):
        self.write_module("outcomes", "import unittest\nclass Outcomes(unittest.TestCase):\n"
                          "    def test_failed(self): self.fail('intentional fixture failure')\n"
                          "    @unittest.skip('intentional fixture skip')\n    def test_skipped(self): pass\n")
        self.commit()
        plan = self.plan()
        results = self.results(plan)
        self.assertTrue(any(r["status"] == "failed" for r in results))
        self.assertEqual(sum(r["problems"]["failures"] for r in results), 1)
        self.assertEqual(sum(r["problems"]["skipped"] for r in results), 1)
        with self.assertRaises(ci.QualificationError):
            self.verify(plan, results)

    def test_load_tests_order_and_module_fixture_lifecycle_are_preserved(self):
        self.write_module("ordered", "import unittest\nstate=[]\n"
                          "def setUpModule(): state.append('module')\n"
                          "class Ordered(unittest.TestCase):\n"
                          "    def test_z(self):\n        self.assertEqual(state, ['module']); state.append('z')\n"
                          "    def test_a(self): self.assertEqual(state, ['module', 'z'])\n"
                          "def load_tests(loader, tests, pattern):\n"
                          "    return unittest.TestSuite([Ordered('test_z'), Ordered('test_a')])\n")
        self.commit()
        plan = self.plan()
        results = self.results(plan)
        self.assertEqual(self.verify(plan, results)["tests"], 8)

    def test_custom_suite_semantics_fail_closed_instead_of_being_flattened(self):
        self.write_module("custom", "import unittest\nclass Special(unittest.TestSuite): pass\n"
                          "class Custom(unittest.TestCase):\n    def test_one(self): pass\n"
                          "def load_tests(loader, tests, pattern):\n    return Special([Custom('test_one')])\n")
        self.commit()
        with self.assertRaisesRegex(ci.QualificationError, "Custom suite"):
            self.plan()

    def test_actual_expected_failure_unexpected_success_and_skipped_subtest_fail(self):
        self.write_module("special", "import unittest\nclass Special(unittest.TestCase):\n"
                          "    @unittest.expectedFailure\n    def test_expected(self): self.fail('expected')\n"
                          "    @unittest.expectedFailure\n    def test_unexpected(self): pass\n"
                          "    def test_subtest(self):\n        with self.subTest(case=1): self.skipTest('skip')\n")
        self.commit()
        plan = self.plan()
        results = self.results(plan)
        for field in ("skipped", "expectedFailures", "unexpectedSuccesses"):
            self.assertEqual(sum(r["problems"][field] for r in results), 1)
        with self.assertRaises(ci.QualificationError):
            self.verify(plan, results)

    def test_cli_full_plan_run_verify_and_missing_result_nonzero(self):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        common = [sys.executable, str(TOOL)]
        binding = ["--root", str(self.root), "--expected-commit", self.sha]
        plan = self.base / "plan.json"
        subprocess.run(common + ["plan", *binding, "--shards", "2", "--output", str(plan)], check=True, env=env, capture_output=True)
        results = []
        for index in range(2):
            result = self.base / f"result-{index}.json"
            subprocess.run(common + ["run", *binding, "--plan", str(plan), "--shard", str(index),
                                     "--run-id", "cli-run", "--attempt", "1", "--output", str(result)],
                           check=True, env=env, capture_output=True)
            results.append(str(result))
        verify = common + ["verify", *binding, "--plan", str(plan), "--run-id", "cli-run", "--attempt", "1", "--results"]
        completed = subprocess.run(verify + results, check=True, env=env, capture_output=True, text=True)
        self.assertEqual(json.loads(completed.stdout)["tests"], 6)
        missing = subprocess.run(verify + results[:1], env=env, capture_output=True, text=True)
        self.assertEqual(missing.returncode, 1)

    def test_development_partition_cuts_only_safe_named_blocks_and_binds_receipts(self):
        for suffix in ("d", "e"):
            self.write_module(suffix, "import unittest\nclass Cases(unittest.TestCase):\n    def test_one(self): pass\n")
        self.commit()
        profile = ci.DEVELOPMENT_PARTITION
        names = tuple(f"{self.prefix}_{suffix}" for suffix in ("b", "c", "e"))
        with patch.object(ci, "DEVELOPMENT_CUT_MODULES", names):
            count = self.plan(4)
            plan, _ = ci.make_plan(self.root, self.sha, 4, profile)
            self.assertNotIn("partition_profile", count)
            self.assertEqual(plan["partition_profile"], {"requested": profile, "applied": profile})
            self.assertEqual(plan["test_ids"], count["test_ids"])
            self.assertEqual([i for s in plan["shards"] for i in s["test_ids"]], count["test_ids"])
            self.assertEqual([len(s["test_ids"]) for s in plan["shards"]], [3, 2, 2, 1])
            with patch("sys.stderr", new_callable=io.StringIO):
                results = [ci.run_shard(self.root, self.sha, plan, i, "run-123", 2, partition_profile=profile)
                           for i in range(4)]
            self.assertEqual(ci.verify_results(self.root, self.sha, plan, results, "run-123", 2, profile)["tests"], 8)
            with self.assertRaises(ci.QualificationError):
                ci.run_shard(self.root, self.sha, plan, 0, "run-123", 2)
            with self.assertRaises(ci.QualificationError):
                self.verify(plan, results)
            with self.assertRaises(ci.QualificationError):
                ci.verify_results(self.root, self.sha, count, results, "run-123", 2, profile)
            for replacement in ("count", "foreign_profile"):
                stale = deepcopy(plan)
                stale["partition_profile"]["applied"] = replacement
                stale["inventory_digest"] = ci._digest({k: v for k, v in stale.items() if k != "inventory_digest"})
                with self.subTest(layout=replacement), self.assertRaises(ci.QualificationError):
                    ci.validate_plan(self.root, self.sha, stale, profile)
            with self.assertRaisesRegex(ci.QualificationError, "requires four"):
                ci.make_plan(self.root, self.sha, 3, profile)

    def test_development_partition_falls_back_for_missing_or_coalesced_cut(self):
        for suffix in ("d", "e"):
            self.write_module(suffix, "import unittest\nclass Cases(unittest.TestCase):\n    def test_one(self): pass\n")
        self.write_module("between", f"from {self.prefix}_a import Cases as Imported\n")
        self.commit()
        profile = ci.DEVELOPMENT_PARTITION
        count = self.plan(4)
        for middle in ("b", "missing"):
            names = tuple(f"{self.prefix}_{suffix}" for suffix in (middle, "c", "e"))
            with self.subTest(unsafe_boundary=middle), patch.object(ci, "DEVELOPMENT_CUT_MODULES", names):
                plan, _ = ci.make_plan(self.root, self.sha, 4, profile)
                self.assertEqual(plan["partition_profile"], {"requested": profile, "applied": "count"})
                self.assertEqual(plan["shards"], count["shards"])
                self.assertEqual(plan["test_ids"], count["test_ids"])
                self.assertGreater(len(plan["test_ids"]), len(set(plan["test_ids"])))
                ci.validate_plan(self.root, self.sha, plan, profile)

    def test_duplicate_json_keys_and_nonfinite_values_rejected(self):
        path = self.base / "bad.json"
        for body in ('{"shard": 0, "shard": 1}', '{"count": NaN}', '{"count": Infinity}'):
            path.write_text(body)
            with self.subTest(body=body), self.assertRaises(ci.QualificationError):
                ci._read(path)


if __name__ == "__main__":
    unittest.main()
