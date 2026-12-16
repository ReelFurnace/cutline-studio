#!/usr/bin/env python3
"""Compare passive CI timings in two already-green runs, never configure CI.

Each bundle directory contains GitHub's inventory.json, result-{0..3}.json,
timing-{0..3}.json, and a local receipt.json with checkout_sha, run_id, attempt,
profile, overall (workflow-attempt metadata), artifacts (filename -> GitHub
artifact id and name), and jobs (job name -> exact-attempt REST job metadata).
Gather receipts from the trusted GitHub run/attempt, not from timing artifacts. This tool detects
mismatched evidence, not forgery of a receipt. Run against an isolated clean
checkout of the evidence tree; unittest discovery imports trusted code only.
"""
import argparse
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path
import platform
import re
import subprocess

import v3_ci_inventory as canonical

PROFILE = "Verify/development/ubuntu-24.04"
WORKFLOW_PATH = ".github/workflows/verify.yml"
WORKFLOW_ID = 443273921
N = 4
DISCOVERY = {"start": "tests", "pattern": "test*.py", "top_level": "tests"}
PROBLEMS = dict.fromkeys(("failures", "errors", "skipped", "expectedFailures",
                         "unexpectedSuccesses"), 0)
REQUIRED_JOBS = {"frontend", "offline", *(f"dev_shards ({i})" for i in range(N))}
FILES = {"inventory.json", *(f"{kind}-{i}.json"
          for kind in ("result", "timing") for i in range(N))}
require = canonical._require


def parse_timing(timing, binding, index, start, ids, modules):
    expected = {**binding, "schema": "cutline.ci-timing.v1", "shard": index,
                "occurrence_start": start, "assigned_test_ids": ids,
                "defining_modules": modules, "diagnostic_only": True,
                "qualifies_acceptance": False, "status": "complete",
                "clock": "perf_counter_ns", "runner_returned": True,
                "measurement_error": False}
    require(isinstance(timing, dict) and set(timing) == set(expected) | {
        "events", "intervals", "test_callback_ns", "outside_test_callbacks_ns"},
        "Unexpected timing fields")
    require(canonical._digest({k: timing[k] for k in expected}) == canonical._digest(expected),
            "Stale, mixed or incomplete timing artifact")
    events = timing["events"]
    expected_events = [{"event": "suite_start"}]
    for offset, test_id in enumerate(ids, start):
        for event in ("test_start", "test_stop"):
            expected_events.append({"event": event, "occurrence": offset, "test_id": test_id})
    expected_events.append({"event": "suite_end"})
    require(isinstance(events, list) and len(events) == len(expected_events), "Missing callbacks")
    elapsed = []
    for event, specification in zip(events, expected_events):
        require(isinstance(event, dict) and set(event) == set(specification) | {"elapsed_ns"}
                and canonical._digest({k: event[k] for k in specification}) ==
                canonical._digest(specification), "Wrong callback order or occurrence")
        value = event["elapsed_ns"]
        require(type(value) is int and value >= (elapsed[-1] if elapsed else 0),
                "Nonmonotonic or invalid duration")
        elapsed.append(value)
    require(elapsed[0] == 0 and elapsed[-1] > 0, "Invalid suite boundary")
    gaps = []
    callbacks = []
    intervals = []
    for i, (left, right) in enumerate(zip(elapsed, elapsed[1:])):
        inside = bool(i % 2)
        duration = right - left
        interval = {"kind": "test_callback_span" if inside else "outside_test_callbacks",
                    "start_ns": left, "end_ns": right, "duration_ns": duration}
        if inside:
            interval.update({key: events[i][key] for key in ("occurrence", "test_id")})
        (callbacks if inside else gaps).append(duration)
        intervals.append(interval)
    require(canonical._digest(timing["intervals"]) == canonical._digest(intervals)
            and type(timing["test_callback_ns"]) is int
            and type(timing["outside_test_callbacks_ns"]) is int
            and timing["test_callback_ns"] == sum(callbacks)
            and timing["outside_test_callbacks_ns"] == sum(gaps)
            and sum(callbacks) + sum(gaps) == elapsed[-1], "Duration evidence does not reconcile")
    return callbacks, gaps, elapsed[-1]


def validate_receipt(receipt, commit):
    require(re.fullmatch(r"[a-f0-9]{40}", commit) is not None,
            "Artifact checkout must be an exact SHA")
    require(set(receipt) == {"run_id", "attempt", "checkout_sha", "profile", "overall",
                             "jobs", "artifacts"}
            and receipt["checkout_sha"] == commit and receipt["profile"] == PROFILE,
            "Stale receipt or unsupported runner profile")
    run_id, attempt = receipt["run_id"], receipt["attempt"]
    require(type(run_id) is str and re.fullmatch(r"[1-9][0-9]*", run_id)
            and type(attempt) is int and attempt >= 1, "Invalid run or attempt identity")
    overall = receipt["overall"]
    require(isinstance(overall, dict) and overall.get("status") == "completed"
            and overall.get("conclusion") == "success", "Overall workflow attempt is not green")
    require(type(overall.get("id")) is int and str(overall["id"]) == run_id
            and type(overall.get("run_attempt")) is int and overall["run_attempt"] == attempt
            and overall.get("workflow_id") == WORKFLOW_ID
            and overall.get("path") == WORKFLOW_PATH
            and overall.get("event") in {"pull_request", "push"},
            "Wrong overall workflow, event, run or attempt")
    head_sha = overall.get("head_sha")
    require(isinstance(head_sha, str) and re.fullmatch(r"[a-f0-9]{40}", head_sha),
            "Invalid overall head SHA")
    # GitHub's PR head is not the checkout merge commit; for a push they match.
    if overall["event"] == "push":
        require(overall.get("head_branch") == "development" and head_sha == commit,
                "Push did not run the exact development source")
    jobs, artifacts = receipt["jobs"], receipt["artifacts"]
    require(set(jobs) == REQUIRED_JOBS and set(artifacts) == FILES,
            "Missing job/artifact receipt")
    artifact_ids = set()
    for filename, artifact in artifacts.items():
        kind, *shard = filename.removesuffix(".json").split("-")
        expected_name = "-".join(["ci", kind, run_id, str(attempt), commit, *shard])
        artifact_id = artifact.get("id")
        require(type(artifact_id) is int and artifact_id > 0 and artifact_id not in artifact_ids
                and artifact.get("name") == expected_name, "Wrong artifact ID, source or attempt")
        artifact_ids.add(artifact_id)
    job_ids = set()
    for name, job in jobs.items():
        job_id = job.get("id")
        require(type(job_id) is int and job_id > 0 and job_id not in job_ids
                and type(job.get("run_id")) is int and str(job["run_id"]) == run_id
                and type(job.get("run_attempt")) is int and job["run_attempt"] == attempt
                and job.get("head_sha") == head_sha
                and job.get("status") == "completed" and job.get("conclusion") == "success",
                f"Required job receipt is not green for this exact run, attempt and source: {name}")
        job_ids.add(job_id)


def load_observation(directory, checkout_source, cases):
    receipt = canonical._read(directory / "receipt.json")
    plan = canonical._read(directory / "inventory.json")
    source = plan["source"]
    validate_receipt(receipt, source["commit"])
    require(set(source) == set(checkout_source)
            and source["tree"] == checkout_source["tree"]
            and source["runner_sha256"] == checkout_source["runner_sha256"]
            and source["python"].split(maxsplit=1)[0] == platform.python_version(),
            "Stale tree, runner, or Python version")
    ids = [case.id() for case in cases]
    modules = [type(case).__module__ for case in cases]
    shards = canonical.partition(cases, N)
    body = {"schema": 1, "source": source, "discovery": DISCOVERY,
            "shards": shards, "test_ids": ids}
    require(canonical._digest(plan) == canonical._digest(
        {**body, "inventory_digest": canonical._digest(body)}),
        "Inventory disagrees with independent canonical discovery or digest")
    binding = canonical._binding(plan, receipt["run_id"], receipt["attempt"])
    callbacks, spans, ends = [], [], [0]
    leading = [0] * (len(ids) + 1)
    trailing = [0] * (len(ids) + 1)
    for i, shard in enumerate(shards):
        assigned = shard["test_ids"]
        start, end = ends[-1], ends[-1] + len(assigned)
        actual = canonical._read(directory / f"result-{i}.json")
        expected = {**binding, "shard": i, "modules": shard["modules"],
                    "status": "passed", "tests_run": len(assigned),
                    "started_ids": assigned, "passed_ids": assigned, "problems": PROBLEMS}
        require(canonical._digest(actual) == canonical._digest(expected),
                "Authoritative ordered passing result does not match")
        timing = canonical._read(directory / f"timing-{i}.json")
        own, gaps, span = parse_timing(timing, binding, i, start, assigned, modules[start:end])
        callbacks.extend(own)
        spans.append(span)
        ends.append(end)
        leading[start] = gaps[0]
        trailing[end] = gaps[-1]
        for j in range(start + 1, end):
            # Unknown attribution: charge both sides at a newly proposed cut.
            leading[j] = trailing[j] = gaps[j - start]
    # A new internal adjacency is represented once, an actual old boundary
    # represents separate measured teardown and setup-side gaps.
    observation = build_model(callbacks, leading, trailing, spans, ends)
    return observation, receipt["run_id"], source["python"]


def build_model(callbacks, leading, trailing, spans, ends):
    end_set = set(ends)
    internal = [0] * len(leading)
    for i in range(1, len(callbacks)):
        internal[i] = leading[i] + trailing[i] if i in end_set else leading[i]
    return SegmentModel(tuple(callbacks), tuple(leading), tuple(trailing),
                        tuple(spans), tuple(ends), tuple(internal))


@dataclass(frozen=True)
class SegmentModel:
    callbacks: tuple
    leading: tuple
    trailing: tuple
    spans: tuple
    baseline: tuple
    internal: tuple

    def cost_function(self):
        # Prefix covers callbacks and gaps before each callback. Drop the gap
        # just before the segment, and add its two boundary-side costs.
        prefix = list(accumulate((c + g for c, g in zip(self.callbacks, self.internal)),
                                 initial=0))
        def cost(first, end):
            require(0 <= first < end <= len(self.callbacks), "Invalid segment")
            return (prefix[end] - prefix[first] - self.internal[first]
                    + self.leading[first] + self.trailing[end])
        require(tuple(cost(a, b) for a, b in zip(self.baseline, self.baseline[1:])) ==
                self.spans, "Baseline model does not reconstruct actual suite spans")
        return cost


def legal_ends(cases):
    modules = [type(case).__module__ for case in cases]
    last = {module: i for i, module in enumerate(modules)}
    boundary = -1
    ends = [0]
    for i, module in enumerate(modules):
        boundary = max(boundary, last[module])
        if i == boundary:
            ends.append(i + 1)
    return ends


def minimax(ends, score, shards=N):
    require(len(ends) >= shards + 1, "Not enough fixture-safe blocks")
    previous = {0: (0, (0,))}
    for used in range(1, shards + 1):
        current = {}
        for end in ends[used:len(ends) - (shards - used)]:
            current[end] = min((max(peak, score(first, end)), (*path, end))
                               for first, (peak, path) in previous.items() if first < end)
        previous = current
    return previous[ends[-1]][1]


def compare(training, heldout, cases):
    fitted, fit_run, fit_runtime = training
    hold, hold_run, hold_runtime = heldout
    require(fit_run != hold_run and fit_runtime == hold_runtime
            and fitted.baseline == hold.baseline, "Profiles are not independent and comparable")
    ends = legal_ends(cases)
    require(set(fitted.baseline).issubset(ends), "Canonical baseline splits fixture affinity")
    selected = minimax(ends, fitted.cost_function())
    require(len(selected) == N + 1 and selected[0] == 0 and selected[-1] == len(cases)
            and list(selected) == sorted(set(selected)) and set(selected).issubset(ends),
            "Proposed slices cannot preserve every original ordered occurrence")
    # Actual held-out CI used the canonical assignment, never the proposal.
    score = hold.cost_function()
    prediction = max(score(a, b) for a, b in zip(selected, selected[1:]))
    return fit_run, hold_run, prediction, max(hold.spans)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Independent clean evidence checkout")
    parser.add_argument("--expected-commit", required=True, help="Exact SHA of the local checkout")
    parser.add_argument("bundles", type=Path, nargs=2)
    args = parser.parse_args(argv)
    try:
        source = canonical.source_identity(args.root, args.expected_commit)
        cases = canonical.discover(args.root)
        require(canonical.source_identity(args.root, args.expected_commit) == source,
                "Source changed during discovery")
        observed = [load_observation(d, source, cases) for d in args.bundles]
        results = [compare(*observed, cases), compare(*reversed(observed), cases)]
    except (ValueError, TypeError, KeyError, AttributeError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"Timing comparison refused: {exc}\n")
    for fit, hold, estimate, baseline in results:
        print(f"Training run {fit}, held-out run {hold}: conservative modeled peak "
              f"{estimate / 1e9:.3f}s; observed canonical peak {baseline / 1e9:.3f}s "
              f"({len(cases)} ordered occurrences). Not a measured CI speedup.")


if __name__ == "__main__":
    main()
