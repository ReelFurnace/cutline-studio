#!/usr/bin/env python3
"""Offline unittest shard-qualification candidate, NOT an installed CI gate.

CLI (all artifact paths MUST be outside the clean checkout):
  python tools/v3_ci_inventory.py plan --root . --expected-commit "$GITHUB_SHA" \
      --shards 4 --output /tmp/plan.json
  python tools/v3_ci_inventory.py run --root . --expected-commit "$GITHUB_SHA" \
      --plan /tmp/plan.json --shard 0 --run-id "$GITHUB_RUN_ID" \
      --attempt "$GITHUB_RUN_ATTEMPT" --output /tmp/result-0.json
  # Run every shard index, then validate their complete execution union:
  python tools/v3_ci_inventory.py verify --root . --expected-commit "$GITHUB_SHA" \
      --plan /tmp/plan.json --run-id "$GITHUB_RUN_ID" \
      --attempt "$GITHUB_RUN_ATTEMPT" --results /tmp/result-*.json

Discovery exactly uses unittest's tests/test*.py policy, without running test
bodies. Import/load_tests hooks are executable trusted repository code. Run only
in an authorized isolated offline environment. All required test cases must pass;
skips, expected failures, unexpected successes, errors and missing executions
fail qualification. A genuinely intentional skip needs separately reviewed exact
case/event applicability evidence before any policy extension; none is inferred
here. Shards are contiguous slices of the original discovery sequence. Module
first-to-last occurrence intervals are coalesced into unsplittable blocks, so
A,B,A cannot become A,A,B or lose its second module setup. Imported tests may
legitimately repeat IDs: preserve their order and exact multiplicities. Refuse
requests for more shards than safe nonempty blocks; never reorder for balance.

Source/runner/inventory/run-attempt binding detects accidental stale or mixed
artifacts, not forged evidence. A trusted workflow still has to require all job
outcomes (including canceled/skipped jobs), retain artifacts, and preserve media,
frontend, image and architecture gates. No workflow is changed by this tool.
"""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import unittest


class QualificationError(ValueError):
    pass


def _require(condition, message):
    if not condition:
        raise QualificationError(message)


def _digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def _read(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            _require(key not in result, "Duplicate JSON key")
            result[key] = value
        return result
    return json.loads(Path(path).read_text(), object_pairs_hook=unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(QualificationError("Nonfinite JSON")))


def _git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def source_identity(root, expected_commit):
    root = Path(root).resolve()
    _require(re.fullmatch(r"[a-f0-9]{40}", expected_commit) is not None, "Expected commit must be an exact SHA")
    _require(Path(_git(root, "rev-parse", "--show-toplevel")).resolve() == root, "Root must be the checkout root")
    commit = _git(root, "rev-parse", "HEAD")
    _require(commit == expected_commit, "Wrong source commit")
    _require(not _git(root, "status", "--porcelain", "--untracked-files=all"), "Dirty source checkout")
    return {"commit": commit, "tree": _git(root, "rev-parse", "HEAD^{tree}"),
            "python": sys.version, "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}


def discover(root):
    root = Path(root).resolve()
    start = root / "tests"
    _require(start.is_dir(), "Missing tests directory")
    sys.path.insert(0, str(root))
    loader = unittest.TestLoader()
    suite = loader.discover(str(start), pattern="test*.py", top_level_dir=str(start))
    _require(not loader.errors, "Unittest discovery/import failure")
    cases = []

    def flatten(node):
        if isinstance(node, unittest.TestSuite):
            _require(type(node) is unittest.TestSuite, "Custom suite semantics require separate qualification")
            for child in node:
                flatten(child)
        else:
            _require(isinstance(node, unittest.TestCase), "Unsupported discovered test")
            module = type(node).__module__
            loaded = sys.modules.get(module)
            path = Path(getattr(loaded, "__file__", "")).resolve()
            _require(path.is_relative_to(start), "Test module outside discovered source")
            _require(type(node.id()) is str and node.id().startswith(module + "."), "Unstable test identity")
            cases.append(node)
    flatten(suite)
    _require(cases, "Empty unittest inventory")
    return cases


DEVELOPMENT_PARTITION = "development_media_v1"
# The cut before each defining module is allowed only at the start of an
# entire fixture block. Calibrated on two earlier green four-shard runs;
# another green run and the cap failure were held out. No timing enters CI.
DEVELOPMENT_CUT_MODULES = (
    "test_v3_long_silent_duration_edges",
    "test_v3_private_narrated_handoff",
    "test_v3_runtime",
)


def _partition(cases, shards, profile):
    _require(profile in ("count", DEVELOPMENT_PARTITION), "Unknown inventory partition profile")
    _require(profile == "count" or type(shards) is int and shards == 4, "Development partition requires four shards")
    # Any repeated module locks its entire first-to-last interval. Extending the
    # interval while scanning coalesces overlaps transitively (A,B,A,C,B).
    last = {type(case).__module__: i for i, case in enumerate(cases)}
    blocks = []
    start = 0
    while start < len(cases):
        end = last[type(cases[start]).__module__]
        cursor = start
        while cursor <= end:
            end = max(end, last[type(cases[cursor]).__module__])
            cursor += 1
        blocks.append((start, end + 1))
        start = end + 1
    _require(type(shards) is int and 1 <= shards <= len(blocks),
             "Requested safe nonempty shard count is impossible")
    def group(index, start, end):
        chosen = cases[start:end]
        return {"index": index,
                "modules": sorted({type(case).__module__ for case in chosen}),
                "test_ids": [case.id() for case in chosen]}

    if profile == DEVELOPMENT_PARTITION:
        # Each defining module can begin at most one coalesced fixture block.
        starts = {type(cases[start]).__module__: start for start, _ in blocks}
        cuts = [0, *(starts.get(module, -1) for module in DEVELOPMENT_CUT_MODULES), len(cases)]
        if all(left < right for left, right in zip(cuts, cuts[1:])):
            return ([group(index, left, right) for index, (left, right) in enumerate(zip(cuts, cuts[1:]))],
                    DEVELOPMENT_PARTITION)

    groups = []
    for index in range(shards):
        remaining_shards = shards - index
        remaining_count = blocks[-1][1] - blocks[0][0]
        # Choose only a prefix of whole safe blocks, reserving >=1 block for
        # every later shard. Integer distance makes tie-breaking deterministic.
        take = min(range(1, len(blocks) - remaining_shards + 2),
                   key=lambda n: (abs((blocks[n-1][1] - blocks[0][0]) * remaining_shards
                                      - remaining_count), n))
        groups.append(group(index, blocks[0][0], blocks[take-1][1]))
        blocks = blocks[take:]
    return groups, "count"


def partition(cases, shards):
    """Legacy count-based partition, including staging/default use."""
    return _partition(cases, shards, "count")[0]


def make_plan(root, expected_commit, shards, partition_profile="count"):
    source = source_identity(root, expected_commit)
    cases = discover(root)
    groups, applied = _partition(cases, shards, partition_profile)
    body = {"schema": 1, "source": source,
            "discovery": {"start": "tests", "pattern": "test*.py", "top_level": "tests"},
            "shards": groups, "test_ids": [case.id() for case in cases]}
    if partition_profile != "count":
        body["partition_profile"] = {"requested": partition_profile, "applied": applied}
    # Import hooks must not silently change the checkout after its fingerprint.
    _require(source_identity(root, expected_commit) == source, "Source changed during discovery")
    return {**body, "inventory_digest": _digest(body)}, cases


def validate_plan(root, expected_commit, plan, partition_profile="count"):
    _require(type(plan) is dict and type(plan.get("shards")) is list, "Malformed inventory")
    fresh, cases = make_plan(root, expected_commit, len(plan["shards"]), partition_profile)
    _require(_digest(plan) == _digest(fresh), "Stale, incomplete or modified inventory")
    return cases



class DiagnosticTiming:
    """Best-effort observation only; never consulted by qualification."""
    def __init__(self, binding, shard, start, chosen, assigned_ids):
        self.binding = {**binding, "shard": shard, "occurrence_start": start,
                        "assigned_test_ids": list(assigned_ids),
                        "defining_modules": [type(case).__module__ for case in chosen]}
        self.events = []
        self.origin = None
        self.active = None
        self.next_occurrence = start
        self.failed = False

    def record(self, event, test_id=None):
        try:
            if self.failed:
                return
            now = time.perf_counter_ns()
            if self.origin is None:
                self.origin = now
            elapsed = now - self.origin
            if elapsed < 0 or (self.events and elapsed < self.events[-1]["elapsed_ns"]):
                raise ValueError("Nonmonotonic diagnostic clock")
            item = {"event": event, "elapsed_ns": elapsed}
            if event == "test_start":
                if self.active is not None:
                    raise ValueError("Overlapping diagnostic occurrence")
                self.active = {"occurrence": self.next_occurrence, "test_id": test_id}
                self.next_occurrence += 1
            if event in ("test_start", "test_stop"):
                if self.active is None:
                    raise ValueError("Missing diagnostic occurrence")
                item.update(self.active)
            self.events.append(item)
            if event == "test_stop":
                self.active = None
        except Exception:
            # Diagnostic failure must not interrupt unittest or its result.
            self.failed = True

    def write(self, path, runner_returned):
        try:
            intervals = []
            for left, right in zip(self.events, self.events[1:]):
                inside = left["event"] == "test_start" and right["event"] == "test_stop"
                item = {"kind": "test_callback_span" if inside else "outside_test_callbacks",
                        "start_ns": left["elapsed_ns"], "end_ns": right["elapsed_ns"],
                        "duration_ns": right["elapsed_ns"] - left["elapsed_ns"]}
                if inside:
                    item.update({key: left[key] for key in ("occurrence", "test_id")})
                intervals.append(item)
            starts = [event["test_id"] for event in self.events if event["event"] == "test_start"]
            stops = [event["test_id"] for event in self.events if event["event"] == "test_stop"]
            complete = (not self.failed and runner_returned and self.active is None
                        and starts == stops == self.binding["assigned_test_ids"]
                        and bool(self.events) and self.events[0]["event"] == "suite_start"
                        and self.events[-1]["event"] == "suite_end")
            report = {**self.binding, "schema": "cutline.ci-timing.v1",
                      "diagnostic_only": True, "qualifies_acceptance": False,
                      "status": "complete" if complete else "incomplete",
                      "clock": "perf_counter_ns", "runner_returned": runner_returned,
                      "measurement_error": self.failed, "events": self.events,
                      "intervals": intervals,
                      "test_callback_ns": sum(i["duration_ns"] for i in intervals if i["kind"] == "test_callback_span"),
                      "outside_test_callbacks_ns": sum(i["duration_ns"] for i in intervals if i["kind"] == "outside_test_callbacks")}
            # Never overwrite results, the plan, prior evidence, or a symlink.
            with Path(path).open("x", encoding="utf-8") as stream:
                stream.write(json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n")
        except Exception:
            try:
                print("CI timing diagnostics unavailable; qualification result unchanged", file=sys.stderr)
            except Exception:
                pass


class EvidenceResult(unittest.TextTestResult):
    def __init__(self, *args, timing=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.timing = timing
        self.started_ids = []
        self.passed_ids = []

    def startTest(self, test):
        self.started_ids.append(test.id())
        super().startTest(test)
        if self.timing is not None:
            self.timing.record("test_start", self.started_ids[-1])

    def stopTest(self, test):
        super().stopTest(test)
        if self.timing is not None:
            self.timing.record("test_stop")

    def addSuccess(self, test):
        self.passed_ids.append(test.id())
        super().addSuccess(test)


def _binding(plan, run_id, attempt):
    _require(type(run_id) is str and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", run_id), "Invalid run ID")
    _require(type(attempt) is int and attempt >= 1, "Invalid run attempt")
    return {"schema": 1, "source": plan["source"], "inventory_digest": plan["inventory_digest"],
            "run_id": run_id, "attempt": attempt}


def run_shard(root, expected_commit, plan, index, run_id, attempt, timing_output=None, partition_profile="count"):
    if timing_output is not None:
        _require(not Path(timing_output).resolve().is_relative_to(Path(root).resolve()), "Timing output must be outside checkout")
    cases = validate_plan(root, expected_commit, plan, partition_profile)
    binding = _binding(plan, run_id, attempt)
    _require(type(index) is int and 0 <= index < len(plan["shards"]), "Unknown shard")
    shard = plan["shards"][index]
    # The verified partition is contiguous. Slice by occurrence position, never
    # regroup by ID/module: repeated A,B,A fixture transitions are meaningful.
    start = sum(len(previous["test_ids"]) for previous in plan["shards"][:index])
    chosen = cases[start:start + len(shard["test_ids"])]
    _require([case.id() for case in chosen] == shard["test_ids"], "Changed discovery occurrence order")
    timing = DiagnosticTiming(binding, index, start, chosen, shard["test_ids"]) if timing_output is not None else None
    def result_factory(*args, **kwargs):
        return EvidenceResult(*args, timing=timing, **kwargs)
    runner_returned = False
    if timing is not None:
        timing.record("suite_start")
    try:
        result = unittest.TextTestRunner(verbosity=1, resultclass=result_factory).run(unittest.TestSuite(chosen))
        runner_returned = True
    finally:
        if timing is not None:
            timing.record("suite_end")
            timing.write(timing_output, runner_returned)
    problems = {key: len(getattr(result, key)) for key in
                ("failures", "errors", "skipped", "expectedFailures", "unexpectedSuccesses")}
    source_ok = source_identity(root, expected_commit) == plan["source"]
    complete = (result.started_ids == shard["test_ids"]
                and result.passed_ids == shard["test_ids"]
                and result.testsRun == len(shard["test_ids"]))
    return {**binding, "shard": index, "modules": shard["modules"],
            "status": "passed" if source_ok and complete and not any(problems.values()) else "failed",
            "tests_run": result.testsRun, "started_ids": result.started_ids,
            "passed_ids": result.passed_ids, "problems": problems}


def verify_results(root, expected_commit, plan, results, run_id, attempt, partition_profile="count"):
    validate_plan(root, expected_commit, plan, partition_profile)
    binding = _binding(plan, run_id, attempt)
    _require(len(results) == len(plan["shards"]), "Missing or duplicate shard result")
    seen, union, ordered = set(), Counter(), {}
    for result in results:
        _require(type(result) is dict, "Malformed shard result")
        keys = set(binding) | {"shard", "modules", "status", "tests_run", "started_ids", "passed_ids", "problems"}
        _require(set(result) == keys, "Incomplete or unexpected result fields")
        _require(_digest({k: result[k] for k in binding}) == _digest(binding), "Stale or wrong-source/run result")
        index = result["shard"]
        _require(type(index) is int and 0 <= index < len(plan["shards"]) and index not in seen,
                 "Duplicate or unknown shard result")
        seen.add(index)
        shard = plan["shards"][index]
        _require(result["modules"] == shard["modules"], "Wrong module partition")
        _require(result["status"] == "passed", "Shard failed, skipped, canceled or incomplete")
        problems = result["problems"]
        _require(type(problems) is dict and set(problems) ==
                 {"failures", "errors", "skipped", "expectedFailures", "unexpectedSuccesses"}, "Missing failure evidence")
        _require(all(type(count) is int and count == 0 for count in problems.values()), "Nonpassing test evidence")
        _require(type(result["tests_run"]) is int and result["tests_run"] == len(shard["test_ids"]), "Wrong executed count")
        for key in ("started_ids", "passed_ids"):
            ids = result[key]
            _require(type(ids) is list and all(type(x) is str for x in ids), "Malformed executed test IDs")
            _require(Counter(ids) == Counter(shard["test_ids"]), "Missing, duplicate or extra test execution")
            _require(ids == shard["test_ids"], "Changed execution occurrence order")
        union.update(result["started_ids"])
        ordered[index] = result["started_ids"]
    _require(union == Counter(plan["test_ids"]), "Incomplete full execution union")
    _require([test for index in sorted(ordered) for test in ordered[index]] == plan["test_ids"],
             "Changed full discovery occurrence order")
    return {"status": "passed", "tests": sum(union.values()), "shards": len(seen), **binding}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("plan", "run", "verify"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--shards", type=int)
    parser.add_argument("--partition-profile", choices=("count", DEVELOPMENT_PARTITION), default="count")
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--shard", type=int)
    parser.add_argument("--run-id")
    parser.add_argument("--attempt", type=int)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--timing-output", type=Path, help="Optional non-qualifying run diagnostics outside checkout")
    parser.add_argument("--results", nargs="+", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.output:
            _require(not args.output.resolve().is_relative_to(args.root.resolve()), "Output must be outside checkout")
        if args.timing_output is not None:
            _require(args.command == "run", "Timing output is only supported for run")
            _require(not args.timing_output.resolve().is_relative_to(args.root.resolve()), "Timing output must be outside checkout")
            _require(all(args.timing_output.resolve() != path.resolve() for path in (args.plan, args.output) if path is not None), "Timing output must not alias plan or result")
        if args.command == "plan":
            _require(args.output is not None, "Plan needs --output")
            value, _ = make_plan(args.root, args.expected_commit, args.shards, args.partition_profile)
            if args.partition_profile != "count":
                print("CI partition profile: " + json.dumps(value["partition_profile"], sort_keys=True), file=sys.stderr)
        else:
            _require(args.plan is not None, "Missing --plan")
            plan = _read(args.plan)
            if args.command == "run":
                _require(args.output is not None, "Run needs --output")
                value = run_shard(args.root, args.expected_commit, plan, args.shard, args.run_id, args.attempt,
                                  args.timing_output, args.partition_profile)
            else:
                _require(bool(args.results), "Missing --results")
                value = verify_results(args.root, args.expected_commit, plan,
                                       [_read(path) for path in args.results], args.run_id, args.attempt, args.partition_profile)
        if args.output:
            args.output.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n")
        else:
            print(json.dumps(value, sort_keys=True))
        return 1 if value.get("status") == "failed" else 0
    except (QualificationError, OSError, ValueError, TypeError, KeyError, subprocess.CalledProcessError) as error:
        print(f"CI qualification failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
