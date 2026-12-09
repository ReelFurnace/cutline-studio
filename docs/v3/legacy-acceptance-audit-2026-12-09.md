# Legacy recovery acceptance audit — 9 December 2026

## Scope and evidence identity

This audit compares the current bodies of GitHub issues #65–#69 (read from GitHub on 9 December 2026) with local source candidate `e9aaef5` and fixture correction `5e6b96a0619f77a1c513984697c56ad019cae37c`. The latter changes tests only; it does not change a production predicate or relax a gate. The subsequent offline follow-up adds nine migration/process-termination regressions without changing production code. These source changes were not yet published or verified by exact-candidate hosted CI at the time of this audit. No issue is closed by this document.

The completed focused command was:

```sh
PYTHONPATH=/workspace/scratch/29c524217619/cutline-test-deps:tests \
  python -m unittest test_account_budget test_storyboard_review \
  test_provider_failures test_run_actions test_worker_supervisor \
  test_admission_recovery test_release_admission -v
```

Result: **51 tests passed in 7.152 seconds**. The initial estimate of 56 tests was incorrect; 51 is the observed final count. `python tests/run-create-recovery.py` also exited successfully and printed nine PASS groups. That command runs Node DOM/handler harnesses, with the Create recovery harness talking to a real local WSGI service. It is not a browser-engine or assistive-technology session.

The three corrected fixtures now use named catalog columns, the structured saved-run action response, and an authenticated GET of the current replacement quote on a run with an original pinned offline key. The billing-rejection test still verifies unauthenticated rejection, explicit confirmation, exact replacement kind and ceiling, cap refusal, one replacement only, and retained original exposure.

Earlier independent reports `v3_execution_review.md` and `v3_media_boundary_review.md` cover relevant earlier source revisions, including resolution of the workspace migration collision and review of admission and pinned run actions. Their conclusions do not automatically approve later supervisor changes or the eventual combined published tree.

## Recommended board disposition

| Issue | Assessment at this candidate | Next board action after publication |
| --- | --- | --- |
| [#65](https://github.com/ReelFurnace/cutline-studio/issues/65) Create recovery | Implementation and listed offline acceptance behaviors have evidence. | In Review; closure candidate after exact-candidate CI, independent review and linked closure record. |
| [#66](https://github.com/ReelFurnace/cutline-studio/issues/66) Original-pin actions | API, engine and DOM-handler behavior has evidence. Requested accessibility interaction and attached state examples remain incomplete. | QA or In Review; keep open until remaining evidence is attached. |
| [#67](https://github.com/ReelFurnace/cutline-studio/issues/67) Durable global admission | The follow-up adds populated bootstrap, interrupted initialization/confirmation, and mismatch-refusal evidence to the existing availability/concurrency tests. | In Review; closure candidate after exact-candidate CI, independent review and linked migration evidence. |
| [#68](https://github.com/ReelFurnace/cutline-studio/issues/68) Worker isolation | The actual supervisor loop covers the specified failure, recovery, fairness and fence scenarios. | In Review; closure candidate after the supervisor's independent review and exact-candidate CI. |
| [#69](https://github.com/ReelFurnace/cutline-studio/issues/69) Workspace names | Persistence/API/concurrency, actual process termination and full retained-reference evidence now exist. The browser interaction record remains incomplete. | QA; keep open until browser evidence and exact-candidate review/CI are attached. |

These are recommendations, not native project mutations. Production deployment, paid qualification and broader V3 release gates remain separate from closing a bounded legacy defect.

## #65 — authoritative Create recovery

Source: `cutline/admission.py`, `cutline/server.py`, `web/studio.js`; design and retention policy: `docs/legacy-recovery.md`.

The root admission index keys outcomes by account, workspace and request ID and stores a payload digest. An indefinitely retained terminal non-admission is immutable. A process-shared writer fence serializes the root reservation, workspace commit and result reconciliation. An unavailable workspace is not proof that the original request never committed.

`tests/test_admission_recovery.py` checks actual WSGI admission routes:

- Definitive 409 and 400 responses return authoritative non-admission; replay cannot revive that ID, while a fresh corrected request admits once.
- Twelve concurrent same-ID requests converge on one run. Changed payload conflicts, and restart/retry returns the original run.
- Lookup while a delayed first writer is in flight returns unknown with `safe_to_start_new=false`; it cannot fence that writer or start duplicate work.
- Interruptions before and after the local commit preserve conservative capacity and either prove non-admission under the writer fence or recover the original run.
- Cross-account reuse of a request ID reveals no original run.

`tests/create-recovery.cjs` checks the production client handlers: only the matching scoped authoritative rejection frees a draft; correction clears approval and requires a fresh explicit approval; ambiguous 409 and lookup miss preserve identity; changed input cannot silently reuse unknown intent; delayed old-scope success cannot navigate a new account/workspace. A lost success response and page reload are exercised against the local service. Server concurrency covers duplicated-ID requests even though this harness does not drive two real browser tabs.

No code gap was established in the issue's listed offline acceptance cases. Attach the published PR, exact source/CI identity, independent review and this evidence before checking the closure record. Real provider traffic is unnecessary for this defect.

## #66 — original-pin recovery actions

Source: `cutline/actions.py`, `cutline/db.py`, `cutline/server.py`, `web/studio.js`.

The server returns eligibility, stable reason codes, explanatory text, action kind and a revision digest. Polling, local rebuilding and continued purchases are separate decisions. The original credential and model configuration are loaded for each run; a new current key is not substituted. The mutation rechecks its revision and original pin. Poll/local actions persist `recovery_only`; both application dispatch and database triggers prevent new reservations or dispatch while it is set. Replacement requires the current quote and explicit confirmation.

Seven `test_run_actions.py` cases exercise actual API actions and `Engine.tick`: removal of the current key, loss of the original pin despite a new current key, global pause, local rebuilding with no key, stale poll-to-continue action revision, explicit paid replacement, and cross-account denial. The provider regression now reads the public quote through authenticated GET and verifies preserved exposure after one permitted replacement.

The Node run-action harness verifies that current-key readiness does not hide or recreate the original poll button, that status uses `role=status` and `aria-live=polite`, and that merely opening a quote does not send a purchase request. It invokes handlers directly. A native button type assertion is useful but does not establish a real keyboard or screen-reader interaction.

Before closure:

1. Attach a redacted observed before/after record for current-key removal and original-pin loss, including action kind, eligibility, reason, original receipt retention, exposure and dispatch count. Existing test assertions support these behaviors, but the requested example is not yet attached to the issue.
2. Exercise the run-detail flow reached from Create, Runs and Library in a browser. Verify keyboard activation, focus retention and announced unavailability/recovery text. Record any assistive-technology limitation explicitly.
3. Attach exact-candidate CI and independent review. Keep real paid retry qualification separate.

## #67 — authoritative global capacity

Source: `cutline/admission.py`, `cutline/public_accounts.py`, versioned queue registration in `cutline/v3/integration.py`; maintenance/repair policy: `docs/legacy-recovery.md`.

The durable capacity index retains pending reservations and held accepted/dispatching/uncertain work. It is separate from the financial ledger. Initialization requires a complete readable snapshot. After initialization, a missing tenant keeps its established occupied slots; healthy tenants can consume only the remaining proved capacity. Root marker/table/trigger loss and unsupported queue contracts fail closed. The documented repair procedure requires maintenance fencing and restoration of consistent history; there is no automatic index reset that discards unknown exposure or tombstones.

Observed focused tests cover missing A with successful B and refused C at the global ceiling, retention across restart, concurrent account admission at the exact limit, interruption before local commit, interruption after local commit, and missing-index refusal. `test_worker_supervisor.py` also proves that an untracked post-migration run stops the global worker. Account-budget tests separately preserve unavailable ledger holds; queue slots are not a substitute for financial exposure.

The first pass identified the following completion evidence. Items 1–4 are now exercised by `tests/test_admission_migration.py`; item 5 remains a publication/review gate:

1. Start with populated legacy databases before authority initialization: queued, running, completed and held accepted/uncertain work across accounts/workspaces. Show complete backfill, original request/digest preservation and conservative slot counts. An empty initial service followed by new Create requests is not that migration fixture.
2. Make one database unreadable during first bootstrap and show that the authority remains unready; restore it and demonstrate an idempotent complete bootstrap. Later tenant outage is already tested.
3. Inject interruption after slot confirmation but before the final admitted-outcome write, and at the initial marker/table installation boundary. Existing tests cover the two sides of the workspace commit, not every persistence boundary named by the issue.
4. Exercise explicit mismatches, such as a terminally rejected request with committed work or an inconsistent submission digest, and confirm reconciliation holds without erasing slots/history. Source contains these checks; current targeted tests do not establish each path.
5. Link a redacted migration report, reviewed data model and exact-candidate CI. These offline fixtures do not authorize a production outage or ledger repair.

All six new admission-migration cases passed. The populated fixture also retries original default-workspace requests through the actual WSGI route and obtains their original run IDs. No confirmed product defect was found and no production safety predicate was weakened.

## #68 — workspace-local worker failure isolation

Source: `cutline/worker_supervisor.py`, `cutline/engine.py`, service integration in `cutline/server.py` and `cutline/v3/integration.py`.

Nine supervisor cases invoke the production `Supervisor.serve` loop. The open, claim and run-read cases inject failures for A, require B to reach review before restoring A, then resume A's original accepted receipt exactly once without another submission. They check retained receipt ID and one budget record. Durable health events record `deferred` then `recovered`; private exception details are absent from logs.

Other cases establish persisted bounded retry delay across supervisor restart, healthy progress despite a real SQLite writer lock, overlapping-worker refusal, and worker-fence/global-authority loss between two stages of the same engine tick. The second paid stage cannot dispatch. The untracked post-migration queue case stops globally.

Representative diagnostic from the completed local run:

```text
WARNING:root:Generation workspace deferred (DATABASE_UNAVAILABLE); retry in at most 3 seconds
ERROR:root:Generation worker stopped (AUTHORITY_UNAVAILABLE)
```

These lines show safe categories and bounded delay; they do not disclose account names, database paths or provider credentials. The code persists per-workspace retry state, caps delay at 60 seconds and rotates workspace visit order. Accepted/uncertain steps are not reset to ready during recovery.

The specified offline acceptance behaviors have direct evidence. The earlier independent media report explicitly excluded the supervisor; obtain its current review and exact-candidate CI before closure. Production outage simulation is neither needed nor authorized by closing this defect.

## #69 — authoritative workspace naming

Source: `cutline/workspaces.py`, `cutline/db.py`, `web/settings.js`; normalization and repair policy: `docs/legacy-recovery.md`.

The account catalog owns display names and normalized keys. Display text uses NFC with trimmed/collapsed whitespace; uniqueness applies Unicode casefold followed by NFC within one account. The default workspace is renameable; immutable IDs remain routing keys. A catalog transaction commits both the name and a versioned settings journal. Cache application and journal removal are separate, replayable steps rather than a claimed cross-database atomic update.

The six existing workspace-name tests cover actual settings/list routes, Unicode equivalents, case-only edits, reuse of the previous name, concurrent collision refusal, cross-account duplicates, default policy, legacy-visible-name adoption, deterministic duplicate reports, generated-suffix collisions and restart stability. The cache-write interruption fixture raises `OSError`, reconstructs the catalog and verifies retained run ID and journal recovery.

The first pass identified these completion items. Items 1 and 2 now have actual process-termination and retained-reference evidence in `tests/test_workspace_name_crashes.py`; items 3 and 4 remain open:

1. Replace or supplement the simulated write exception with a subprocess terminated after durable catalog/journal commit and before cache application. Also cover termination after cache commit and before journal removal. Confirm restart replays the exact committed settings once in effect.
2. Retain a run with an original credential-version reference and an immutable asset checksum in that fixture. Assert those references, workspace IDs and artifact locations are unchanged by migration/rename/restart. Current coverage explicitly verifies a run ID but not all requested retained references.
3. Attach a browser rename/reload/list walkthrough using the production Settings handler, including the picker and current form display, old-name reuse and useful duplicate feedback. The handler updates the picker from the returned authoritative name; current route assertions do not execute that interaction in a browser.
4. Attach the migration report and independent review to the issue with exact published candidate/CI evidence. The earlier migration-suffix finding was fixed and independently rechecked; preserve that regression.

The process tests launch an actual child interpreter, pause after a durable journal or cache commit, and terminate it with SIGKILL. They confirm the expected cache/journal state on disk before restart. Normal `Store.create` applies the pending settings after restart; another reopening does not change the original run, submitted request ID, encrypted credential versions/models, provider receipt, budget records, asset pathname, bytes or inode. A separate collision-migration fixture preserves the same retained references. The asset bytes are explicitly an identity fixture, not a claim of decoded media quality.

## Completed offline follow-up

The combined follow-up command was:

```sh
PYTHONPATH=/workspace/scratch/29c524217619/cutline-test-deps:tests \
  python -m unittest test_admission_migration test_admission_recovery \
  test_workspace_names test_workspace_name_crashes test_account_budget \
  test_worker_supervisor -v
```

Result: **40 tests passed in 6.738 seconds**, including all nine new cases. The nine additions are six admission migration/persistence cases and three workspace-name process/migration cases. Existing admission, name, account-budget and actual supervisor regressions passed alongside them. No provider request, deployment, production mutation or real paid retry was made. The browser rename/accessibility evidence remains with the UI verification workstream.
