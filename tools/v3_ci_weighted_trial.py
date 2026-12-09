#!/usr/bin/env python3
"""Draft-only weighted shadow runner. Never a replacement for required CI gates."""
import argparse
from contextlib import contextmanager
from functools import lru_cache
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

_spec = importlib.util.spec_from_file_location("weighted_baseline_inventory", Path(__file__).with_name("v3_ci_inventory.py"))
ci = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci)
_CANONICAL_MAKE_PLAN = ci.make_plan
PROFILE_SHA256 = "54d1f16d24effa47b4cff8d4dc50c13df7d981f4529d49a10e3ea666de91eeea"
BASE_COMMIT = "d21faa878dea931dd8b8c6addc43e9ce8f93a918"
BASE_TREE = "2bcb6b10d553e6a56ae03bfe6e7b29fba5d3b2e9"
ALLOWED_CHANGES = frozenset({
    ".github/workflows/verify.yml",
    "tools/v3_ci_weighted_trial.py",
    "tools/ci151-timing-profile.json",
    "tools/tests/test_ci151_weighted_trial.py",
    "docs/ci151-weighted-trial.md",
})
POLICY = "full-gap-to-both-adjacent-safe-blocks-v1"


def safe_blocks(modules):
    """Same indivisible first-to-last module intervals as the canonical runner."""
    ci._require(bool(modules), "Empty module inventory")
    last = {module: i for i, module in enumerate(modules)}
    blocks = []
    start = 0
    while start < len(modules):
        end = last[modules[start]]
        cursor = start
        while cursor <= end:
            end = max(end, last[modules[cursor]])
            cursor += 1
        blocks.append((start, end + 1))
        start = end + 1
    return blocks


def minimax(weights, shards):
    """Deterministic contiguous minimax; equal optima choose earliest cut vector."""
    ci._require(type(shards) is int and 1 <= shards <= len(weights), "Impossible safe shard count")
    ci._require(all(type(w) is int and w >= 0 for w in weights), "Invalid block weight")
    prefix = [0]
    for weight in weights:
        prefix.append(prefix[-1] + weight)
    table = {(0, 0): 0}
    for count in range(1, shards + 1):
        for end in range(count, len(weights) + 1):
            table[count, end] = min(
                max(table[count-1, begin], prefix[end] - prefix[begin])
                for begin in range(count-1, end) if (count-1, begin) in table)
    maximum = table[shards, len(weights)]

    @lru_cache(None)
    def feasible(begin, remaining):
        if remaining == 0:
            return begin == len(weights)
        return any(prefix[end] - prefix[begin] <= maximum and feasible(end, remaining-1)
                   for end in range(begin+1, len(weights)-remaining+2))

    cuts, begin = [], 0
    for remaining in range(shards, 0, -1):
        end = next(end for end in range(begin+1, len(weights)-remaining+2)
                   if prefix[end] - prefix[begin] <= maximum and feasible(end, remaining-1))
        cuts.append(end)
        begin = end
    return maximum, tuple(cuts)


def load_profile():
    path = Path(__file__).with_name("ci151-timing-profile.json")
    ci._require(hashlib.sha256(path.read_bytes()).hexdigest() == PROFILE_SHA256,
                "Profile bytes differ from reviewed pinned evidence")
    value = ci._read(path)
    ci._require(value["schema"] == "cutline.ci-weighted-profile.v1", "Wrong profile schema")
    ci._require(value["baseline"]["source"]["commit"] == BASE_COMMIT
                and value["baseline"]["source"]["tree"] == BASE_TREE, "Wrong profile origin")
    ci._require(value["allocation_policy"] == POLICY, "Wrong allocation policy")
    return value


def compatible_source(root, expected_commit, profile):
    source = ci.source_identity(root, expected_commit)
    ci._require(source["runner_sha256"] == profile["baseline"]["source"]["runner_sha256"],
                "Canonical helper changed; new timing evidence required")
    ci._require(source["python"] == profile["baseline"]["source"]["python"],
                "Python runtime changed; fresh timing evidence required")
    # The permission boundary is code-defined, not a CLI argument or profile assertion.
    raw = subprocess.check_output(["git", "-C", str(root), "ls-tree", "-rz", "--full-tree", "HEAD"])
    observed = {}
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        header, path_bytes = entry.split(b"\t", 1)
        mode, kind, blob = header.decode("ascii").split()
        path = path_bytes.decode("utf-8")
        ci._require(kind == "blob" and mode in ("100644", "100755"), "Unsupported source tree entry")
        if path not in ALLOWED_CHANGES:
            observed[path] = [mode, blob]
    ci._require(observed == profile["source_blobs"],
                "Application/tests/helper/source changed outside narrow trial paths; fresh profile required")
    return source


def weighted_partition(cases, shards, profile):
    ids = [case.id() for case in cases]
    modules = [type(case).__module__ for case in cases]
    ci._require(ids == profile["test_ids"] and modules == profile["defining_modules"],
                "Changed ordered discovery inventory; no stale-weight fallback")
    blocks = safe_blocks(modules)
    ci._require([[a, b] for a, b in blocks] == [[b["start"], b["end"]] for b in profile["blocks"]],
                "Changed fixture-safe blocks")
    _, cuts = minimax([b["weight_ns"] for b in profile["blocks"]], shards)
    groups = []
    begin_block = 0
    for index, end_block in enumerate(cuts):
        start, end = blocks[begin_block][0], blocks[end_block - 1][1]
        groups.append({"index": index, "modules": sorted(set(modules[start:end])), "test_ids": ids[start:end]})
        begin_block = end_block
    return groups


@contextmanager
def weighting(profile):
    """Experiment-local planner selection; canonical source and qualifier untouched."""
    old_plan, old_partition = ci.make_plan, ci.partition

    def plan(root, expected_commit, shards):
        compatible_source(root, expected_commit, profile)
        value, cases = _CANONICAL_MAKE_PLAN(root, expected_commit, shards)
        body = {key: val for key, val in value.items() if key != "inventory_digest"}
        body["experiment"] = {
            "name": "ci151-weighted-contiguous-shadow-v1",
            "profile_digest": ci._digest(profile),
            "baseline_commit": profile["baseline"]["source"]["commit"],
            "allocation_policy": POLICY,
            "trial_runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        }
        return {**body, "inventory_digest": ci._digest(body)}, cases

    try:
        ci.partition = lambda cases, shards: weighted_partition(cases, shards, profile)
        ci.make_plan = plan
        yield
    finally:
        ci.make_plan, ci.partition = old_plan, old_partition


def prediction(profile, shards):
    maximum, cuts = minimax([b["weight_ns"] for b in profile["blocks"]], shards)
    groups = []
    begin = 0
    for index, end in enumerate(cuts):
        selected = profile["blocks"][begin:end]
        start_case, end_case = selected[0]["start"], selected[-1]["end"]
        groups.append({"shard": index, "first_module": profile["defining_modules"][start_case],
                       "last_module": profile["defining_modules"][end_case-1],
                       "tests": end_case - start_case, "safe_blocks": end - begin,
                       "predicted_weight_ns": sum(b["weight_ns"] for b in selected)})
        begin = end
    return {"diagnostic_only": True, "hosted_speedup_verified": False,
            "policy": POLICY, "predicted_maximum_ns": maximum, "groups": groups}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "run", "verify", "predict"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--shards", type=int, default=4)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--shard", type=int)
    parser.add_argument("--run-id")
    parser.add_argument("--attempt", type=int)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--timing-output", type=Path)
    parser.add_argument("--results", nargs="+", type=Path)
    args = parser.parse_args(argv)
    try:
        profile = load_profile()
        # No --allow-stale, --ignore-path, --profile or count fallback escape hatch.
        compatible_source(args.root, args.expected_commit, profile)
        if args.command == "predict":
            # Discover and validate current source before printing old measured weights.
            with weighting(profile):
                ci.make_plan(args.root, args.expected_commit, args.shards)
            value = prediction(profile, args.shards)
            print(json.dumps(value, sort_keys=True))
            return 0
        forwarded = [args.command, "--root", str(args.root), "--expected-commit", args.expected_commit]
        for option in ("shards", "plan", "shard", "run_id", "attempt", "output", "timing_output"):
            val = getattr(args, option)
            if val is not None:
                forwarded += ["--" + option.replace("_", "-"), str(val)]
        if args.results:
            forwarded += ["--results", *map(str, args.results)]
        with weighting(profile):
            # Existing CLI exit handling, one TestSuite traversal and exact result
            # qualification are delegated unchanged to the canonical helper.
            return ci.main(forwarded)
    except (ci.QualificationError, OSError, ValueError, TypeError, KeyError, subprocess.CalledProcessError) as error:
        print(f"Weighted trial refused: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
