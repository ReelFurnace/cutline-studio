# Read-only host compatibility for asset history

This source-only increment prepares #76/#109 for the asset-history correction.
It installs nothing on a host, upgrades no user database, and enables no paid
provider or reference-conditioning operation.

## Exact storage contract

The deployment helper reads each workspace database through SQLite `mode=ro`
inside one read transaction. A fixed SHA-256 fingerprint covers the exact
`v3_assets` table, its two automatic unique indexes, the partial unique
`v3_asset_attempt` index, and all three update/delete/insertion guards. The
versioned insertion guard is `v3_assets_no_replace_v1`. The expected fingerprint
is part of the reviewed host source; the helper never imports application code
or obtains its expected DDL from the candidate image.

Discovery includes every object attached to `v3_assets` and every `v3_asset*`
object, including a table, view, index, or trigger with no known asset table.
Any such history requires complete execution and spending table families.
Missing guards/indexes, changed table definitions, unknown versions or attached
objects, partial families, and orphan prefixed objects fail without repair.
The existing execution-version, legacy/V3 queue, provider receipt, spending, and
review-history checks still apply. A valid asset contract cannot waive them.

An entirely legacy-only workspace remains supported without creating an asset
graph. An existing predecessor graph without the new guard is held even when
its asset table is empty. The helper cannot infer that history is disposable.

## Operator preparation and upgrade boundary

1. Retain the independently reviewed application and installed-helper versions,
   immutable image identity, and a consistent backup of all workspaces/media.
2. Drain work and resolve accepted or uncertain provider operations under their
   original pins. Preserve every spending reservation and receipt. Stop workers
   for any separately authorized offline maintenance.
3. If a predecessor graph is held, use the explicit inventory-pinned inspection
   and upgrade procedure in [asset-history-upgrade-contract.md](asset-history-upgrade-contract.md).
   Review the inventory first. Normal construction and deployment preflight
   never invoke that upgrade or rewrite asset/review records.
4. Recheck the exact storage shape and idle state using the reviewed helper.
   Partial, altered, or unknown state needs forward repair; do not remove a
   trigger, metadata family, or epoch to bypass a hold.
5. Keep production promotion and paid activation under their separate release
   gates. Preflight does not approve creative content or paid conditioning.

The host check verifies recognized metadata and queue state. It does not read
artifact bytes, prove a complete backup, validate reference rights, or authorize
an older application reader. The explicit offline inventory performs the
separate bounded file/history verification.

## Image capability and protected host epoch

The spending-only labels did not distinguish an older asset reader from the
corrected implementation. Preserving the SQLite trigger alone does not give an
old image the new ancestry or bounded-file checks. The source now adds these
separate, exact version-1 gates:

| Gate | Required value and purpose |
| --- | --- |
| Helper invocation | `--require-asset-history-v1`; the known older helper rejects this argument before reading credentials or switching an image. |
| Image label | `io.reelfurnace.cutline.asset-history=1`; identifies the corrected regular-file/bounded-read implementation, collision guard, and continuity policy 2. |
| Host epoch | Protected `production/asset-history-v1` containing exactly `1` plus newline, outside the application data volume. |

The image must also satisfy all existing admission and spending capabilities.
The deployment workflow checks the new label on its published digest and invokes
the new protocol. Reviewed helper installation remains a separate prerequisite;
changing repository source does not replace the installed host executable.

Every incoming image and fallback must implement the full capability. Once the
host epoch exists, an incompatible current image or incomplete spending epoch
history holds before registry access. A data-volume restore cannot erase the
protected host epoch. Unknown marker contents hold; they are never reset.

Before the first asset epoch, the current container must already be explicitly
paid-off. Under the exclusive admission fence, the helper validates every
workspace without importing application code, durably saves the capable image
and paid-off override, retains `paid-activation-required-v1`, stops the old
container, and persists all host epochs before starting the capable image.
If the predecessor lacks the asset capability, readiness failure leaves the
capable image stopped; it never restarts the spending-only predecessor. A
qualified fallback retains the same paid hold. Interruptions at stop, launch,
and readiness preserve the capable configuration and conservative activation
state. No helper path clears the paid-activation marker.

Same-image requests also verify the exact image revision, capabilities, epochs,
all workspace contracts, queues and receipts. They cannot skip preflight merely
because the digest is already running. A missing first asset epoch may be
adopted only with actual paid-off flags and successful preflight, retaining the
capable paid-off configuration and protected hold. This adoption performs no
application-data upgrade and does not start a container.

The protocol and epoch constrain this reviewed entrypoint. They cannot restrain
an administrator invoking an old executable or Compose override directly, nor
authenticate a complete old host/data restore. Retire older entrypoints and
preserve protected host configuration as part of the separately authorized
rollout. Full backup reconciliation and restore rehearsal remain in #109.

## Offline evidence

Eleven ordinary compatibility tests use actual disposable application-created
schemas. They check exact fingerprint agreement, retained assets/reviews with no
application import or write, legacy-only behavior, predecessor and malformed
contract holds, orphan discovery, family dependencies, and retained queue/receipt
holds. Fifteen additional image/epoch tests use disposable host configuration,
actual fixture databases and mocked Docker operations. They cover old protocol
and image refusal, first-transition paid-off checks, interruption/fallback
behavior, all same-image gates, invalid retained epochs and refusal of automatic
upgrades. Existing release, review and budget checks run alongside them. No live
host, registry, credential, user data or paid provider is accessed. Independent
review and exact-candidate CI remain required before promotion.

Validation on 9 December 2026 (IST):

- Release/schema/epoch, asset-history/read-policy, runtime and continuity group:
  **126 tests passed in 8.836 seconds**.
- Durable quality-review, rubric, API and route integration group:
  **64 tests passed in 70.673 seconds**.
- Three existing deployment interruption/activation regressions, including two
  actual `SIGKILL` tests against disposable mocked-helper child processes:
  **3 tests passed in 0.157 seconds**. Their retained image, paid-off and spending
  assertions remain; the first-launch test now also requires the asset epoch.
- Helper Python syntax, deployment workflow YAML parsing and `git diff --check`
  passed. Docker image building, host installation and real rollout were not run.

The first group uses `test_release_asset_epoch`, `test_release_asset_history`,
`test_release_review_history`, `test_release_budget_contract`,
`test_release_deploy`, `test_release_admission`, `test_v3_asset_history`,
`test_v3_asset_read_policy`, `test_v3_runtime` and `test_v3_continuity`.
The second uses `test_v3_review_service`, `test_v3_quality_report`, `test_v3_api`
and `test_v3_routes`. The process tests are the existing
`test_sigkill_before_incoming_start_keeps_only_capable_paused_override`,
`test_sigkill_after_first_launch_cannot_leave_paid_incoming_configuration`, and
`test_unknown_activation_hold_cannot_be_reset_by_first_transition` methods in
`test_budget_contract_review.BudgetContractBoundaryReview`. Other earlier
diagnostic or forensic scripts were not rerun.
