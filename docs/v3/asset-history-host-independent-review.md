# Independent review: asset-history host compatibility

**Date:** 9 December 2026, Asia/Kolkata. **Verdict:** no unresolved blocking
finding for the explicitly scoped, source-only asset schema and image/epoch
increment. Independent review is complete; exact-candidate CI and integration
remain the release lead's gates. This is not completion of #76/#109's full
backup/restore rehearsal or authorization to install a helper, migrate user
data, enable paid work or deploy production.

## Candidate and independence

Reviewed commit: **`811772c6ef8d47923f1554645c3461f8cffcb282`**.
Tree: **`34aa67fa6b934aee2e9139eeefcb43469f4c9847`**.

The main review scope is schema preflight `53a596c` and host protocol/image/epoch
layer `811772c`, above quality-service integration `9fb3554` and continuity
cherry-picks `cb360f4`/`3db5c9c`. The relevant `asset_history.py`, `assets.py`,
`continuity.py` and `store.py` contents match the separately reviewed original
correction `12990be7`; I confirmed no diff for those files. They were not
silently reinterpreted as a new implementation.

I created an isolated review worktree at the frozen commit. Candidate production
files remain unchanged. This review adds only this report and one ordinary
first-epoch fallback regression. Every database/media/configuration fixture was
disposable. Docker invocation, registry access, readiness HTTP and paid
operations were mocked or absent. No earlier forensic scripts were rerun.

## Findings and verified boundaries

| Boundary | Independent conclusion and evidence |
|---|---|
| Exact asset storage shape | `_assert_asset_history` compares inert SQLite metadata with a fixed reviewed fingerprint. It covers `v3_assets`, both automatic unique indexes, `v3_asset_attempt`, UPDATE/DELETE guards and `v3_assets_no_replace_v1`. The seven-object expected shape agrees with the actual application-created schema. |
| Orphan and attached objects | Discovery includes every object attached to `v3_assets` and every `v3_asset*` name. An attached unknown index/trigger or orphan prefixed table/view/index/trigger fails. Missing/changed guards, a future guard name, altered table, missing index and partial graph/spending families remain held without repair. |
| Read-only preflight | The helper uses `mode=ro` and one explicit read transaction per discovered database. Tests retain asset/review history while forbidding application imports and host writes, and compare database/media bytes before and after. A legacy-only store does not gain an asset graph. |
| Existing safety gates | Legacy and V3 queue/claim states, accepted/uncertain spending, retained graph receipts, standalone provider journals, execution version and review-family fingerprint/scope/owners remain checked. A valid asset guard does not make an unresolved purchase idle. |
| Invocation compatibility | The workflow passes `--require-asset-history-v1`; the new helper refuses older protocols before reading a token. I also loaded the exact prior helper sources at `9fb3554` and `53a596c` locally and confirmed both refuse the new protocol before reading stdin, calling deploy/invoke or writing host configuration. |
| Image and source identity | The Dockerfile/workflow/helper agree on `io.reelfurnace.cutline.asset-history=1`. Incoming images require this plus existing admission and spending capabilities. The current reference must still resolve to the running image ID. Same-image requests check the supplied commit against the image revision and rerun the real storage/queue/receipt gate. |
| Protected epoch | `production/asset-history-v1` is separate from application data and must contain exactly `1` plus newline. Unknown content, incomplete spending epochs and an incompatible current/fallback image hold. A database-only restore cannot clear that host-side image constraint. A restored predecessor graph lacking the asset guard is refused without automatic upgrade. |
| First transition | The deploy entrypoint requires the existing container to be paid-off before registry activity. Under the admission fence, switch saves the capable paid-off override and activation hold, stops the predecessor, then persists the account/spending/asset epochs before launch. The actual incoming override contains all three paid-off flags; a saved fallback file alone is not the safety claim. |
| Failure and interruption | Supplied stop/launch/readiness interruptions and two real SIGKILL fixture cases preserve the capable paid-off state and epochs. A spending-only predecessor is not restarted after readiness failure. Same-image retries retain activation holds and refuse corrupt saved history. |
| Qualified fallback on first epoch | The added independent regression covers a predecessor that already has all capabilities but has no asset epoch yet. Incoming readiness fails; the helper restores that qualified predecessor with all paid flags off, retains the new epoch and activation marker, rechecks mounted fence/paid state/readiness, preserves runtime preferences, and still reports the original deployment failure. |

Expected asset fingerprint:
`84743db8db8dfb6554367274522ede50cea61169752f297d62fb2b540f82a4da`.
The existing review fingerprint remains
`b3c306052e586be0cb1aa3a70c946edb62fe67990e3dc3613398377838255f04`.

The two prior-helper source byte hashes used for the ordinary protocol check
were:

| Source revision | SHA-256 of `deploy/node404/deploy-cutline` |
|---|---|
| `9fb3554` | `ce1c1fbb94bc673f72ce9347fc53bf3989fdce717c87ef80596e6ae03d32f03a` |
| `53a596c` | `6c751f07895ea58ea7e8bf3d3889730ee571ccc5eba8b5d2f57f0733eee97dce` |

That check invoked only the old `main()` protocol rejection with unusable stdin
and mocked deploy/invoke/write functions. It did not run an old helper against
a host or user data.

## Validation performed independently

| Group | Result |
|---|---|
| Supplied release/schema/epoch, asset-history/read-policy, runtime and continuity tests, plus three specified deployment interruption regressions | **129 tests passed in 8.635 seconds** |
| Added ordinary first-epoch compatible-fallback regression | **1 test passed in 0.004 seconds** |
| Exact prior-helper protocol checks | Both prior source versions refused before token read or dispatch |
| Helper/test Python syntax, workflow YAML parse, `git diff --check` | Passed |

The 129-test command was:

```sh
PYTHONPATH=/workspace/scratch/29c524217619/cutline-test-deps:tests \
python -m unittest \
  test_release_asset_epoch test_release_asset_history \
  test_release_review_history test_release_budget_contract \
  test_release_deploy test_release_admission \
  test_v3_asset_history test_v3_asset_read_policy \
  test_v3_runtime test_v3_continuity \
  test_budget_contract_review.BudgetContractBoundaryReview.test_sigkill_before_incoming_start_keeps_only_capable_paused_override \
  test_budget_contract_review.BudgetContractBoundaryReview.test_sigkill_after_first_launch_cannot_leave_paid_incoming_configuration \
  test_budget_contract_review.BudgetContractBoundaryReview.test_unknown_activation_hold_cannot_be_reset_by_first_transition -v
```

The added regression is
`test_release_asset_host_review.AssetHostBoundaryReview.test_first_epoch_fallback_to_capable_predecessor_retains_paid_hold`.
These are **130 distinct unittest cases**; the two prior-helper checks are
reported separately rather than inflating that count. The author’s additional
64 quality-service/API/media-route tests were not rerun or represented as new
independent execution in this focused host review.

## Remaining limits and board interpretation

The helper checks recognized storage metadata, capability labels, queue state
and protected history. It does not authenticate arbitrary image-label authors,
restrain a root operator using an old entrypoint, read every artifact byte,
reconstruct a missing catalog/workspace, or detect every complete older backup
that already carries valid contract metadata. It also cannot infer accepted
external operations created after a backup. Those limits are recorded in the
candidate runbook and remain substantive restore/reconciliation work.

Existing predecessor graphs require the separate explicit inventory-pinned
offline upgrade; preflight never performs it. Installing the reviewed helper,
retiring older deployment entrypoints, preserving the host configuration,
qualifying actual image/tool builds and executing any operational activation
remain separate controlled actions. No cloud account, registry, host or live
provider was accessed here.

The active #109 workstream may integrate this independently reviewed increment
after its exact CI gate. **Keep #109 open** for the full isolated consistent
backup/restore drill, catalog/media inventory, post-backup receipt/accounting
reconciliation, measured recovery boundary/time and restored-export checks.
#76's broader migration/compatibility acceptance likewise remains partial;
this review does not convert it to Done.
