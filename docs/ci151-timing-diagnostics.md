# CI #151 diagnostic timing candidate

## Scope
This isolated follow-up builds on the published #159 helper
SHA256 `df1054dd58110d53abe7d583d73fc2d64ab619b8841b9a9c34e53ef8a87fba3c`
and the reviewed branch-case/cancellation workflow
SHA256 `d78a2edcb277a01814476d7c6a7fd05ca5ba813944633a2e091c4cf8a67da6ce`.
It records evidence only. No timing-based partitioning, new acceptance rule,
required-check replacement, remote mutation, provider request or deployment.

## Observation without fixture changes
The existing single ordinary `unittest.TestSuite(chosen)` traversal is retained.
There are no per-module suites, reordered cases or extra execution passes.
The same EvidenceResult collects the same started/passed occurrences and outcomes.
Optional timing observes suite boundaries and standard result startTest/stopTest
callbacks using `time.perf_counter_ns()`; it does not patch unittest private
fixture internals. Partition, make_plan, validate_plan and verify_results are
AST-identical to the published helper.

`--timing-output "$RUNNER_TEMP/timing-$SHARD.json"` creates a separate exclusive
file outside checkout. It cannot alias the plan/result, overwrite an existing
file, or write through an existing symlink. Qualification result JSON and its
strict schema are unchanged.

## Telemetry and honest timing interpretation
Timing schema `cutline.ci-timing.v1` retains source commit/tree/Python/helper
digest, inventory digest, run ID, attempt, shard, global occurrence start,
assigned IDs and defining modules. Repeated IDs remain distinguished by occurrence
index, so A/B/A module fixtures remain observable without regrouping.

Events and intervals separate:
- `test_callback_span`: startTest through stopTest, including ordinary per-test
  setUp/body/tearDown/cleanups and callback overhead.
- `outside_test_callbacks`: initial/inter-test/final gaps, including module/class
  fixtures, runner output and observation overhead.

The second category is deliberately NOT called exact fixture time. Do not assign
a boundary gap entirely to one module, or call these exact per-module benchmarks.
Incomplete execution/clock failure is marked incomplete. A complete timing report
means complete observation, NOT passing tests or qualified acceptance. Profile
only alongside the matching passing authoritative result and source evidence.

The observer uses ordinary exception containment for clock/serialization/file
failures; it does not catch cancellation via KeyboardInterrupt/SystemExit.
Unittest failures/errors/skips/expectedFailures/unexpectedSuccesses keep their
original rejected qualification status and CLI exit code. Missing/unwritable
telemetry cannot turn them green.

## Artifact separation
The workflow sends optional timing to a distinct
`ci151-timing-RUN-ATTEMPT-SHA-SHARD` artifact. This diagnostic upload alone is
best-effort (`continue-on-error: true`, missing-file warning, excludes workflow
cancellation). Existing result uploads still fail on missing files; their names,
strict aggregate downloads, source/inventory checks and pass criteria are unchanged.
The aggregate never downloads or reads timing. All legacy workflow bytes remain
an exact unchanged prefix. Branch-case/cancellation safeguards are retained.

## Local verification executed
- 34 focused offline tests passed: the original 20 helper tests unchanged plus
  14 timing tests. Command:
  `PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -v`
  in the isolated candidate.
- Added coverage: exact result/partition equality; interval accounting; actual
  module/class fixture separation; run/source/occurrence binding; A/B/A parity;
  repeated occurrence identity; fixture failure; clock failure/reversal; write
  failure with unittest failure/error/skip/expectedFailure/unexpectedSuccess;
  failed CLI exit preservation; no overwrite; path/alias rejection; timing cannot
  substitute for acceptance.
- actionlint 1.7.7 passed; shellcheck unavailable.
- 54 existing executable aggregate/artifact scenarios and 36 exact-branch cases
  passed. Static assertions limit best-effort handling to the new timing upload,
  confirm no aggregate timing consumption, preserve legacy bytes and confirm the
  four qualification/planning functions remain AST-identical.
- No full application suite, hosted timing run, measured overhead or runtime
  improvement has been verified for this candidate. Needs independent review.

## Combining safely
Apply the previously frozen branch/cancel patch first, if not already present.
Then apply `ci151-timing-only.patch` to the exact matching helper/workflow bases.
It changes only tools/v3_ci_inventory.py, adds tests/test_v3_ci_timing.py,
changes the shadow shard command/upload, and adds this document.
Do not replace concurrent files wholesale. The original helper tests are included
in the isolated folder for verification but are unchanged and absent from patch.
After integration, commit all candidate files together and generate a fresh plan
on that new merge-test SHA; the helper digest correctly invalidates older plans.
Keep legacy required gates and reviewed pass criteria intact. No timing weights
or balancing cuts are proposed by this implementation.
