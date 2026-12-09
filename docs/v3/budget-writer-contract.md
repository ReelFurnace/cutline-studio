# Mixed-version spending and rollback fence

This increment addresses the concrete mixed-version defect tracked by #76 and
#109. It does not qualify live video, enable a paid provider, install a host
helper, or establish that a restored backup contains every accepted operation.
The implementer is not the independent reviewer of this change.

## Reproduced failure

The historical main Store (`7d4911ee335c86933289ed2e15ee16c059f35253`) drops
and recreates `all_exposure` each time it opens a database. Its view includes
legacy reservations and replaced attempts but has no V3 spend union. On a
disposable database with 1,995 cents reserved by V3, the current Store rejects
a new 20-cent legacy dispatch against the 2,000-cent daily cap. Opening the
historical Store then hides that reservation: it sees zero and records the
20-cent dispatch, leaving 2,015 cents of real exposure. Reopening a newer Store
afterwards restores the visible number too late.

This is also a sibling-workspace defect. Opening just the sibling with the old
Store rewrites its view; a still-running new root Store previously trusted that
view while computing account-wide exposure. No old worker needed to perform
the final purchase in that case. The previous deploy idle check considered
only legacy `runs`, so a queued V3 execution or an accepted operation on a held
run could be mistaken for an idle volume.

## Application invariants

| Boundary | Enforced behavior |
| --- | --- |
| Connection-local writer capability | New Store connections register `cutline_writer_contract() = 1`. Persistent triggers require it at legacy budget INSERT, suggestion reservation INSERT, and V3 reservation/dispatch boundaries. Historical connections cannot inherit it from a migrated file. |
| Historical paid dispatch | The exact old Store inserts a positive `budget_records` reservation in the same transaction before changing a step to `dispatching`. Its INSERT fails before a provider callback. A structural trigger also refuses zero-priced paid dispatch and direct insertion of a dispatching step. |
| Safe historical completion | No connection-local function is referenced by a legacy step-state trigger. SQLite resolves such functions even when its `WHEN` is false, so that would also prevent accepted-to-done recovery. A cached old Store can poll its original receipt, save its already-owned bytes and reuse that local file without a new purchase. |
| Worker isolation | The fence is not attached to claiming `runs.state='running'`. The old Engine claims outside its per-run exception handler; a purchase failure occurs inside that handler and holds just that run. A later local run can proceed. |
| Validated writer transaction | Each current Store transaction validates the exact accounting view, contract row, known money tables, suggestion ledger and required trigger SQL. Writes validate after `BEGIN IMMEDIATE`; reads use one explicit snapshot. Missing, changed or unsupported authority is not recreated. |
| Sibling read consistency | AccountBudget validates and sums within one read transaction. If old DDL commits after validation, that snapshot retains the validated full view. The next snapshot rejects the changed view. |
| Immutable version | The singleton contract is version 1. INSERT (including INSERT OR REPLACE), UPDATE and DELETE are refused after installation. Unknown values or absent rows fail closed. Additive unrelated helper tables remain allowed. |
| Installation and database-only restore | A separate workspace file epoch is fsynced before the single SQLite schema/metadata transaction commits. A missing database, incomplete install or pre-contract database restored under that epoch is held. The application does not automatically reset, reconstruct or erase money history. |

Both a genuinely fresh database and a complete recognized pre-contract schema
can be installed. Recognized pre-contract V3 ledgers must already have the full
V3 accounting view; a thin legacy view over retained V3 history is not treated
as a safe migration input. Existing contract data is checked without rerunning
the schema's view replacement. A crash after persisting the file epoch but
before the database commit deliberately requires controlled forward repair.
No general repair command is provided by this increment.

## Deployment contract

The writer-contract increment introduced `--require-budget-contract-v1` and
the separate budget-contract image label. The current reviewed helper extends
this with `--require-asset-history-v1` and the corrected asset-reader capability;
see [asset-history-deployment-contract.md](asset-history-deployment-contract.md).
It retains `production/budget-contract-v1` outside the data volume. The
account-budget label alone does not qualify an image to reopen V3 data, and
spending compatibility does not substitute for the asset-reader contract.

The known prior helper rejects the new protocol before image or host mutation.
That is not an ability to fence an arbitrary old executable already installed
on the host, a manually invoked old Compose file, or a root operator. A reviewed
helper installation and a controlled first transition remain release gates.

Under the admission lock, the helper reads each discovered workspace in a
stable read transaction. It checks both queues, held legacy receipts, V3 nodes
and attempts, unresolved financial states, the standalone provider journal,
known V3 schema groups and execution version. Unknown/partial V3 schemas and
missing contract history after host activation hold replacement. A completed
offline graph with its saved assets may be idle; an accepted receipt is not
made idle merely by marking its run held or its node failed.

Before first activation with an incompatible predecessor, the helper persists
a paid-off override naming the new capable image, stops the old project
container, and persists host epochs before starting the new image. The actual
incoming Compose override also disables all three paid switches; a saved
fallback file alone cannot pause a running container if the helper dies. A
protected `paid-activation-required-v1` marker is fsynced before launch, actual
container flags are checked, and successful readiness leaves the paid hold in
place. Same-image retries, later compatible rollouts and compatible fallbacks
honor this marker. This helper never clears it or enables paid features as a
side effect of completing the first migration. Separate operator-reviewed
activation remains a release gate.

If readiness
fails, it stops the capable image and requires forward repair. It never starts
the incompatible predecessor on that volume, including in a purported read-only
fallback: its Store constructor itself can rewrite the view. A previous
spending-and-asset-compatible image may be restored. If its readiness also fails, it is
stopped before the lock is released.

Already compatible deployments with the asset epoch and without the activation-hold marker retain their
existing configured rollout policy. This change does not claim a general
crash-safe paid-activation protocol for that separate operational state.

## Evidence and limits

`tests/fixtures/legacy_main_7d4911` preserves the exact historical Store, Engine
and schema bytes, bound by SHA-256. Supporting modules come from the current
application and provider calls are injected fixtures; this is not a full old
container qualification. The historical regression covers direct dispatch,
replacement with prior exposure preserved, an already-open old connection,
the old Engine exception boundary, original-receipt completion and local reuse.

The sibling race is deterministic: an old Store commits its view replacement
between validation and the final sum while the current reader holds its
snapshot. Separate tests cover version/trigger/row/marker corruption,
database-only backup restore, immutable metadata and interrupted installation.
Host tests use actual disposable legacy/V3 stores with mocked Docker commands;
the process-interruption test raises an unhandled BaseException at the start
boundary to verify the durable override and epoch. No production daemon is
stopped and no provider request leaves the test process.

These controls do not turn SQLite into a sandbox against a malicious process
with database-write permissions. They fence the reviewed incompatible writers
and make current runtime readers reject the observed authority drift. They do
not detect a complete older backup that already has valid contract metadata,
reconstruct receipts created after that backup, or prove every cataloged
workspace is present merely by discovering database files. Restore inventory,
external receipt/billing reconciliation, actual host installation and a
production-volume rollback/forward-repair drill remain release gates. #109 must
remain open until those independently reviewed conditions are satisfied.
