# Development integration and legacy PR review

Date: 9 December 2026 (Asia/Calcutta). Independent reviewer. GitHub access was read-only; no provider calls, browser actions, merges or deployment actions were performed by this reviewer.

## 1. PR #125: development integration verdict

**Approved for integration into development under the user's new authorization. The previous no-blocker assessment still holds for the isolated foundation.** This extends the earlier draft-publication recommendation to development integration; it does not certify production video quality or approve a production deployment.

Freshly inspected [PR #125](https://github.com/ReelFurnace/cutline-studio/pull/125) at exact published head `c8f4eb3ce07a477535a824978ee1f3ca6423ad41`, tree `6d402a43434d3c82d008f45ef1fd168d5d831753`, parent `7d4911ee335c86933289ed2e15ee16c059f35253`. The tree matches local `a2e389ea1e34c75af1c97873804a6fcb32a43cbf`. Differences from the previously frozen/reviewed code candidate `ff4c3454dcca0c1401ab13f3d5a8269065174696` are review documentation and documentation navigation only; no implementation/test/corpus changes were introduced.

Fresh remote evidence:

- Push verification [run 157](https://github.com/ReelFurnace/cutline-studio/actions/runs/48138983955) and PR verification [run 158](https://github.com/ReelFurnace/cutline-studio/actions/runs/48139066149) both completed successfully for the exact head.
- PR job steps explicitly passed Python/JavaScript syntax, full unit tests, recovery checks, Docker Compose configuration and image build.
- No submitted reviews or inline review threads were present. The sole conversation comment records the earlier evidence and introduces no new finding.
- One nonfailing CI warning was inspected in the job log: checkout v4 and setup-python v5 target deprecated Node 20 and are being run on Node 24. Update/pin supported actions in a separate reviewed workflow-maintenance change; this does not block the foundation integration.

The integration criteria sent to the lead were: initialize development at the reviewed main baseline or review/test any changed combined tree; retarget the PR; update obsolete draft/no-merge instructions to reflect the new authorization; merge using the exact expected head; and verify the resulting development CI.

After the lead performed that work, a read-only branch query independently confirmed development at `3df9de3f4c256ad00bf16a98b2e836af36b7777c` with tree `6d402a43434d3c82d008f45ef1fd168d5d831753`, identical to the reviewed publication. The post-merge development CI is a separate check, not implied by the preceding head checks.

### Deployment boundary

The inspected main deployment workflow is gated to a successful verification **push on main**, or a manual dispatch on main, with additional repository/ref checks. The verification workflow runs for pushes and PRs generally. A development merge therefore runs verification but does not activate the existing deployment path.

Main was observed at `7d4911ee335c86933289ed2e15ee16c059f35253` and unprotected. Development is also unprotected. Branch names alone are not promotion or authorization controls. The lead reports staging and production were initialized at that main baseline without deployment. A future production-branch workflow needs its own reviewed promotion, compatibility and rollback design; do not silently treat branch creation as that design.

## 2. Current legacy PR inventory

These are fresh read-only observations, not assumptions carried forward from the old review. All four PRs remain open at the heads below. All currently have successful PR verification runs. No inline review threads were present; the existing conversation/review findings remain relevant as described below.

| PR | Exact current head and target | Current head CI | Integration disposition |
| --- | --- | --- | --- |
| [#26](https://github.com/ReelFurnace/cutline-studio/pull/26) | `c71fbf53f56ca3948c9acb6d611bf424003432bb`; main | [48042024802](https://github.com/ReelFurnace/cutline-studio/actions/runs/48042024802), success | Retain; prepare/review the combined development candidate. |
| [#29](https://github.com/ReelFurnace/cutline-studio/pull/29) | `08018f4461a3f8a86a594dde71b8b4df9cf6fc4d`; main | [48050409548](https://github.com/ReelFurnace/cutline-studio/actions/runs/48050409548), success | Consolidate unique fixes and regressions with #30; preserve persisted error compatibility. |
| [#30](https://github.com/ReelFurnace/cutline-studio/pull/30) | `b20c454ccaf8d1719449aa6c47853182835fd5d0`; main, draft | [48054973238](https://github.com/ReelFurnace/cutline-studio/actions/runs/48054973238), success | Retain useful parser/hygiene/legacy-recovery changes in a reviewed consolidation; keep V3 architecture separate. |
| [#31](https://github.com/ReelFurnace/cutline-studio/pull/31) | `88008eaac8b2a397702ebb04c60ef46609449e88`; stacked on #30 at `b20c454…`, draft | [48055720836](https://github.com/ReelFurnace/cutline-studio/actions/runs/48055720836), success | Supersede the implementation with V3 duration, execution and rollback work; preserve requirements and useful tests. |

The #26 metadata still records its older base `d96264e7136bc4cb58c4dadce5f33fdc79651a34`. Current main is the later `7d4911…` commit. Do not use a stored PR base field as a substitute for checking the actual integration base. None of these individual green checks proves the eventual combined development tree.

## 3. Concrete consolidation decisions

### #26 — retain stable Library pagination and export clarity

Inspected all production changes and added regressions. `Store.library_page` uses `(created,rowid)` descending cursor order, limits each page to 30 with an extra-row continuation check, and resolves the marker in the current workspace database. The route validates the marker; the browser appends results, preserves loaded rows on a later-page failure, retries the same cursor and restores focus to the first added result. The export changes clarify clean MP4, preview captions, VTT and burned-in captions without enabling YouTube publishing.

**No blocking code defect was found in this patch; recommend development merge after the combined candidate passes current CI.** The added API test exercises 62 finished runs with a shared timestamp, three pages and a cross-account marker rejection. The browser-code test exercises failed-page retention, double-click suppression, retry and focus. Before development merge, apply/rebase onto the current development tree and run the full combined verification and recovery harness. The previous review's real-browser MP4/VTT/burned-in export check remains release acceptance evidence; it need not delay this development-only integration because this patch changes export explanatory copy rather than export generation. Preserve these behaviors when V3 adds a new run model.

### #29/#30 — consolidate shared improvements and exact persisted reasons

The useful overlap is field descriptions derived from validator bounds, safe whitespace handling, actionable nonleaky failures, stricter new-output JSON/text validation and protection of saved legacy render pairs. Avoid sequentially merging competing rewrites of `providers.py`, `media.py` and the retry allowlist.

**Concrete compatibility gap:** #29 persists the exact reason `Gemini did not return exactly four storyboard beats.` in `SCRIPT_FIELD_FAILURES['beats']`. #30 replaces that field with `shape` and does not retain the former reason in `SCRIPT_OUTPUT_RETRY_REASONS`. `rejected_for_replacement` and replacement classification depend on exact persisted reasons. If a #29 artifact exists, moving to #30 can remove its otherwise legitimate one-replacement path.

The consolidation should retain both historical and current shape reasons explicitly, without broad prefix matching. Add an upgrade regression using a stored rejected script with each reason; assert one eligible replacement, preserved original exposure, a second replacement refusal, and continued refusal for safety, arbitrary provider errors and uncertain submissions. This remains useful even if #29 was never deployed by the present session because existing saved artifacts must be handled explicitly.

**Do not restate the old partial-repetition comment as a blanket P1 defect.** At the current #30 head, `has_progression` rejects only an entirely identical sequence; the README and prompt explicitly allow partial or purposeful repetition and describe word counts as guidance. Three identical lines plus one different line pass, but that fact alone does not establish accidental duplication or a spending-safety failure. The accepted V3 replacement uses explicit `repeat_of`/`repeat_reason`, event purpose and independent review. Keep the legacy heuristic's limitations documented; do not add a blanket word-count or repeated-text rejection that breaks legitimate narration/refrains.

The exact-four schema, global subject/world anchors, per-beat audio and four-phase narrator directions are legacy constraints. They must not become the V3 contract. Preserve strict parsing and hygiene where useful without recompiling already purchased legacy artifacts or presenting hand-authored benchmarks as live model-quality evidence.

### #31 — supersede the old queue migration and duration-derived count

The following concerns remain visible in the exact current patch; they were source-reconfirmed here, not newly exercised in a full mixed-version runtime:

1. **Rollback can poison queue progress.** The unconditional schema migration installs `duration_plan_worker_contract`, which aborts a state change to running without incrementing `duration_claim`. The old `Engine.tick` selects the oldest queued row and issues that update before entering its per-run try block. Its supervisor has a single outer exception handler and exits on that failure. This is a fail-closed spending fence with an availability failure, not a demonstrated budget bypass. The new V3 design must use explicit supported-version routing/queue separation and an enforceable drain/hold/reconciler strategy, while retaining all exposure in account-wide accounting.
2. **Admission is a lower bound and can strand paid prerequisites.** `plan_duration(45,430,script_cents=10,voice_cents=10,video_cents_per_second=8)` chooses six beats and a 430-cent lower bound. Six measured 7.5-second passages need six 8-second provider clips: 10 + 60 + 48×8 = 454 cents. Existing later checks protect the cap but can hold after script/narration were purchased. The V3 executable quote must price rounded requests and prerequisite/repair exposure before dispatch, with explicit uncertainty and headroom; the draft subtotal cannot be promoted into a reservation.
3. **Creative count is still duration-derived.** `beats=max(4,ceil(minimum_seconds/8))` pins a universal pattern and retains voice/shot coupling. Preserve optional minimum semantics and measured timing tests, but replace this planner with event-led coverage and independent tracks.
4. **Browser minimum is not optional when enabled.** A fresh submission includes the field whenever the flag is enabled, and the field defaults to 30; omission remains available only to API callers. Preserve a real per-run opt-out in the V3 product flow and test pending-request identity across flag/preference changes.
5. **Inherited narrator wording remains fixed at four clips.** Make future execution narration count-neutral; do not copy this legacy prompt into variable-length work.

Retain the requirement that a floor is not a maximum, original spoken timing is preserved, unsupported/unaffordable plans hold before dependent purchases, and paid artifacts remain recoverable. Retain useful measured-duration/FFmpeg examples as clearly labeled synthetic evidence. A green CI run on the old feature does not resolve its operational or architecture limitations.

## 4. Existing application defects: current-source confirmation and priority

Freshly read #28, #65–#70 and #28's comment, then inspected the corresponding current implementation. The legacy files are unchanged by #125. All six umbrella findings still have an implementation basis; none is closed by the foundation.

| Priority / owner issue | Current implementation evidence | Required next outcome |
| --- | --- | --- |
| P1 [#65](https://github.com/ReelFurnace/cutline-studio/issues/65), Create recovery | `Tenants.admit` can reject before insertion with 409; `web/studio.js` clears a fresh pending submission only on 400 or acknowledgement. A null lookup preserves the pending identity and changed input is blocked. | Durable authoritative admission/non-admission state and a terminal fence, joined with the client state machine. Preserve same-ID recovery while an outcome is unknown; never infer safety from a null lookup or any 409 alone. |
| P1 [#66](https://github.com/ReelFurnace/cutline-studio/issues/66), saved-run actions | `render` gates Resume/replacement on workspace `liveEnabled`; the backend resume/replacement route instead recognizes admitted runs and uses original credential pins. | Server-derived per-run eligibility and reason codes, distinguishing polling, local rebuild and a new paid replacement. No substitution of a newly saved key. |
| P1 [#68](https://github.com/ReelFurnace/cutline-studio/issues/68), worker isolation | The supervisor's outer exception handler exits; initial workspace recovery and `Engine.tick` claim operations can fail before per-run handling. | Per-workspace bounded backoff/diagnostics and healthy-workspace progress, with global fence/authority loss remaining fatal to new dispatch. Test the actual worker loop and accepted-receipt recovery. |
| P1 [#67](https://github.com/ReelFurnace/cutline-studio/issues/67), global admission | `Tenants.admit` enumerates `worklist` without skip-unavailable; a missing ledger therefore blocks unrelated hosted admission. | A trustworthy durable global admission/capacity authority with migration and crash reconciliation. Do not simply skip missing ledgers or count their exposure as zero. |
| P2 [#69](https://github.com/ReelFurnace/cutline-studio/issues/69), workspace names | `save_workspace` updates workspace settings; catalog uniqueness still uses `owner_workspaces.name`; list replaces the display name from settings. | One account-scoped naming authority, explicit normalization, safe migration and crash/concurrency tests without moving workspace IDs or assets. |
| P2 [#79](https://github.com/ReelFurnace/cutline-studio/issues/79), uncertain suggestion exposure, shared contract #78 | Timeout paths retain the reservation; current routes expose no auditable reconciliation operation. | Preserve uncertainty until evidence supports settlement; add authorized reconciliation/audit/UI instead of releasing by age or deleting ledger rows. |

Recommended parallel priorities are #65 and #66 for the user-facing recovery boundary, plus #68 for worker resilience. Design #67 alongside the shared graph/admission/financial authority so it does not become another competing counter. Keep #69 separate from paid-state migration. The upcoming graph/assets/execution and timeline/render increments must preserve these existing protections while their fixes are still in progress.

## 5. Verification limits and next review gate

This refresh inspected current remote heads, CI runs, comments/reviews/threads, exact patches and current application source. It did not run each legacy branch's full test suite or perform browser export, live-provider, migration, outage or rollback experiments. The prior current-head CI results are useful evidence, but the next merge recommendation must be tied to the actual combined development candidate.

For that candidate, require current checks and independent review, saved-error compatibility, Library scope/cursor behavior, definitive-vs-uncertain submission recovery, pinned-credential actions, worker isolation, rounded complete exposure and migration/rollback tests as applicable. Keep broad #70 acceptance open until the retained/adapted/superseded paths and their evidence are recorded. Reviewed development integration is authorized by the current session; production promotion and paid validation retain their separate gates.
