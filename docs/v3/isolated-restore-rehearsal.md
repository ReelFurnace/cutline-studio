# Isolated backup, restore and receipt-reconciliation rehearsal

This increment implements the preparation scope of
[#109](https://github.com/ReelFurnace/cutline-studio/issues/109), with partial
evidence for [#76](https://github.com/ReelFurnace/cutline-studio/issues/76).
It operates only on a new synthetic fixture created by the command itself.
It does not open an existing application volume, deploy an image, install a host
helper, migrate user data, contact a provider or authorize paid generation.

The implementation uses the current `Studio`, `Tenants`, `Workspaces`, `Store`,
`V3Store`, `BudgetLedger`, `ProviderJournal`, `OmniAdapter`, legacy `Engine` and
`RecoveryCursor`, local media handlers and export readers. The restore is not a
second handwritten implementation of those state machines. Read-only inventory
and file-copy code is separate from application construction and reconciliation.

## Reproduce the exact candidate

Use a clean checkout, repository Python requirements, FFmpeg/FFprobe with the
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

Retain `report.json`, `retained-checkpoint.json`, `contract.json`, the complete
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

The destination must not already exist. An interruption leaves `RESTORE_HOLD.json`
and partial files; it does not produce `verified.json`. Retrying uses a new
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

`RESTORE_HOLD.json` is an evidence marker, not an application-wide authorization
mechanism. The rehearsal additionally keeps the real paid-generation flag off,
keeps unresolved runs held, and enables only explicit original-receipt recovery
under the current `recovery_only` database/worker fence. The tool never starts a
general service or removes the paid-activation hold. The current worker is tested
to reject a new paid step while still permitting original-receipt reads.

The current helper's actual read-only asset/review schema checks are exercised.
Its incompatible-fallback branch is called with host commands prohibited and
rejects the older capability before any host write. Its real idle check holds
the mixed dataset while accepted/uncertain work remains. Compatible current
readers then perform the supported roll-forward recovery. No destructive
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

After publication and independent review of the final source/evidence, these are
closure candidates for #109's **isolated rehearsal preparation** acceptance.
There is no claim of an executed production restore, installed host change or
production recovery objective. #76 remains partial: its complete legacy migration
classification, broad API/worker startup compatibility and any additional
manifest migration/adapter acceptance must be judged on that card's own evidence.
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
