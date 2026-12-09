# Independent review: V3 execution, costing, workspace names and admission

Date: 9 December 2026 (Asia/Calcutta)

## Verdict and exact candidates

The original execution candidate **`3a37f7ef5101040c620f14b5eb271406bc14711e`** had three concrete defects: a legacy-name migration that could prevent account startup, an output-completion method that accepted an unrelated asset, and an underquote for a tariff with an unaligned minimum. Those defects were reported promptly with local reproducers.

All three are **resolved and independently verified** in **`39304132a8cdffe93459f2f33eabffa145a3dd80`**. The fixes arrived through `d8478a1` and `3930413`. The additional admission implementation from `fd897d8` was reviewed at that same frozen candidate. I found **no unresolved blocking defect in the reviewed scope at `3930413`**.

This supports integration of this scope into development, subject to combined-tree CI and review of the later worker/HTTP/media changes. It is **not production-release approval, live-provider qualification, or approval of code added after `3930413`**. The reviewed V3 API is still a service layer rather than a wired HTTP surface, and paid V3 dispatch remains disabled.

Review isolation: the first candidate was examined in the detached worktree `/workspace/scratch/29c524217619/cutline-execution-review`; fixes and admission were examined in `/workspace/scratch/29c524217619/cutline-admission-review`. Product code was not edited. Later uncommitted changes in the integration worktree were excluded. All probes used temporary local databases and synthetic bytes; no provider or other external calls were made.

## Findings and resolution

### R1 — Generated migration names can collide with a legitimate legacy name

**Priority:** P1, account availability during migration. **Original location:** `cutline/workspaces.py`, `Workspaces._migrate_names`, original lines 79–90.

The original migration checked whether a normalized legacy name had already been used, then added the workspace ID once. It did not check whether that generated spelling was itself occupied. Legacy visible settings names can legitimately differ from the old unique catalog names, which is the reason this migration exists.

Minimal setup:

| Workspace | Legacy catalog name | Visible settings name |
| --- | --- | --- |
| `default` | `ReelFurnace` | `Foo` |
| `aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa` | `Old A` | `Foo (bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb)` |
| `bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb` | `Old B` | `Foo` |

Constructing `Workspaces(root)` produced `sqlite3.IntegrityError: UNIQUE constraint failed: owner_workspaces.name`. The initialization transaction rolled back, so the account could not start with that valid legacy data.

**Resolution:** the migration now gathers original normalized names before allocating repairs, reserves those original spellings, and increments a deterministic suffix until it is absent from both original and already allocated names. This also avoids taking a valid name from a workspace visited later. The regression covers the naturally suffixed name appearing both before and after the duplicate in catalog order, and confirms restart stability. Independently rerun successfully at `3930413`.

### R2 — A valid claim could be completed with an unrelated, unbound asset

**Priority:** P1 for the execution integrity contract; this was an internal persistence boundary defect, not a demonstrated public HTTP exploit. **Original location:** `cutline/v3/store.py`, `V3Store.complete`, original lines 367–385.

The original completion method checked the asset's media kind, saved hash and current fencing token, but did not bind the output to the immutable node request. A correct claim for `video:shot_0` could complete using a local `owned_import` asset named `unrelated_asset`, with no producer attempt and no explicit asset binding. `artifact_for_run(run_id, 'shot_0')` then returned that unrelated revision.

Minimal sequence: compile the two-shot manifest; create its run; call `claim_next`; ingest any synthetic video-kind bytes with valid persistence-test metadata and no producer; call `complete(claim, unrelated.revision_id)`. The original code accepted the result. Same-kind output from another node or another run was vulnerable to the same missing association check.

**Resolution:** completion now permits only either the exact `source_revision_id` explicitly bound in the immutable node request, or an asset with the expected logical asset ID and producer node whose attempt matches this run, node, materialized request digest and execution revision. The latter intentionally permits a prior interrupted attempt's registered output when the request is unchanged. This retains crash recovery without regeneration.

The stale-claim regression previously used an unbound imported asset as its successful current output, inadvertently encoding the gap. Its setup now attributes that output to the current attempt. Independently verified rejection of unbound, other-node and other-run output, stale-token rejection, exact explicit binding reuse, and registered-before-completion recovery at `3930413`.

### R3 — Billing minimum was applied after increment rounding

**Priority:** P2 for the generic quote implementation; no current paid overspend was demonstrated because V3 live dispatch and a qualified live tariff are absent. **Original location:** `cutline/v3/costing.py`, `Tariff.amount`, original lines 72–77.

`Tariff('t', 'r', 'seconds', 10000, increment=30, minimum_units=31, evidence_ref='test:pricing').amount(1)` returned **310000 microusd**, representing 31 units. That quantity was outside the tariff's 30-unit billing grid. For a minimum that must also obey the increment, 60 units and **600000 microusd** are required.

**Resolution:** apply `max(quantity, minimum_units)` first, then round that quantity upward to the increment. The new regression checks both the unaligned minimum and a requested quantity above it. Independently rerun successfully at `3930413`. Integer pricing remains independent of ambient Decimal precision, rounding and traps.

## Admission extension reviewed at `3930413`

Files reviewed include `cutline/admission.py`, the changes in `cutline/public_accounts.py` and `cutline/server.py`, the Create recovery changes in `web/studio.js`, and the related transaction-timeout change in `cutline/db.py`.

The capacity ledger serializes cooperating admission writers with a persistent file lock, records a pending slot before changing a workspace queue, and retains conservative capacity when an already indexed workspace is unavailable. An absent local commit can become a definitive non-admission only after an exclusive writer fence and a readable workspace snapshot. A local commit whose acknowledgement was lost is adopted using the original scoped submission ID. Missing authority tables or a mismatched marker cannot silently become a new empty capacity index.

The API response distinguishes unknown outcomes from durable rejection. The browser clears its saved submission only for a matching request/workspace and a terminal rejection carrying `safe_to_start_new=true`. Scope and payload changes cannot silently reuse an old request ID. This directly addresses the earlier recovery behavior that could strand users after a definitive pre-insert rejection.

**Additional independent probe:** instantiated two separate `Studio`/`AdmissionIndex` objects against the same temporary authority database, concurrently submitted from different authenticated test accounts with global capacity set to one, and observed statuses **[201, 409]** with exactly **one** durable active/pending slot. This exercises the file-lock boundary across separate index instances, beyond an in-object thread lock.

**Focused recovery verification:** independently reran crash before local commit, crash after local commit, missing tenant with healthy-account admission and retained capacity, and missing-index non-recreation. All four passed. Existing tests were read for same-ID races, cross-account isolation, terminal rejection and lookup while an initial writer remains in flight; I did not repeat the entire suite.

No additional blocking admission defect was confirmed in this scope.

## Other reviewed invariants

- **Budget authority:** the permanent shared `all_exposure` view includes V3 spending. Reservation and reconciliation acquire the account guard before the write transaction. Reserved exposure remains counted across billing windows. A recorded amount above the authorized maximum places an account-wide hold that is observed from other workspaces. Idempotent reservation replay does not grant another dispatch permit.
- **Settlement:** uncertain submission retains its liability. A committed dispatch intent cannot be released using local absence alone. Receipt replacement is rejected. Settlement requires versioned, append-only evidence; operator correction is explicit. The current reconciliation method is an internal trusted-operator operation, not a public arbitrary-settlement endpoint.
- **Execution:** the immutable execution revision binds trusted scope, manifest, graph, capability revisions and limits. Materialized attempts include resolved ancestor asset hashes and metadata digests. Claim generations prevent stale completion. Local retries have a durable attempt ceiling, while accepted/uncertain provider-boundary simulations do not create a fresh submission automatically.
- **Assets:** server-created revision paths, regular-file checks, byte limits, immutable database rows and checksum verification protect the stored asset boundary. Internal trusted handlers provide measured metadata; the asset persistence module alone is not a media-decoding or quality validator.
- **Service API:** strict JSON rejects duplicate keys, nonfinite numbers, invalid Unicode, excessive depth and oversized bodies. Server-owned profiles and authenticated `TrustedScope` are required; public payloads cannot supply paths, credentials, capabilities, measured metadata or live execution authorization. Preview is distinct from admission. Runs and exports remain workspace scoped, and public responses omit private artifact paths and provider receipts.
- **Workspace naming:** catalog authority, Unicode normalization, uniqueness and a settings journal replace independently changing display names. `Store.create` applies pending settings before taking the run's creative snapshot. The journal recovery case was checked in code and existing regression coverage.

## Verification record

| Candidate | Independent activity | Outcome |
| --- | --- | --- |
| `3a37f7ef5101040c620f14b5eb271406bc14711e` | Three targeted adversarial probes | R1, R2 and R3 reproduced |
| `39304132a8cdffe93459f2f33eabffa145a3dd80` | Review of all three corrective patches | Fixes match the intended invariants |
| `39304132a8cdffe93459f2f33eabffa145a3dd80` | Six focused fix/reuse/fencing regressions | 6 passed |
| `39304132a8cdffe93459f2f33eabffa145a3dd80` | Separate-index concurrent admission probe | One winner, one rejection, one occupied slot |
| `39304132a8cdffe93459f2f33eabffa145a3dd80` | Four focused admission recovery regressions | 4 passed |

These are scoped independent checks, not a substitute for the integrator's full suite or CI. No Docker, paid generation, actual provider polling, real credential rotation, media-quality qualification or deployment test was performed during this review.

## Required integration boundaries and residual limitations

At this reviewed SHA, the legacy worker loop still awaits the later supervisor change that consults the shared admission authority and preserves its global dispatch fence. V3 capacity snapshots must be registered before bootstrap or refresh encounters a V3 queue; the implementation correctly fails closed if that reconciler is absent. The later HTTP wiring must retain authentication, workspace binding, origin checks, bounded input reading, shared admission and scoped artifact delivery. Those changes require their own exact-candidate review.

The renderer, real MP4 validation and later supervisor implementation were not included in this assignment's reviewed extension. The legacy prompt-contract consolidation between the two SHAs was visible in the diff but was not independently requalified here. Paid provider adapters, pricing evidence, account qualification, quality evidence, audited discrepancy-hold resolution and rollback admission fencing remain separate release work. Existing clear `production_qualified=false` and disabled live dispatch must remain until those gates have evidence.
