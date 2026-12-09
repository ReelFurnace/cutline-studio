# Independent mixed-version spending review

Reviewed implementation: `c230c44a6f745fc8389b9a30218a4ca517be7d7b`.
Reviewed corrections: `4e5a61b68a4dcd2172973633ad7063bf93f89eaf` and
`5c2cf3c4c57c087e77abd7feb43e421be0d26006`.
Review date: 9 December 2026.

## Decision after correction

No blocking defect remains in the reviewed accounting fence and first-transition
scope. The two corrections close the findings below. The actual incoming
Compose configuration now explicitly disables all paid features during the
first migration, and the protected activation hold persists across helper
death, successful readiness, retries, and compatible rollout/fallback. The
helper never removes that hold. Unknown retained activation history is refused
before override files or Docker commands are issued.

The focused combined run passed 57 tests in 0.842 seconds: 50 supplied tests
and seven independent regressions. The independent test module also passed in
normal unittest discovery mode in 0.322 seconds, including its three real
SIGKILL child-process cases. Application and helper source in the review
checkout matches the final corrected candidate. Hosted integration checks
remain the integration owner's gate; this review does not qualify production
or close #109/#119.

## Original-candidate decision

The accounting writer fence has no confirmed blocker in the reviewed scope.
The first deployment transition needs the paid-activation correction described
below before promotion. This is not approval to install the host helper, enable
paid features, promote production, or close the full restore/rollback issue.

The review used isolated worktrees, temporary SQLite databases, exact historical
source fixtures, local child processes, and mocked Docker/provider boundaries.
No production data, container, cloud account, paid API, or external message was
used.

## Confirmed first-transition finding

The original `switch` writes a paid-off `current.image.json`, but it launches the
new capable image using a different `incoming.json` containing the desired paid
runtime flags. A process death after that launch and before readiness completes
releases the admission lock. The saved paid-off file does not change the already
launched container's environment.

With the fixture runtime flags, the actual incoming Compose override contained
`CUTLINE_PUBLIC_LIVE=1` and `CUTLINE_ENABLE_TOPIC_SUGGESTIONS=1`, and omitted an
explicit `CUTLINE_ENABLE_LIVE` override, allowing inheritance from base Compose.
An unhandled process interruption during `verify` leaves those launch settings
in effect even though the durable saved override contains all three zero flags.

This does not let an incompatible predecessor reopen the volume or remove the
new accounting triggers. It does invalidate a claim that the new first
transition remains paid-off through a helper crash. The independent regression
captures the incoming override passed to mocked Compose, kills the real helper
test child with SIGKILL during readiness, and checks its launch configuration.
It fails on the original candidate.

Correction now implemented: first launch the capable image with all paid flags
explicitly zero and verify those flags; retain that restriction after readiness.
A durable protected activation hold must prevent retries or later compatible
releases from silently restoring desired paid flags. Activation needs its own
reviewed operator procedure; the migration helper must not clear that hold.

The first correction briefly short-circuited validation of a pre-existing
activation marker when the predecessor was incompatible. A marker containing
`2` was overwritten with `1` without holding. The final correction always reads
and validates the marker before deciding the effective flags. The independent
regression verifies refusal, unchanged marker contents, no new override, and no
Compose/Docker calls.

## Accounting conclusions

The connection-local `cutline_writer_contract` function distinguishes the new
writer from historical connections without placing a function on every legacy
step update. Persistent purchase triggers block the old Store's reservation
INSERT before its provider callback, including a previously opened connection.
The separate structural dispatch trigger prevents zero-priced paid work and
direct insertion of a dispatching step. Historical accepted-to-done completion
and already-owned local reuse remain possible.

New Store transactions validate the exact required accounting view, version
record, table set, and trigger definitions in their own SQLite snapshot. Writes
begin with `BEGIN IMMEDIATE`; an independent test confirms that a historical
constructor cannot replace the view during that transaction. Sibling accounting
reads retain one snapshot from validation through the sum, so committed old DDL
cannot change the meaning of a subsequent query in the same read transaction.
The next transaction refuses incompatible authority instead of rebuilding it.

The migration uses one explicit database transaction. Its fsynced workspace file
epoch is written first. A real SIGKILL after schema work and before contract
commit preserves the original accepted receipt and 20-cent ledger, leaves the
epoch present, and causes reopening to hold. It does not silently treat the
interrupted database as a fresh workspace. A pre-contract V3 schema with the thin
legacy exposure view is refused before creating an epoch.

A replaced trigger with the original name but different SQL is rejected by both
a cached Store and a newly opened Store. Neither path repairs or rewrites the
changed authority. Unknown versions, missing rows, database-only restoration,
and immutable contract metadata are covered by the supplied regressions.

## Deployment conclusions and limits

The helper's new protocol distinguishes this contract from the older
account-budget-only protocol. Image labels, immutable digest/revision checks,
the protected admission lock, and host epochs are separate from workspace
metadata. An incompatible predecessor cannot be an automatic fallback after
activation. A real SIGKILL immediately before the first incoming start leaves
only the capable image's paid-off durable override and both host contract epochs.

Idle checks cover legacy and V3 queues, saved receipts, attempts, standalone
provider journals, unresolved money states, and unsupported V3 schema groups.
The exact old Store/Engine/schema fixture bytes were independently compared with
retained local Git snapshot `63545c123f22f7ad47e55e05da8444129053caa5`; all three
SHA-256 values match their fixture manifest. Supporting modules still come from
the current application, as the implementation documentation states. This is
evidence about those historical accounting and worker boundaries, not a full
historical image qualification.

The helper still relies on controlled installation and inventory. Discovering
database files does not prove that every cataloged workspace is present. A
complete older backup with valid metadata can omit later receipts and charges.
Root operators and arbitrary older executables with write access are outside
the protection of a repository helper. Hosted deployment, actual Docker
readiness, external billing reconciliation, a full restore drill, and paid
activation remain release gates. Issue #109 must remain open for those gates.

## Regression evidence

On the original implementation:

| Evidence | Observed result |
| --- | --- |
| Supplied contract, release-contract, production-guard, and release tests | 46 passed in 0.717 seconds |
| Independent schema-commit SIGKILL, before-start SIGKILL, write snapshot, changed trigger, pre-contract thin view | 5 passed in 0.210 seconds |
| Independent SIGKILL after first launch during readiness | Failed as expected in 0.102 seconds: incoming paid flags were not zero |
| Exact historical fixture comparison against retained Git snapshot | All three files byte-for-byte equal |
| After both corrections: supplied plus independent focused regressions | 57 passed in 0.842 seconds |
| Independent module under normal unittest discovery, including process children | 7 passed in 0.322 seconds |

All seven independent tests are in `tests/test_budget_contract_review.py`.
Process-death tests kill disposable child processes only. Deployment tests mock
Docker execution and make no claim that a real container was started or stopped.
The corrected first-transition source was independently reviewed, and both the
previously failing launch-configuration regression and the unknown-epoch
regression now pass. Fully compatible deployments without the new activation
hold retain their prior behavior; this is not a general claim that every paid
activation path has been qualified against every process or host failure.
