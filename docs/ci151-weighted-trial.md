# #151 weighted contiguous shadow trial (draft, not a required gate)

## Exact evidence and limitations
Input run: 48285849243, attempt 1. Merge-test source:
`d21faa878dea931dd8b8c6addc43e9ce8f93a918`, tree
`2bcb6b10d553e6a56ae03bfe6e7b29fba5d3b2e9`.
Canonical helper SHA256: a472319468a0a9360857322c72e1028be43b2a49472384debc5c35fe1b4c2a72.
Inventory digest: 1b41ebfe4ced247f5299095a626a3f0076c3112d045aae5171a3c5ee4f2f2da3.

Timing artifact IDs: 16273503578, 16273712427, 16273778136, 16275800060.
Plan artifact: 16272514852.
Matching authoritative result artifacts: 16273862442, 16274106453,
16273877822, 16274856520. All nine downloaded ZIP hashes match GitHub's
artifact metadata. Independent checks verified exact schemas, source/run/attempt,
plan digest, completed timings, all 873 ordered test occurrences and all four
passing authoritative results. Timing is not a substitute for those results.
Raw inputs and qualification script remain in the isolated investigation bundle.

Measured suite callback + outside-callback totals (seconds):
- Shard 0: 25.914 + 0.006 = 25.919 (215 tests).
- Shard 1: 93.547 + 0.430 = 93.977 (215 tests).
- Shard 2: 64.569 + 57.101 = 121.670 (206 tests).
- Shard 3: 338.842 + 162.277 = 501.119 (237 tests).

Largest test callback: 78.705 seconds, occurrence 809,
`test_v3_timing_revisions.MeasuredTimingTests.test_real_worker_exports_below_and_above_four_shots_and_floor_exceedance`.
Largest outside-callback gap: 46.565 seconds between occurrences 570/571,
the final manifest test and first media test. Total outside-callback time was
219.814 seconds. It includes module/class fixtures and runner/observer overhead;
these measurements do not isolate fixture functions.

## Conservative allocation and deterministic solver
Keep all 79 first-to-last module intervals indivisible, coalescing overlaps such
as A/B/A/C/B. Keep original occurrence order and multiplicities.
- Test callback time belongs to its containing safe block.
- A gap inside a block belongs to that block.
- A gap across two safe blocks is charged IN FULL to BOTH adjacent blocks.
- Initial/final shard gaps belong to their adjacent edge block.

Double-charging ambiguous boundaries intentionally avoids assuming which side
owns setup/teardown cost. It is conservative allocation of observed cost, not a
guaranteed upper bound on a future machine. It increases total modeled weight
from 742.686 seconds observed to 951.736 seconds. Runner queue/package setup and
new aggregation overhead are not included; new partitioning may change cache
effects, contention, fixture overhead and timing.

The solver minimizes the maximum integer-nanosecond sum over four nonempty
contiguous groups. Equal optima select the lexicographically earliest cut vector.
There are no hard-coded cut indexes or test-name exceptions. Current replay:
- 571 tests / 54 safe blocks: 214.754 modeled seconds.
- 167 tests / 8 safe blocks: 250.896 modeled seconds.
- 60 tests / 6 safe blocks: 247.356 modeled seconds.
- 75 tests / 11 safe blocks: 238.731 modeled seconds.

These are predictions from one older run, NOT measured weighted shards, a hosted
speedup, or a promise of four-minute CI.

The existing offline job is preserved as a process gate; this draft does not
claim that branch protection currently enforces it.

## Source/profile compatibility is enforced, not asserted by the caller
Bundled profile SHA256:
54d1f16d24effa47b4cff8d4dc50c13df7d981f4529d49a10e3ea666de91eeea.
The tool pins that byte hash, source commit/tree and allocation policy.
It rejects wrong helper/Python runtime, dirty/wrong checkout, any changed ordered
test IDs/defining modules/safe blocks and all changed tracked file modes/blobs,
except these five code-defined trial-only paths:
- .github/workflows/verify.yml
- tools/v3_ci_weighted_trial.py
- tools/ci151-timing-profile.json
- tools/tests/test_ci151_weighted_trial.py
- docs/ci151-weighted-trial.md

No caller-supplied profile path, ignore list, stale-profile override or count
fallback exists. App, canonical tests and canonical helper must match the actual
pinned source snapshot. New tests under tests/ therefore fail closed; they are
not silently assigned old weights. Timing mechanics tests live under tools/tests
and are explicitly run by ci151_plan IN ADDITION to every existing canonical
test and gate. No original test is removed or bypassed.

## Opaque qualification remains canonical
The canonical helper file is unchanged. A process-local context selects only its
planner/partition implementation; ordinary run_shard, one TestSuite traversal,
EvidenceResult, result schema, return codes and verify_results are unchanged.
The new plan's digest includes explicit experiment/profile/trial-runner identity.
Fresh recomputation still rejects tampered/stale plans. The unmodified ordinary
runner intentionally refuses the weighted plan: weighted artifacts cannot be
substituted into the current required or count-shadow gate.

The trial CLI exposes plan/run/verify/predict, binding all execution to clean
current commit/tree/run/attempt. All outputs stay outside checkout:
```sh
python tools/v3_ci_weighted_trial.py plan --root . --expected-commit "$GITHUB_SHA" --shards 4 --output "$RUNNER_TEMP/weighted-plan.json"
python tools/v3_ci_weighted_trial.py run --root . --expected-commit "$GITHUB_SHA" --plan "$RUNNER_TEMP/weighted-plan.json" --shard 0 --run-id "$GITHUB_RUN_ID" --attempt "$GITHUB_RUN_ATTEMPT" --output "$RUNNER_TEMP/weighted-result-0.json" --timing-output "$RUNNER_TEMP/weighted-timing-0.json"
# Execute indices 1, 2, 3 as separate complete shards too.
python tools/v3_ci_weighted_trial.py verify --root . --expected-commit "$GITHUB_SHA" --plan "$RUNNER_TEMP/weighted-plan.json" --run-id "$GITHUB_RUN_ID" --attempt "$GITHUB_RUN_ATTEMPT" --results "$RUNNER_TEMP"/weighted-result-*.json
```
## Hosted composition: isolated draft, not yet published
This composition adds four jobs gated to same-repository draft PR #159 into
development, plus exact repository/head/base shell guards:
- ci151_weighted_plan: depends on existing ci151_plan, so its additional targeted
  tests, syntax and media prerequisites must already succeed. It revalidates
  actual source/profile/runtime and uploads a separately named weighted plan.
- ci151_weighted_shards: four full fixture-safe slices, fail-fast false,
  max-parallel 4; canonical execution/qualification and real media preflight.
  Authoritative result uploads fail on missing files. Timing uploads alone are
  optional, distinct and non-qualifying.
- ci151_weighted_candidate: independent timing completion point. Status-first
  rejection before checkout/download; requires weighted plan, all weighted
  shards and same-run existing real media/recovery + image jobs. It validates
  strict artifact layout and invokes the unchanged opaque qualifier through the
  trial tool. It never reads timing as acceptance evidence.
- ci151_weighted_parity: requires legacy offline, existing count-shadow parity,
  weighted candidate and ARM skipped as expected for this development-only
  experiment. It cannot turn legacy/count-shadow failure green.

Artifacts use distinct ci151-weighted-plan/shard/timing prefixes containing
current run ID, attempt and merge-test SHA; downloads use this run only. Plans,
results and timing stay outside checkout. All attempts other than 1 are refused;
start a fresh workflow event rather than reusing prior-attempt successes.
Cancellation excludes further aggregate checkout/download work and supplies no
qualification proof. Never interpret a skipped experiment check as acceptance.
Ordinary dependency failures still reach and fail the status guards.

### Narrow temporary legacy parity window
The offline job keeps its ID, runner and every actual command/condition.
Only its timeout differs: 30 minutes for pull_request, repository ID 1486099011,
PR number 159, draft=true, same repository for head/base, and development base;
20 minutes otherwise. Numeric PR/repository identity prevents another PR from
receiving the extension through case-insensitive GitHub string comparisons.
This is a longer bounded chance to finish all existing checks, not permission
to skip any. The extension does not itself qualify the experiment.
GitHub expression comparisons are case-insensitive; all new jobs separately
require exact repository/head/base strings before work.

This is the only authorized change to the old offline job, so the original
workflow is NO LONGER an exact byte prefix. Its commands/check context and native
staging ARM job remain unchanged. The extension must be removed before
generalized rollout or retargeting this experiment. Retargeting staging makes
the new weighted jobs inapplicable and restores the 20-minute legacy timeout;
ordinary staging media/ARM checks remain as before.

This hosted draft runs another full 873-test pass alongside legacy and count
shadow; total CI compute and queue contention can increase. It is a bounded
qualification experiment, not a cost-saving claim. No automatic cutover, branch
protection change, merge, release, provider call or deployment is included.
\n## Local verification and falsifiable hosted plan
The pinned baseline tree was reconstructed byte/mode-exact in an isolated copy;
all nonallowlisted trial blobs still match it. Real discovery confirmed exactly
873 ordered occurrences and proposed counts 571/167/60/75. Synthetic local Git
ancestry is labeled as such, not claimed to be the remote commit. Local Clang
Python differs from hosted GCC Python, and the actual source/runtime fence
correctly refused qualification. This was discovery/replay, not test execution.

Hosted composition locally passed actionlint 1.7.7 and 145 positive/negative
scope, timeout, exact-case branch, dependency and artifact guard scenarios.
Every original job is structurally identical except the explicit offline timeout;
all actual original commands and staging ARM settings remain exact. These are
local syntax/guard tests, not hosted cancellation or runner behavior proof.

14 targeted tests passed, including exhaustive brute-force comparison of minimax
for many small cases/ties, A/B/A fixture lifecycle and second-activation failure,
source/profile/runtime/inventory rejection, synthetic CLI plan/run/verify,
unchanged opaque failure qualification and explicit rejection by the ordinary
qualifier. actionlint passed. No real-provider calls or full application suite
were executed for this draft.

For hosted qualification:
1. Independently review this profile/tool/test addition against the pinned tree.
2. Keep legacy offline, current count-shadow and all applicable media/recovery,
   image and native ARM checks. Run targeted tools tests before weighted planning.
3. Use a fresh full attempt on one exact new merge-test SHA, distinct
   weighted-plan/result/timing artifacts, all four shards and strict aggregate.
   Never mix old profile result artifacts into new execution results.
4. Require exactly 873 matching occurrences and unchanged fixture-safe blocks.
   Changed application/tests/runtime requires new diagnostic evidence, not an
   override. Reject any incomplete/failed/cancelled/stale shard.
5. Compare observed weighted suite and candidate critical-path timings against
   same-run legacy/count-shadow, recording queue/setup and total runner minutes.
   Predeclare an exploratory target: weighted suite maximum <=313.620 seconds
   (125% of the conservative 250.896-second forecast) AND independent weighted
   candidate wall path <=80% of the same-run count-shadow candidate wall path.
   Report queue/setup separately. Missing either target falsifies this trial
   performance hypothesis; no coverage/fixture failure is acceptable. These are
   benchmark criteria, never a way to accept failed tests. One sample does not
   establish stable speedup.
6. Replacing a required gate remains a separate reviewed decision. This draft
   neither closes #151 nor establishes browser acceptance or staging ARM parity.

This is draft-only tooling with explicit branch-scoped targeted validation. Before
any generalized use or merge of this weighted execution lane, its targeted
coverage and applicability need separate review; this draft does not silently
claim ordinary development/staging workflow coverage for the experiment.
