# Normal-development CI cutover: isolated count-shard candidate

## Decision boundary
This is a separate local candidate, not a change to draft #159, development,
staging, branch protection or a deployed gate. It deliberately uses the existing
canonical full-discovery count partition, NOT the exact-source timing profile.

Performance evidence is mixed, not a promise:
- First shadow trial 48281604525: count candidate and legacy both finished after
  about 12m55s. No latency improvement was demonstrated.
- Completed trial 48296192274 attempt 1, exact merge-test d28941fb/tree64bbd2d:
  common run start 11:54:49Z; weighted finished 12:01:33Z (6m44), count
  12:06:26Z (11m37), legacy 12:12:31Z (17m42), final parity 12:12:42Z.
  All 873 weighted occurrences qualified. This proves this exact trial, not
  normal-development required-check acceptance or reliable future timing.
A single later completion time is not reliable speedup evidence. This count layout
is the smallest reviewed fallback option for normal operation; root should choose
only after complete parity and independent cutover review.

## Proposed activation and final result
Unchanged workflow name, push/pull_request triggers and read-only contents scope.
An unconditional, checkout-free ci_route computes exact-case routing:
- Any ordinary PR targeting development, regardless of head branch/draft/fork,
  uses development shards.
- Push to refs/heads/development uses development shards.
- All other events/branches use the existing monolithic commands.

No #159/branch-name experiment restriction and no timing-profile compatibility
requirement can stall ordinary development CI.

The stable job/check ID offline becomes a bounded, status-only final result:
- Job-level always(), not an applicability condition that could make it skip.
- Explicit cancellation rejection before and after status verification.
- No checkout, artifact download, network operation or expensive work.
- Exact dependency set/status checks, including expected skips for inapplicable
  jobs; missing, failed, cancelled or unexpected skipped/successful jobs fail.
- Successful stage receipts must match current SHA, run ID and run attempt.
- Route is independently recomputed rather than trusting its output alone.

Force-cancelled/incomplete workflow execution is not passing acceptance evidence.
Branch protection is currently not enforced by this draft; configure/verify the
stable check separately if desired. A skipped internal job is never sufficient.

## Development path and preserved coverage
ci_route → dev_inventory → four dev_shards → dev_inventory_verify, with real
dev_evidence and dev_image running independently after routing; offline waits for
every applicable gate.
- Every original Python/JS syntax check retained.
- Canonical unittest discovery and exact ordered occurrences/multiplicities,
  fixture-safe first-to-last module intervals and fresh source verification.
- Four nonempty contiguous count partitions, fail-fast false, max-parallel four.
- Real media prerequisites installed and checked on each test runner.
- Actual Create recovery and retained export generation/verification.
- Compose + image build and the same network-disabled, read-only, capability-
  dropped, no-new-privileges media preflight.
- Strict current-run/attempt/SHA artifacts, exact layout and canonical verification.
- No continue-on-error, optional authoritative result, skip allowance or paid call.

The canonical helper remains byte-identical to qualified a4723194… and handles
fresh discovery on every new source. Added tests are not filtered against an old
873-test list. Currently four safe blocks must be possible; an impossible safe
partition/import/custom-suite error fails visibly rather than dropping cases.

## Other branches/staging fallback
offline_monolithic carries the former offline runner, 20-minute bound and all
steps/commands/conditions byte-for-byte in structured comparison. Only its new
internal job ID, routing dependency/condition and successful-context receipt
metadata are added.
staging_image_arm64 retains its exact original condition, runner, timeout and
commands; receipt metadata is added. Staging PRs/pushes require both monolithic
success and ARM success at final offline. The #159 temporary 30-minute exception
is absent.

This is not permission to optimize or shard staging, production or other branches.
Their exact-source qualification remains separate.

## Artifacts and rerun policy
Development inventory/results/evidence names include run ID, attempt and SHA;
downloads remain scoped to the current workflow run. Evidence format, retained
held cases and verification commands do not change. Development evidence name is
now offline-evidence-RUN-ATTEMPT-SHA so full reruns do not collide.
The fallback keeps its existing offline-evidence-SHA name unchanged.

A complete new development attempt can pass after rerunning ALL jobs, with fresh
receipts and artifacts. Partial reruns cannot silently combine old successes:
final offline rejects any required stage receipt from a prior attempt.
Hosted proof of rerun-all and artifact semantics is still required. The untouched
fallback's legacy artifact behavior must not be claimed improved by this change.
A read-only source check found no in-repo artifact-name reader: verify.yml owns
the upload; deploy.yml gates on successful exact-SHA workflow conclusion and
does not fetch named artifacts; v3_candidate_evidence.py verifies the extracted
index/source. The docs require SHA association, which the new name preserves.
External/manual consumers and GitHub settings remain unverified; note the new
name for operators. No evidence format/acceptance relaxation is intended.

## Local verification executed
- actionlint 1.7.7 passed (shellcheck unavailable).
- 34 unchanged helper fixture tests passed.
- 463 executable local cases passed: ordinary development/fallback routing,
  final applicability/status checks, wrong/missing/extra dependencies, stale
  source/run/attempt receipts, fresh full-attempt versus mixed-attempt outcomes,
  cancellation failure commands, and invalid artifact layouts.
- Structured equality verifies original monolithic runner/timeout/steps and the
  native ARM job, apart from explicit routing/receipt metadata.
- No application full suite, new hosted workflow, real cancellation scheduler
  behavior, or deployed/required-check switch has been executed for this candidate.

## Smallest realistic qualification matrix for a separate final PR
Before any approval:
1. Exact final-PR merge-test targeting development: all four shards, actual media/
   recovery/image and one final offline success. Include a new ordinary test in
   controlled source or a test fixture proving fresh discovery beyond the old
   inventory; no timing profile required.
2. Same-source development PR full rerun-all: fresh attempt artifacts/receipts
   succeed. Controlled partial rerun/stale result must fail final offline.
3. Ordinary feature push (normally emitted alongside that PR): monolithic fallback
   remains complete and final offline succeeds; no development jobs accidentally run.
4. Staging-target exact-source PR: monolithic fallback plus real native ARM must
   both pass. Local route tests are not a replacement for this architecture proof.
5. Controlled development failure/cancellation probes: one failing shard, absent/
   corrupt/stale result, and cancelled dependency/workflow cannot produce a green
   offline. Local guards cover the matrix; actual hosted cancellation and context
   visibility must be observed before relying on the final check.
6. Check the GitHub UI/API exposes exactly the intended final offline context and
   any release workflow waits for it. Re-read branch protection instead of assuming
   it exists.

After explicitly approved merge only: verify the actual development-push event and
final offline on the merge SHA before staging promotion. A pre-merge feature push
does not prove development-push routing. Actual staging push likewise remains a
post-approval gate, not something to perform just to qualify this draft.

Rebase/recompose against current target workflows before review: any newly merged
frontend/WSGI/release checks must be preserved, not overwritten by this older
baseline draft. No publishing/merging is authorized by these instructions.

## Follow-up design: non-authoritative hints with deterministic fallback (not code)
A later scoped evaluation may improve scheduling without reinstating the draft
profile's exact-source failure mode:
1. Canonical source validation and complete discovery always happen first.
   Recompute safe fixture blocks from current ordered occurrences.
2. Load optional versioned timing hints only for scheduling. Record provenance,
   schema, nonnegative bounded integer weights and the test/block/source/runtime
   signatures used to decide freshness. Never take cut indexes from an old plan.
3. Start conservatively: missing/malformed/unsupported/stale signatures or any
   changed inventory/source/runtime selects the full count partition, with an
   explicit deterministic fallback reason in the plan. No exception from optional
   hint loading should block an otherwise valid canonical suite. Do NOT catch or
   downgrade canonical discovery/source/test failures.
4. Matching hints select deterministic contiguous minimax over current safe
   blocks; all cases/order/fixtures remain unchanged. The fresh plan includes mode,
   hint digest/signatures or fallback reason, so every runner recomputes the same
   decision and the canonical verifier still binds the full result.
5. Avoid wall-clock expiry that changes between jobs. Use immutable event/source
   inputs for freshness decisions. Source drift must produce count fallback,
   not stale-plan acceptance and not ordinary-CI outage.
6. Collect optional timing during existing executions, never rerun tests or buy
   providers just for weights. Compare fallback frequency, worst shard latency,
   fixture overhead and total compute. Evaluate finer block-local historical reuse
   only in a separate experiment; stale weights may affect performance but must
   never authorize acceptance.

Qualification must cover missing/corrupt profiles, app/test/runtime drift, added/
removed/repeated IDs, A/B/A intervals, impossible safe cuts and modified hints
between plan/run. Both weighting and fallback must execute the same complete
canonical inventory. No hint or predicted time may rescue a failed, skipped,
cancelled or incomplete test result.

### Reading timings from ordinary development checks

Normal development push and PR checks use ordered **count**, not runtime-weighted, shards.
Each existing shard execution also asks the runner for its optional diagnostic trace. It does
not run tests twice. In the workflow run's Artifacts, find
`ci-timing-<run>-<attempt>-<sha>-<shard>`; each has a single JSON file and expires after
three days. The separate `ci-result-*` artifacts remain the only shard results that qualify.
Only use a trace after verifying that the matching authoritative shard result passed. A
“complete” diagnostic means callbacks closed, not that tests passed. A missing or incomplete
trace, failed upload, failed test or cancelled run never substitutes for a passing result.

Use the artifact matching the run, attempt and source you are reviewing. Compare several
completed runs. Rank `test_callback_span` intervals by `duration_ns`; check
`outside_test_callbacks_ns` separately so class/module setup isn't attributed to an
individual test. These are elapsed times, not CPU usage or runner queue time. For example,
after extracting one diagnostic locally:

```sh
jq -e 'select(.diagnostic_only == true and .qualifies_acceptance == false and .status == "complete")
  | {shard, outside_callbacks_seconds: (.outside_test_callbacks_ns / 1e9),
     slowest: ([.intervals[] | select(.kind == "test_callback_span")]
               | sort_by(.duration_ns) | reverse | .[:10]
               | map({test: .test_id, seconds: (.duration_ns / 1e9)}))}' timing-3.json
```

The trace contains versioned source/run identifiers, Python version, discovered test/module
identifiers, occurrence indexes and relative clock measurements. Don't place secrets or
customer data in test identifiers. No environment dump, runner logs, test payloads, provider
receipts or application files are included. The optional upload targets one exact file in
the runner temporary directory, after authoritative result upload. The best-effort upload has
a one-minute step limit within the existing 20-minute job deadline; it does not extend that
deadline. No job reads a timing
artifact to select tests, decide success, deploy or promote.
