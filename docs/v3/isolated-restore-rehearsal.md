# Isolated backup, restore and receipt-reconciliation rehearsal

This runbook covers the isolated preparation portion of
[#109](https://github.com/ReelFurnace/cutline-studio/issues/109) and the
offline migration/recovery evidence for
[#76](https://github.com/ReelFurnace/cutline-studio/issues/76).
See [the enrolled restore policy](#s1-76-enrolled-restore-and-operator-hold)
for the current rollback decision and operator diagnostics. The December 9
evidence and the direct older-reader counterexamples are historical.
It operates only on a new synthetic fixture created by the command itself.
It does not open an existing application volume, deploy an image, install a host
helper, migrate user data, contact a provider or authorize paid generation.

The implementation uses the current `Studio`, `Tenants`, `Workspaces`, `Store`,
`V3Store`, `BudgetLedger`, `ProviderJournal`, `OmniAdapter`, legacy `Engine` and
`RecoveryCursor`, local media handlers and export readers. The restore is not a
second handwritten implementation of those state machines. Read-only inventory
and file-copy code is separate from application construction and reconciliation.

## Reproduce the exact candidate

Use a clean full checkout containing both pinned reader commits listed below,
repository Python requirements, FFmpeg/FFprobe with the
documented local media prerequisites, and a **new directory outside the checkout**.
The command validates the supplied commit, complete tracked source bytes and
executable modes; a dirty or changed candidate is refused.

```sh
python tools/v3_restore_rehearsal.py \
  --expected-commit FULL_REVIEWED_COMMIT \
  --output /absolute/path/to/new-cutline-restore-evidence
```

There is deliberately no source-volume, in-place restore or deployment argument.
The command supplies fictional provider/storage keys, disables paid generation,
denies Python socket creation and uses explicit fixture provider transports.
It never reads a configured provider key into the fixture. The known fixture
storage key must not be used to protect real data. Local synthetic video is
decoded, but no human creative assessment is implied.

Retain the external controls, both hold markers, `report.json`,
`retained-checkpoint.json`, `contract.json`, the complete
snapshot manifest and `retained-operation-tail.json` with the exact source
revision. The report includes source/component digests, inventory digests,
original request counts, unchanged financial exposure, restored exports,
compatibility holds and measured phase timings. The checked-in evidence summary
identifies the actual execution; it does not replace the complete retained files.

Run the ordinary disposable regressions too:

```sh
PYTHONPATH=tests python -m unittest \
  test_v3_restore_rehearsal test_v3_asset_history \
  test_release_asset_epoch test_release_asset_host_review \
  test_release_asset_history test_release_review_history \
  test_release_deploy test_release_budget_contract test_budget_contract_review
```

The existing migration/deployment tests use disposable paths and mocked host
commands. Their process-interruption cases kill only their own temporary test
child processes. These are supplied regressions, not an instruction to run an
earlier forensic script or to stop any real service.

## Consistent backup set and boundary

The fixture contains an owner account, its additional workspace and a member
account: three actual workspace databases. Catalog enumeration starts with the
root `initialized_account_store`, then every account's `owner_workspaces` and
versioned authoritative names. The database set on disk must match that catalog
exactly. A missing registered workspace, orphan database, foreign scope or
unsupported catalog version holds the operation.

The sealed contract is produced from this tool's freshly initialized current
fixture. It records exact schema fingerprints and supported scope/versions;
it is not a facility to bless an arbitrary supplied database schema. Inventory
uses inert SQLite reads before any restored application constructor runs. It
verifies the current spending contract, asset-history family, execution versions,
foreign keys, original credential references, table row counts/digests, raw legacy
manifest/pin digests and all required artifact hashes.

The backup includes:

- Every catalog/workspace database, its complete tables, ledger history,
  reservations, provider and polling journals, review records and credential
  version references. Fictional encrypted key records are retained in the private
  fixture copy; plaintext keys are not included in public reports.
- Legacy manifests, completed step files, V3 immutable assets, source maps,
  measured metadata, caption files and export evidence.
- Per-workspace spending epochs and required persisted schema guards.
- A manifest with exact payload lengths/hashes and a logical inventory digest.

WAL and shared-memory files are not copied as independent authorities. Each
database is copied through SQLite's backup API. The rehearsal takes the root
worker/admission/account fences and SQLite write leases across its database set;
the owned fixture's media writers are stopped. It compares the source inventory
before/after copying and the resulting copy's logical inventory. Each file is
opened without following symlinks, checked as regular, streamed within its byte
limit, and checked for identity/size/time changes while read. Destination files
are new, flushed and fsynced; the completion manifest is written last.

The tested boundary deliberately includes requests that are already dispatching.
The fixture provider callback pauses before returning an acknowledgement. Both
the legacy reservation and V3 reservation/one-submit intent are committed at the
snapshot boundary. Their receipts become durable **after** that boundary. This
is why a consistent database backup alone cannot prove that an absent receipt
means no purchase occurred.

Maintenance bounds are 64 databases, 4,096 payload files, 256 MiB per file/database,
8 GiB total copied content, 50,000 rows per table and 2 MiB per encoded row.
The retained reconciliation audit adds a 5,000-row-per-table/8 MiB bound; JSON
documents are capped at 32 MiB. Larger inventories hold for a separately reviewed
capacity plan rather than silently truncate history. These are limits, not the
size of the measured fixture.

## Restore, retained epochs and compatibility

Restore requires the externally retained snapshot digest, the exact contract,
compatible image capability values, all three expected epoch values, the new
helper protocol and the paid-activation hold. Synthetic control files live beside
the backups, outside every source/restored data directory. Restoring a database
cannot erase them. Their values match the actual deployment helper contract;
temporary fixture ownership is explicitly not proof of root-owned production
configuration or registry/image provenance.

The destination must not already exist. Once enrolled, interruption leaves
the external epoch and, if already created, `RESTORE_HOLD.json` and partial
files. Only successful verification produces `verified.json`. Retrying uses a new
directory. No command deletes, empties or overwrites a failed restore. A complete
restore must match the recorded catalog, exact schema, every payload digest and
logical inventory before compatible application readers can open it.

The restore also retains `snapshot-manifest.json`. Before any reconciliation
constructor or receipt mutation, bounded no-follow reads bind that manifest to
the externally retained checkpoint digest and exact supported contract. Both
completion markers must have the exact supported fields, schema and checkpoint;
the verified marker's inventory digest must match the retained snapshot and its
held flags must be actual JSON booleans. Changed, missing, partial or symlinked
evidence holds. That initial inventory describes the restore boundary; current
inventory and each allowed acknowledgement transition are validated separately
so an interrupted receipt replay remains recoverable without pretending the
database still equals its pre-replay snapshot.

`RESTORE_HOLD.json` and either side of the paired enrollment deny service
startup; no marker authorizes a launch. The rehearsal additionally keeps the real paid-generation flag off,
keeps unresolved runs held, and enables only explicit original-receipt recovery
under the current `recovery_only` database/worker fence. The tool never starts a
general service or removes the paid-activation hold. The current worker is tested
to reject a new paid step while still permitting original-receipt reads.

The current helper's actual read-only asset/review schema checks are exercised.
Its incompatible-fallback branch is called with host commands prohibited and
rejects the older capability before any host write. Its real idle check denies
the enrolled volume before SQLite; the separate per-workspace checks must
also report the exact expected queue holds. Compatible current offline
readers perform the supported roll-forward recovery. No destructive
downgrade or old-image startup is claimed.

Existing asset-history regressions additionally exercise the exact recognized
predecessor, explicit inventory-pinned upgrade, interruption after trigger
creation, rollback of that transaction and safe idempotent retry. Existing
release regressions cover incoming/fallback capability, every same-image retry,
retained paid-off configuration, corrupted epochs and interrupted transitions.
These checks do not waive the installed-helper or real image verification gates
when an operator later performs an actual release.

## Reconcile the post-snapshot tail before resumption

The fixture retains an independent, bounded post-snapshot record outside the
backup: original legacy run/step/budget/cursor/initial response, exact V3 request,
reservation/provider journal/initial response, audit history, a complete operation
census and the source inventory. This record is itself captured with database
writers fenced and pinned by a separately retained digest.

The census includes legacy and V3 obligations, replaced attempts and suggestion
spending across all catalogued workspaces. A new or changed obligation absent
from the snapshot prevents acknowledgement replay. It remains visible in the
retained tail; it is never discarded or automatically recreated as a new request.
An absent, incomplete, contradictory or unverified tail holds the whole recovery.
Snapshot totals in that state are incomplete evidence and cannot authorize new
account spending. The program has no path that assumes the missing interval was
financially empty.

The supported replay is intentionally narrow: acknowledge the exact pre-reserved,
already-dispatching fixture attempts. Original scope, request/quote, credential,
model, receipt and ceiling must agree. Legacy acceptance uses `RecoveryCursor`'s
atomic step/cursor/response transaction. V3 acceptance uses the actual journal and
ledger. A restart between the journal receipt and ledger update advances the
same reservation using that retained receipt; it does not submit again. Replays
after each committed boundary retain one purchase, one original receipt and the
existing reservation. No charge is settled or released without billing evidence.

The actual legacy engine polls its saved receipt, saves the returned original
fixture media, and stops before the next purchasable shot. The V3 adapter refuses
another create for both the accepted attempt and the unknown attempt; its bounded
GET uses the original receipt/account/credential pin. Current settings deliberately
contain a different fictional key, so borrowing a new key cannot accidentally
satisfy the test. Uncertain exposure remains reserved even after successful
inspection of other work.

This demonstrates completeness only for the controlled fixture. For a real
incident, an operator must preserve the latest audit/receipt evidence before
restoring, or obtain authoritative account/provider reconciliation if that tail
was lost. The current application does not yet provide a separately deployed
continuous off-volume journal. A missing tail means a paid hold, not a claimed
zero-loss recovery or permission to infer that an operation never existed.

## Restored exports and ordinary failure coverage

V3 export index entries must resolve to a completed node and its producing attempt
in the same scoped run. The actual API's artifact resolver must return the same
immutable revision/hash. Legacy Library entries retain their original run and
step associations. Both a legacy export and a V3 export undergo real media
verification/full decoding after restore. The V3 measured timeline, source
revision map and report remain bound to its exact output. A foreign or stale
asset association holds instead of returning a convenient file.

The new tests exercise corrupt/missing/extra backup bytes, symlinked artifacts,
missing catalog databases, unsupported schema, missing original key records,
unknown epochs/capabilities, unavailable receipt tails, extra post-snapshot
purchase or suggestion exposure, busy snapshot writers, disk-full exceptions,
interrupted copying, interrupted acknowledgement transactions and exact replay.
Incomplete copies stay separate and held. Restoring the intact backup into a
fresh directory demonstrates recovery without repairing corrupt bytes in place.

Failure during the reviewed asset upgrade and interrupted deployment are covered
by the linked current migration/release tests. They preserve original rows, media,
paid holds and capable recovery configuration. The complete test invocation above
must pass on the candidate used for the runbook evidence.

## Recovery objectives, retention and operator decisions

The proposed **fixture RTO is 300 seconds**, measured from beginning restore
through acknowledgement reconciliation, compatible inspection, decoded exports,
original-receipt reads and final inventory. Fixture generation is excluded;
backup and total elapsed time are reported separately. The evidence records
achieved durations and whether this proposal was met. It makes no claim about
production dataset throughput or human incident-response time.

The media recovery point is the declared snapshot boundary. The financial
objective is zero omission of known reservations/receipts **when a complete
independently retained tail is available**. Without that tail, the supported
outcome is an unresolved paid hold. Production RPO/RTO must be selected and
measured against the actual volume, storage and reconciliation capabilities;
that work does not require pretending it was measured by this fixture.

Proposed operational backup policy: retain at least two independently verified
generations; initially schedule daily snapshots with seven daily and four weekly
generations, subject to the storage/retention decisions in #106/#112. Keep all
unresolved-operation evidence independently recoverable for as long as its
liability is unresolved. Access should be restricted to the recovery operator;
backup encryption keys require separately tested escrow, not co-storage as an
unprotected plaintext file. This tool implements no production scheduler, remote
retention, encryption-key escrow or deletion policy. Its private fixture output
may be retained for review/CI evidence and removed only as a deliberate operation.

| Later operator action | Required authority/evidence before the action |
| --- | --- |
| Pause or replace a real service; install the root-owned helper | Explicit approved release/incident procedure, known image and configuration identities, paid-off state and preserved epochs |
| Capture/copy a real data volume or export encrypted credentials | Authorized operator/access destination, consistent writer/media pause and independent audit-tail custody |
| Restore real data | Reviewed complete inventory/digests and keys, original operation reconciliation, isolated target first; never overwrite the only latest copy |
| Upgrade a recognized old asset graph | Exact reviewed predecessor and inventory-pinned explicit migration; no automatic unknown-schema repair |
| Discard an old volume, failed restore, receipt trail or backup generation | Separate irreversible deletion decision after retained recovery/rights/accounting evidence is verified |
| Enable paid dispatch or promote production | Exact release gate and user verification/authorization; a successful rehearsal gives neither |

These points document future irreversible actions. They are not new approval
requests or prerequisites to executing/closing this issue's isolated preparation
scope. #107/#108/#105 retain their own host, observability and security acceptance.

## #109 acceptance and remaining #76 scope

| Criterion | Evidence supplied |
| --- | --- |
| Isolated backup and restore executed | Actual three-database catalog, SQLite backup copies, source/copy inventories and new-target restoration |
| Measured recovery boundary and integrity | Pinned manifest/tail/source digests, row/file inventories, timings and actual decoded exports |
| Acceptance after backup cannot cause a second dispatch | Real legacy/V3 dispatch records before snapshot, later original receipts, exact replay and adapter/engine request counters |
| Original pins, receipts and artifact associations survive | Complete metadata hashes, changed current key fixture, actual original-key recovery and export owner checks |
| Unsupported schemas fail before work | Inert schema/version validation before restored constructors, unknown-family test and compatible-current roll-forward |
| Conservative uncertainty and release kill switch | Unknown reservation retained, missing/new tail exposure held, new dispatch refused while original-receipt polling succeeds |
| Missing/corrupt media, failed migration, disk/interruption | New recovery tests plus current asset-upgrade and deployment regression group |
| Reproducible runbook and irreversible authorization points | Exact clean-source CLI, machine-readable output, test command and operator table above |

These results document #109 preparation only, **not closure**. There is no
claim of an executed production restore, installed host change or production
recovery objective. Judge #76 against the separate current evidence below.
The implementation author does not supply their own independent sign-off.

## Observed clean-source rehearsal — 9 December 2026

The [checked-in evidence summary](evidence/isolated-restore-2026-12-09.json)
records the actual CLI run at implementation commit
`772720cead15e8521d3025fb5bc6b301a8fe57bd`, tree
`41e64fc91b30e5c3f65db117b62c7bc3ef138560`. The later evidence-only commit does not
change the tools or tests and is not claimed as the executed source identity.

The CLI restored all three catalogued databases and the 52-file snapshot set,
then decoded both the legacy and V3 exports. Backup took 0.431 seconds, copying
the restored set took 0.426 seconds, and the complete measured recovery window
took **3.960 seconds** against the proposed 300-second fixture objective. Total
execution, including fixture/media generation, took 35.864 seconds.

The final inventory retained **476 simulated cents of exposure**, including the
unknown reservation. Original receipt recovery used the original credential pin
despite a different current setting and made zero new submissions after restore.
Python socket attempts and host commands were both zero. The exact frozen-source
regression group above passed **100 tests in 51.022 seconds**, including 16 new
recovery tests. These timings and amounts describe the synthetic fixture only.
The summary includes digests for the complete report, manifest, inventory,
external reconciliation tail and test log, together with explicit qualification
limits. Independent review of this implementation and evidence remains required.

This exact-source rerun includes the independent review correction: marker
existence alone no longer counts as verified recovery evidence. The checkpoint,
initial inventory, schema, held semantics and no-follow path checks are enforced
before restored constructors or receipt writes. The separate reviewer retains
their own regression and verdict; the author does not approve their own fix.

## S1 #76: retained readers and the rollback boundary

The supported recovery direction for this fixture is **forward repair under
hold**, not a downgrade. Never open an old image against a restored copy.
This is not permission to start the current application either. Retain the
external checkpoint, source, readback and replay evidence as separate records.

| Saved class | Custody and permitted recovery |
| --- | --- |
| Completed legacy | Keep the raw manifest, original quote, source hashes and old export. Read with the legacy reader. |
| Locally rebuildable | Render the retained completed fixture to a new empty path from the original numbered shots and original or paced WAVs. Verify the new file and compare the full original inventory, including the ledger. No provider work. |
| Accepted / polling | Preserve the exact receipt, request, model, original credential version, read history and ceiling. The specific retained legacy and V3 receipts may be polled through the fake transports only after trusted tail reconciliation. |
| Dispatch uncertain | Preserve the original liability. Read-only until a separate authoritative receipt or financial reconciliation exists. No automatic attempt. |
| Partially complete | Keep original paid assets and their proofs. Do not enqueue remaining steps on restore. |
| Not dispatched | Keep the original plan held. Any replacement execution needs fresh, explicit authorization; restore conveys none. |
| Timing edit | Keep parent and child. Recompute each completed consumer's materialized request; a prior source needs an exact explicit binding to a completed producer. No regeneration. Unproved external inputs remain held. |
| Offline scheduled cohort | Retain the approved whole plan, scope, model, synthetic pin, reservations and actual poll history. No BYOK fallback. A later poll, changed graph or missing external tail requires forward repair, **not** a fresh read allowance. |

Run from a clean checkout with the two pinned Git commits locally available:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=tests python -m unittest -v \
  test_v3_restore_rehearsal test_v3_restore_review test_v3_asset_history
python -B tools/v3_restore_reader_pair.py --expected-commit "$(git rev-parse HEAD)"
```

The pair command verifies and extracts only local pinned sources into a
disposable directory. The preexisting native-boundary witness traps the
listener before bind and forbids worker startup and networking. The current
harness prepares a synthetic mixed fixture; the old and current helper and
native entry code come from the named source objects. No registry image,
container or host installation is exercised.

Observed in the offline pair rehearsal:

| Commit | Tree | Helper checks | Native direct entry under host exclusion |
| --- | --- | --- | --- |
| `5d3c52e183c189cbfc09de1c701fde852c1c7bf9` | `e32ce5c168176c9639d63461fa98c4651b41e4ea` | idle control; V3 receipt held; actual lineage schema held as unknown | 7 SQLite connections, 27 SQL write statements observed, no reader-authority reads, admission false, reached listener boundary |
| `0bbfdb900802ff4ccefbaf0d9ea5f25b879d37f7` | `9498863fe55638aef519eed9e19bc919841b652e` | same three separate results | same native gap |

**Negative result.** These are SQL statements observed, not 27 changed rows.
An unknown schema is not receipt protection. A successful diagnostic must
report `native_entry_gap_reproduced`, `pre_store_refusal: false` and
`release_qualified: false`. The mixed Director/lineage case is **not**
qualified. The separate timing-child case is not evidence of Director
lineage recovery. Neither the admission lock nor `RESTORE_HOLD.json`
prevents these historical binaries from opening a mounted store.

The host currently verifies health *while* holding admission exclusively on a
switch, but not on a same-image retry. Blindly waiting for shared admission
before starting the listener would deadlock that switch. A supported rollout
needs an independent persisted reader floor outside any restored volume, an
immutable incoming and fallback identity check before spawning either image,
and an exclusion protocol covering restarts as well as ordinary deployment.
Verify actual worker readiness **after** release of startup exclusion; do not
treat a probe-only endpoint as readiness. A shell or host wrapper alone does
not fence existing Compose restart paths. #76 must remain open until the
supported API/worker paths and migration interruptions are qualified.

### Proposed pre-spawn check: disposable evidence only

`tools/v3_restore_launch_gate.py` is an **uninstalled fixture policy** with
no deployment command. It must not be imported into a privileged host from
a checkout. Run `PYTHONPATH=tests python -m unittest -v test_v3_restore_launch_gate`.
The tests exercise the helper's real `switch` control flow in temporary
directories, substituting an inert Compose boundary, image inspector, health
and mount probes and a simulated held paid marker. No process launch,
registry verification, root-owned installation or unattended restart occurs.
The retained fixture policy binds the generation, exact reviewed image
digest, local image ID, commit, labels, minimum reader, complete catalog
inventory and an external control digest. The test harness, not the deployed
helper, checks proposed overrides and rechecks each simulated launch under
a single exclusive admission lease. A restored snapshot with unknown newer
work is not made runnable by passing an image check.

| Path | Supported behavior for this rehearsal | Still required before operator use |
| --- | --- | --- |
| New helper-mediated switch | Simulated only. Refuse unapproved incoming or fallback images before writing overrides; inspect again before startup. | Installed root-owned policy, authenticated immutable identity, durable crash handling and a volume-bound external authority independent of snapshot rollback. |
| Fallback after unsuccessful readiness | Simulated only. Permit a second checked digest only on unchanged idle history. Changed identity, controls or inventory require held forward repair. | Stop and fence the unsuccessful instance, including crash windows and previously persisted overrides. A refusal here does not prove automatic retirement. |
| Same-image retry | Standalone policy check only. Same identity is not permission to skip floor, inventory or epoch checks. | Wire into the actual same-image path before readiness and repeat the post-exclusion worker check. |
| Manual direct Compose, old helper, raw server/worker | Unsupported and prohibited by procedure. The paired witness shows native entry does **not** enforce that prohibition. | Prevent bypass before data is attached; do not rely on a warning or image label. |
| Docker automatic restart | Not an approved restore path. `compose.yaml` currently specifies `unless-stopped`, which cannot invoke a repository helper on daemon restart. | Exclude stale unmanaged readers from restored data. Unattended crash recovery and supervisor qualification are separate #146 work, not a claim of #76. |

For all paths, preserve the existing paid-off, queue, account, asset and
spending controls. A successful offline policy test is not authority to
remove `RESTORE_HOLD.json`, start a live service or close the lifecycle gate.

Two negative tests also preserve an explicit lifecycle blocker: if the
fallback identity changes after failed readiness, or the reader floor changes
between nominal readiness and persistence, the proposed check refuses the new
override but the existing helper records **no stop/down** and leaves the
previous override in place. This is a failure witness, not proof of cleanup.
Before any installed integration, a separate durable launch/retirement record
must identify the exact attempted instance, fence old persisted overrides,
retain paid-off through interruption and verify retirement under exclusion
before considering another launch. Never rely on exception handling alone.

The receipt replay accepts only the exact initial acknowledgements, deadlines
and schedules of this owned fixture. A newer owner adapter poll, file or
download intent, terminal observation, changed deadline, another legacy
cursor, changed member history or scheduler poll beyond the checkpoint
requires held forward repair **before** any restored Store or dispatcher.
Reconciliation can restart across the committed initial legacy observation,
V3 receipt, ledger outcome, observation, schedule and restored dispatch hold.
It is not a general importer for later provider activity.

### Pre-launch refusal and proposed retirement proof

The offline policy now **refuses** a direct Compose launch, fallback or
override by default: `EXACT_ATTEMPT_OWNERSHIP_UNAVAILABLE`. The real helper's
switch function is exercised against this policy at the first proposed
override; no override write or simulated launch is permitted. The explicit
historical-diagnostic mode is used only to reproduce the unsafe earlier
metadata-only behavior in disposable tests. It is not a release mode.

A separate memory-only controller exercises a stopped candidate with a
fresh nonce, immutable image identity, volume identity, external reader floor,
full candidate ID and restart disabled. The fixture retains intent before
preparation and exact candidate metadata before start. It retires **only**
that candidate, checks stopped and absent readbacks, leaves unrelated
identities untouched and refuses to recycle an existing attempt directory.
This test never commits a new serving instance or alters the previous
override. Neither the service name nor a stale pointer is a cleanup target.

The actual helper has no such controller. A separately approved installed
integration must gate all overrides and launches under exclusion, persist
a host-owned attempt before starting a stopped, inspected container, forbid
unmanaged restarts, and distinguish a confirmed missing container from
inspection failure. It must survive interruption across preparation, startup,
health checks, retirement, verification and pointer updates. No Docker
lifecycle or crash recovery is qualified by these tests.

The disposable authority pins device/inode pairs for the data directory,
control directory and admission-lock file **before** acquiring the lease.
Only the issuing gate's active lease can prepare a candidate. It rechecks
those names and the attempt directory before start and through readiness.
Replacing a directory with an identical copy or rotating the lock therefore
holds the fixture. These are local pathname observations under a trusted
fixture owner, not a guarantee against concurrent host changes, inode reuse
or an unmanaged service. A real deployment requires a protected external
lock lifecycle, stable mount identities and explicit authority re-enrollment.

### Controlled source startup and one supported migration boundary

Use a full clean local checkout containing both pinned reader commits, Python
dependencies, FFmpeg, FFprobe, prlimit and the offline speech fixture tools.
Any skip, missing source object or wrong head is not a completed check.

```sh
python -B tools/v3_restore_controlled_native.py --expected-commit "$(git rev-parse HEAD)"
PYTHONPATH=tests python -B -m unittest -v \
  test_v3_director_execution.DirectorLineageMediaTests.test_populated_lineage_guard_upgrade_interrupted_at_commit_keeps_every_row_and_file \
  test_v3_asset_history.AssetHistoryTests.test_upgrade_refuses_unresolved_attempts_in_isolation_without_changing_any_row
```

**Controlled positive, not default startup.** The first command creates a new
idle synthetic volume with one persisted deferred-workspace record. Under a
separate release lock it checks the pinned source policy and idle data with
admission excluded. The historical source is refused before any child call.
For the approved current source it releases temporary admission exclusion so
the actual worker can acquire shared admission. An isolated Python child on
the freshly extracted source runs `server.main` with the listener replaced by
in-process WSGI requests. The worker thread, supervisor, WorkspaceWorker,
catalog, database and worker lock are real. Require exact healthy WSGI status,
worker ready and no deferred workspaces, then confirm the matching durable
recovery event and healthy workspace row after the child exits. The simulated
prior fault is a cycle witness, not a generation, host or crash test. This
temporary-directory procedure assumes no external writer or administrator.
The raw pair witness above remains negative; this does not install a reader
floor on the real entry point or authorize launch on a restored volume.

**Populated upgrade, not host lineage support.** A separate disposable case
contains a real offline Director admission with a measured timing child,
retained video and narration, a completed legacy Short and both exports.
Also retain one legacy script with pending narration, one never-dispatched
script, two pins to a superseded fictional key, one 10-cent legacy exposure
and a separate settled synthetic V3 reservation (7 cents and its receipt).
The combined 17 cents are test accounting, not a real provider charge. On
this copy only, reconstruct the recognized predecessor (one missing asset
collision trigger) and retain the migration intent with inventory digest.
A child exits with `os._exit(81)` immediately before SQLite COMMIT, after
verifying the trigger is visible in its transaction. The next child exits
with `os._exit(82)` immediately after real COMMIT, before acknowledgement.
Require rollback and constructor refusal after the first exit, committed
guard and idempotent replay after the second. Compare all row counts and
logical row hashes, raw manifest/pins, ledger, media and lineage with the
pre-upgrade inventory. Physical SQLite bytes are not expected to be equal
after DDL. The test prints scoped evidence without credentials or media.

| Matrix | What remains outside this evidence |
| --- | --- |
| Completed legacy and locally rebuildable | DDL interruption covers completed mixed history. Fresh rebuild is checked separately, not in every cut. |
| Accepted/polling and dispatch uncertain | In individual stores refuse inspection and upgrade twice without changing schema or rows: legacy dispatching/accepted/uncertain, V3 prepared/dispatching/accepted/uncertain, and an accepted V3 read even after its charge has settled. Reconciliation still requires a separate reviewed step; no upgrade of unresolved operations is supported. |
| Partial and not dispatched | Both paused classes are included in both DDL cuts. A queued or active run must still hold migration. |
| Director schema and automatic starts | Populated DDL replay does not qualify host lineage support, Docker restart or #146 unattended recovery. The native refusal below is for enrolled data, not an unmarked host. |

### S1 #76: enrolled restore and operator hold

**Rollback decision: no downgrade, no service on a restored copy.** The only
supported entry here is the existing **offline** fixture command below. It
creates a new isolated directory, not a listener, API, container, arbitrary
volume restorer, cutover or approval to operate on a real host.

```sh
PYTHONPATH=tests python -B -m unittest -v test_restore_entry \
  test_native_current_lifecycle_boundary test_native_lifecycle_boundary \
  test_native_saved_action_predecessor test_release_deploy
python -B tools/v3_restore_rehearsal.py --expected-commit "$(git rev-parse HEAD)" \
  --output "$NEW_EXTERNAL_OUTPUT"
```

1. Work only from a clean reviewed tree in the disposable fixture. Prior
   services and other writers must be absent, not just apparently idle.
   Keep the source, original manifest, snapshot digest, full operation tail,
   scopes, credential history, media digests and ledger independently. Do
   not open a source backup directly as an application volume.
2. Acquire release then admission exclusion, nonblocking. After successful
   backup verification, fsync the external `restore-epoch-v1` **before**
   creating the restore target. This is bound to that snapshot and control
   directory and lock identities. An existing epoch must match, not be
   overwritten. Inside the fresh destination, retain `RESTORE_HOLD.json` and
   create `data/.cutline-restore-v1` **before copying data**. The latter
   binds the epoch digest and volume identity. This separate service fence
   is not a media file: compare the original inventory unchanged; verify
   the extra marker separately. A failed or partial target stays held.
   Use a new destination, never reuse or modify a failed one.
3. Reacquire the same locks and check both records before receipt replay.
   Absent, stale, half-written, copied or substituted authority is not
   recovery permission. Missing or inconsistent receipt, pin, artifact,
   billing or read history requires offline investigation. `verified.json`
   and `reconciled.json` do **not** clear either fence. Recovery is limited
   to the named existing fixture receipts, using simulated reads. No
   regeneration or inference that a timeout means zero charge.
4. The separate populated DDL test now uses a real backup and enrolled
   restore. Only its disposable copy reconstructs the predecessor; verify
   the external migration intent and matching enrollment before each child
   enters the operation. The same locks must be reacquirable after both
   process exits. Verify unchanged original and restored logical inventories,
   including nonzero pins and exposure, with dispatch still held. Never
   remove a guard to create a predecessor on a real system.

The **repository** deployment helper (not installed by this work) rejects an
external epoch before invoking Docker, rechecks under the release lock and
checks the volume marker before a new image pull or same-image activation.
It also refuses protected data at idle, switch and fallback boundaries.
Any marker, including an unreadable or empty one, is a denial. Expected
diagnostic: **Restored data is held; no image switch, retry or rollback is
supported. Preserve the snapshot and receipts for reviewed offline forward
repair.** An administrative change outside the lock protocol after an
already-started candidate cannot justify starting an older fallback, nor
does this prove retirement of that earlier candidate.

The current `cutline.server.main` checks the in-volume and enclosing restore
markers **before Store, listener or worker**. It also checks for the external
epoch next to the configured admission lock when visible. An ordinary
container sees a single mounted lock file, not the host control directory:
the host helper must independently enforce that epoch. Expected diagnostic:
**Restored data is held. Do not start the API or worker, roll back, or retry
purchases. Preserve the snapshot and receipts for reviewed offline forward
repair.** The unmarked control case requires real healthy in-process WSGI
and a durable supervisor cycle. It does not supersede the historical negative
evidence for unmarked data, old binaries or unsupported authority hints.

**No clearance is implemented.** Only the release owner, after independent
review and explicit approval of a separate, tested forward-repair procedure,
could authorize operators to re-enroll a repaired generation. Require a
durable reconciliation record covering all original and later liabilities,
read deadlines, exact assets and account boundaries, exact approved reader
and image, exclusion of every old process and restart path, and verified
candidate ownership, retirement, readiness and rollback evidence. Neither
deleting a marker nor retrying a deployment is that procedure.

**Excluded:** manually running an old binary, raw Compose, arbitrary copied
or stripped data, an administrator bypassing the locks and already-running
workers cannot be made safe by a new source check. Disable and retire all
such paths before any separately approved real restore. This repository
change is not installed-host, Docker, ARM64 or #146 automatic-restart
qualification. The disposable resource identities are not authenticated
production storage authorities.

### Exact paired denial at the reconciled checkpoint

Read `report.json` → `enrolled_reader_pair` from the clean full-checkout
rehearsal above. The checkpoint is **after** matching both retained receipts
and **before** the first simulated recovery poll. Require all six legacy
fixture runs (completed/rebuildable, partial, never dispatched, previously
accepted, accepted after the snapshot, uncertain), prior credential pins
after rotation, both V3 dispositions, a member's recorded poll, all three
exports and all three catalog databases. Use the *same* locked enrolled
directory for every check. Missing Git objects fail the run; no fetch.

The current helper's `deploy` receives each local predecessor source identity
(`5d3c52e1`, `0bbfdb90`) and the reviewed candidate. Inputs are hashes of
verified source fixtures, **not** registry-image verification. Only host
ownership is simulated. The helper must refuse the enrolled epoch before
Docker inspection, mounting, writing overrides or spawning an image. No old
binary is run on the restored copy. The exact current `cutline.server` module
is additionally invoked with its normal native arguments in an isolated
child on that volume. Require the explicit hold diagnostic and exit 2 with
zero Store, SQLite, network, child or thread starts. Compare the entire
inventory before and after each denial; the external markers, reconciliation
and retained digest must still match. The unmarked positive control is
`test_restore_entry.RestoreEntry.test_unmarked_native_main_reaches_real_healthy_worker_cycle_with_in_process_wsgi`.
This pair is evidence of the designed denial, not service activation.
