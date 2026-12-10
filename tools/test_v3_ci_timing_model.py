"""Explicit offline diagnostics tests; not part of required CI discovery."""
from copy import deepcopy
from itertools import combinations
import json
from pathlib import Path
import platform
import tempfile
import unittest

import v3_ci_timing_model as model

SOURCE = {"commit": "a" * 40, "tree": "b" * 40, "python": platform.python_version(),
          "runner_sha256": "c" * 64}


def case(module):
    def test(self):
        pass
    return type("Case", (unittest.TestCase,), {"__module__": module, "test": test})("test")


def dump(directory, filename, data):
    (directory / filename).write_text(json.dumps(data), encoding="utf-8")


class CIModelTests(unittest.TestCase):
    def setUp(self):
        path = tempfile.TemporaryDirectory()
        self.addCleanup(path.cleanup)
        self.root = Path(path.name)
        # Repeated occurrences and overlapping module intervals; A,B,A,C,B
        # must stay in one fixture-safe block.
        self.cases = [case(m) for m in "ABACBDEFGH"]
        plan = {"schema": 1, "source": SOURCE, "discovery": model.DISCOVERY,
                "test_ids": [x.id() for x in self.cases],
                "shards": model.canonical.partition(self.cases, 4)}
        plan["inventory_digest"] = model.canonical._digest(plan)
        artifacts = {}
        for i, filename in enumerate(sorted(model.FILES), 10):
            kind, *shard = filename.removesuffix(".json").split("-")
            artifacts[filename] = {"id": i, "name": "-".join(
                ["ci", kind, "123", "1", SOURCE["commit"], *shard])}
        self.receipt = {"run_id": "123", "attempt": 1, "checkout_sha": SOURCE["commit"],
                        "profile": model.PROFILE,
                        "overall": {"id": 123, "run_attempt": 1, "event": "push",
                                    "head_branch": "development", "head_sha": SOURCE["commit"],
                                    "workflow_id": model.WORKFLOW_ID, "path": model.WORKFLOW_PATH,
                                    "status": "completed", "conclusion": "success"},
                        "jobs": {name: {"id": i, "run_id": 123, "run_attempt": 1,
                                       "head_sha": SOURCE["commit"], "status": "completed",
                                       "conclusion": "success"}
                                 for i, name in enumerate(sorted(model.REQUIRED_JOBS), 1)},
                        "artifacts": artifacts}
        dump(self.root, "receipt.json", self.receipt)
        dump(self.root, "inventory.json", plan)
        start = 0
        binding = model.canonical._binding(plan, "123", 1)
        for i, shard in enumerate(plan["shards"]):
            ids = shard["test_ids"]
            dump(self.root, f"result-{i}.json",
                 {**binding, "shard": i, "modules": shard["modules"], "status": "passed",
                  "tests_run": len(ids), "started_ids": ids, "passed_ids": ids,
                  "problems": model.PROBLEMS})
            timing = model.canonical.DiagnosticTiming(
                binding, i, start, self.cases[start:start + len(ids)], ids)
            elapsed = 0
            timing.events = [{"event": "suite_start", "elapsed_ns": elapsed}]
            for j, test in enumerate(ids, start):
                for edge, delta in [("start", 2), ("stop", 5 + j)]:
                    elapsed += delta
                    timing.events.append({"event": "test_" + edge, "elapsed_ns": elapsed,
                                          "occurrence": j, "test_id": test})
            timing.events.append({"event": "suite_end", "elapsed_ns": elapsed + 3})
            timing.write(self.root / f"timing-{i}.json", True)
            start += len(ids)

    def load(self):
        return model.load_observation(self.root, SOURCE, self.cases)

    def changed(self, filename, mutate):
        doc = model.canonical._read(self.root / filename)
        old = deepcopy(doc)
        mutate(doc)
        dump(self.root, filename, doc)
        self.addCleanup(dump, self.root, filename, old)

    def test_baseline_exact_and_fixture_affinity(self):
        obs, _, _ = self.load()
        legal = model.legal_ends(self.cases)
        self.assertEqual(legal, [0, 5, 6, 7, 8, 9, 10])
        self.assertEqual(obs.cost_function()(0, 5), obs.spans[0])
        selected = model.minimax(legal, obs.cost_function())
        self.assertEqual([i for a, b in zip(selected, selected[1:]) for i in range(a, b)],
                         list(range(len(self.cases))))
        def objective(ends):
            return max(obs.cost_function()(a, b) for a, b in zip(ends, ends[1:]))
        optimum = min(objective((0, *cuts, len(self.cases)))
                      for cuts in combinations(legal[1:-1], 3))
        self.assertEqual(objective(selected), optimum)
        self.assertEqual(selected, model.minimax(legal, obs.cost_function()))

    def test_old_split_preserved_and_new_split_charged_twice(self):
        # Canonical split after first case: separate observed sides 7+3.
        # Proposed split after second case charges the unknown gap of 6 twice.
        obs = model.build_model([10, 20, 30], [2, 3, 6, 0], [0, 7, 6, 4],
                                [19, 63], [0, 1, 3])
        cost = obs.cost_function()
        self.assertEqual((cost(0, 1), cost(1, 3)), (19, 63))
        self.assertEqual((cost(0, 2), cost(2, 3)), (38 + 10, 40))
        self.assertEqual(cost(0, 3), 82)

    def test_refuse_stale_tree_or_runner(self):
        for key in ("tree", "runner_sha256", "python"):
            with self.subTest(key=key):
                if key == "python":
                    self.changed("inventory.json", lambda d: d["source"].update(python="0.0.0"))
                    with self.assertRaisesRegex(ValueError, "Stale tree"):
                        self.load()
                else:
                    with self.assertRaisesRegex(ValueError, "Stale tree"):
                        model.load_observation(self.root, {**SOURCE, key: "wrong"}, self.cases)

    def test_refuse_malformed_elapsed(self):
        self.changed("timing-0.json", lambda d: d["events"][2].update(elapsed_ns=-1))
        with self.assertRaisesRegex(ValueError, "Nonmonotonic"):
            self.load()

    def test_refuse_inconsistent_interval_and_total(self):
        self.changed("timing-0.json", lambda d: d["intervals"][0].update(duration_ns=99))
        with self.assertRaisesRegex(ValueError, "does not reconcile"):
            self.load()

    def test_refuse_missing_suite_end(self):
        self.changed("timing-0.json", lambda d: d["events"].pop())
        with self.assertRaisesRegex(ValueError, "Missing callbacks"):
            self.load()

    def test_refuse_nonzero_suite_origin(self):
        self.changed("timing-0.json", lambda d: d["events"][0].update(elapsed_ns=1))
        with self.assertRaisesRegex(ValueError, "Invalid suite boundary"):
            self.load()

    def test_refuse_wrong_callback_even_when_ids_repeat(self):
        self.changed("timing-0.json", lambda d: d["events"][1].update(occurrence=2))
        with self.assertRaisesRegex(ValueError, "callback order or occurrence"):
            self.load()

    def test_refuse_non_green_receipt(self):
        self.changed("receipt.json", lambda d: d["jobs"]["offline"].update(conclusion="skipped"))
        with self.assertRaisesRegex(ValueError, "not green"):
            self.load()

    def test_refuse_failed_frontend_when_offline_green(self):
        self.changed("receipt.json", lambda d: d["jobs"]["frontend"].update(conclusion="failure"))
        with self.assertRaisesRegex(ValueError, "not green.*frontend"):
            self.load()

    def test_refuse_missing_overall_conclusion(self):
        self.changed("receipt.json", lambda d: d["overall"].pop("conclusion"))
        with self.assertRaisesRegex(ValueError, "Overall workflow attempt is not green"):
            self.load()

    def test_refuse_overall_wrong_event(self):
        self.changed("receipt.json", lambda d: d["overall"].update(event="workflow_dispatch"))
        with self.assertRaisesRegex(ValueError, "Wrong overall workflow"):
            self.load()

    def test_refuse_overall_stale_attempt(self):
        self.changed("receipt.json", lambda d: d["overall"].update(run_attempt=2))
        with self.assertRaisesRegex(ValueError, "Wrong overall workflow"):
            self.load()

    def test_refuse_wrong_job_attempt(self):
        self.changed("receipt.json", lambda d: d["jobs"]["frontend"].update(run_attempt=2))
        with self.assertRaisesRegex(ValueError, "not green.*frontend"):
            self.load()

    def test_refuse_wrong_artifact_checkout(self):
        self.changed("receipt.json", lambda d: d["artifacts"]["inventory.json"].update(
            name="ci-inventory-123-1-" + ("f" * 40)))
        with self.assertRaisesRegex(ValueError, "Wrong artifact"):
            self.load()

    def test_accept_pr_head_distinct_from_merge_checkout(self):
        def switch(d):
            head = "f" * 40
            d["overall"].update(event="pull_request", head_branch="topic", head_sha=head)
            for job in d["jobs"].values():
                job.update(head_sha=head)
        self.changed("receipt.json", switch)
        self.load()

    def test_refuse_stale_attempt(self):
        self.changed("timing-0.json", lambda d: d.update(attempt=2))
        with self.assertRaisesRegex(ValueError, "Stale, mixed"):
            self.load()

    def test_refuse_silent_case_loss_in_passing_result(self):
        self.changed("result-0.json", lambda d: d["passed_ids"].pop())
        with self.assertRaisesRegex(ValueError, "Authoritative ordered"):
            self.load()

    def test_refuse_compare_same_run_or_mixed_runtime(self):
        data = self.load()
        with self.assertRaisesRegex(ValueError, "independent and comparable"):
            model.compare(data, data, self.cases)
        with self.assertRaisesRegex(ValueError, "independent and comparable"):
            model.compare(data, (data[0], "124", data[2] + " changed"), self.cases)

    def test_refuse_baseline_accumulation_mismatch(self):
        obs = model.build_model([2], [1, 0], [0, 1], [100], [0, 1])
        with self.assertRaisesRegex(ValueError, "does not reconstruct"):
            obs.cost_function()
