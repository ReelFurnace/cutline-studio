# V3 execution checkpoint — 9 December 2026

Historical publication checkpoint. The [architecture acceptance record](architecture-acceptance-2026-12-09.md)
identifies a later exact merged snapshot, including cooperative polling and durable
quality review. The source/test counts and board statuses below describe this
earlier checkpoint and must not be read as current delivery state.

This is the recovery checkpoint for the ongoing development loop. It describes
an offline implementation increment, not a production release or live AI quality
qualification. The native project and issue #33 remain the delivery authority.

## Published baseline

- PR #125: adaptive manifest/director foundation, merged to development.
- PR #26: integrated Library pagination and export fixes, merged to development.
- PR #126: that baseline promoted to staging at
  `435cfcd65d5fbabaa08197471ced0bd75b709f77`;
  [staging run 167](https://github.com/ReelFurnace/cutline-studio/actions/runs/48147562423)
  passed. This was branch promotion, not environment deployment.
- PR #127: isolated quality-report contract merged to development at
  `f0533b1c190e60d3f394eea49ebcdbf4f89e2e9c`, tree
  `ab63d885d2d6f01c4da3c3101ce34b09b1a0876a`. Its exact-head
  [PR run 170](https://github.com/ReelFurnace/cutline-studio/actions/runs/48218581449)
  and independent review passed. Issue #92 remains open for actual integration.

## Runtime increment being published

The local source snapshot includes a separate durable V3 graph queue, fenced
attempts, immutable scoped asset revisions, authenticated plan/admission/run and
export routes, shared legacy/V3 capacity, complete quote/ledger contracts,
measured local motion and speech, independent frame/sample timelines, rendering
and technical verification. The production server entry point uses the shared
supervisor. V3 operations are disabled by default and permit only the offline
profile. The existing web creation workflow still needs its adaptive V3 UI.

Legacy recovery improvements include durable Create outcomes and lost-ack
replay, conservative admission when an indexed workspace is unavailable,
authoritative workspace names, original-provider-pin action eligibility,
revision-bound replacement consent, and database-enforced recovery-only holds.
Compatible prompt/validator changes from PRs #29/#30 were consolidated while
preserving historical saved-error retry meaning. PR #31's fixed clip-count
approach is not adopted.

The remote commit is created on the actual current development parent. Local
worktree commits use a previously imported snapshot ancestry; they must never
be pushed as if they were the remote parent. Publication checks compare the
complete Git tree identity, not merely a filename list.

## Validation performed

| Scope | Exact source/evidence | Result |
| --- | --- | --- |
| Integrated runtime and legacy suite | Local `1a23a8f`, 356 tests | Passed in 154.579 seconds |
| Updated legacy action/admission fixtures | Local `5e6b96a` on `e9aaef5`, 51 targeted tests | Passed; only three test files changed |
| Recovery JavaScript harnesses | Nine groups through `tests/run-create-recovery.py` | Passed; DOM/handler harnesses, not a screen-reader audit |
| Quality report integration | Files identical to remote PR #127 head `3065cb022383d807daa416521628adf8cbf6a314` | All 16 tests passed after import |
| Independent quality review | Same PR #127 files | 16 tests and 44 additional boundary probes passed |
| Independent supervisor review | Local `e9aaef5` | Ten actual-loop/guard tests passed |
| Prior execution/media/HTTP reviews | Linked reports below | Confirmed findings fixed and independently rechecked |
| Hosted combined runtime CI and image tests | To be linked on the new runtime PR | Pending at publication; do not infer success from the baseline runs |

The full runtime suite exercises actual two-, four- and seven-shot synthetic
exports and an authenticated seven-shot narrated HTTP request through the shared
supervisor to a 24-second MP4. Technical checks include measured dimensions,
frame timing, bounded processing, audio coverage, full decoding and immutable
artifact identities. Test media does not establish creative quality. The
quality-report module was imported after the 356-test run; its 16 focused tests
passed separately, and hosted CI must validate the combined candidate.

Review records:

- [Execution, money, assets, names and admission](execution-independent-review-2026-12-09.md).
- [Media, HTTP, recovery and image prerequisites](media-independent-review-2026-12-09.md).
- [Supervisor and quality report](supervisor-quality-independent-review-2026-12-09.md).
- [Criterion-level legacy acceptance](legacy-acceptance-audit-2026-12-09.md).

## Remaining work and next selections

#65 and #68 are closure candidates after publication, current CI and attached
review. #66 still needs actual keyboard/accessibility interaction evidence and
a redacted state example. #67 needs the remaining populated-bootstrap and
persistence-interruption evidence. #69 needs actual process-termination and
browser rename evidence plus explicit asset/credential identity preservation.
These missing criteria are implementation work, not reasons to stop the loop.

The offline provider adapter is being completed and reviewed in a separate
branch for #80/#85/#88. It is not part of this runtime snapshot. It has no live
transport. Account access and complete pricing evidence remain #63. Subsequent
work includes actual review persistence/evidence navigation, adaptive creation
and storyboard UI, conditioning/continuity, receipt reconciliation, migration,
security, operations, and an exact-candidate evidence dossier.

Legacy `Engine.tick` can still poll a known operation for up to ten minutes
before yielding. Supervisor selection rotates between ticks; the current code
does not prove bounded latency while a healthy legacy poll is waiting. A
cooperative polling increment and latency regression must precede a general
production fairness claim.

Native Project statuses reflect started work. #52/#92 and phase trackers
#36/#37/#38 were moved to In Progress in this continuation; cards remain open
until their complete acceptance is evidenced. Work-package and task counts do
not include phase trackers. Current delivery view: 46 Todo, 35 In Progress,
one In Review and one Blocked before later card closures.

## Operating boundary

Validated, independently reviewed increments may merge into development and
then staging. Production/main promotion, production deployment, paid provider
calls and beta invitations require the owner's separate concrete approval.
No paid provider calls, credential changes or production mutations were made
by this increment. A successful local render is not permission to run a canary.

Continue from current GitHub refs and the latest PR/issue evidence. A configured
hourly automation is not proof of continuous worker activity, and an interrupted
session must resume its saved work rather than claim it ran while unavailable.
