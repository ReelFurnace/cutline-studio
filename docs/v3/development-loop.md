# Development, staging and production progression

Date: 9 December 2026, Asia/Calcutta. Repository: `ReelFurnace/cutline-studio`.

The owner explicitly authorized the continued agent research, implementation,
review and merge loop on separate `development`, `staging` and `production`
branches. They all started at main `7d4911ee335c86933289ed2e15ee16c059f35253`.
This supersedes the earlier draft-only restriction for reviewed development
merges. It does not authorize paid generation, production data changes, beta
invitations or a production deployment.

## Branch meanings

| Branch | Role | Promotion evidence |
| --- | --- | --- |
| `development` | Integrates independently reviewed implementation increments | Exact candidate tests, current hosted verification, concrete issue evidence, no unresolved blocking code finding |
| `staging` | A validated incremental candidate for owner verification | Independently reviewed exact tree, relevant integration/resource/security checks and CI; unfinished migration, live, release and observation gates remain explicitly open |
| `production` | Approved release reference | Exact-candidate owner authorization, successful approved canary/beta gates, operational readiness, rollout and abort record |

The existing deployment workflow still targets `main`. None of these branch
names automatically creates a deployment environment or changes the live site.
Moving the production trigger/default branch is a separate reviewed release
change. Main and the new branches were observed without branch protection;
passing checks and this documented process do not constitute server-enforced
protection. Do not bypass an existing protection or treat a branch name as one.

## Completed integrations

* [PR #125](https://github.com/ReelFurnace/cutline-studio/pull/125): reviewed
  adaptive draft/director foundation, merged to development at
  `3df9de3f4c256ad00bf16a98b2e836af36b7777c`. Its development verification
  [run 162](https://github.com/ReelFurnace/cutline-studio/actions/runs/48141526020)
  passed. The source tree is `6d402a43434d3c82d008f45ef1fd168d5d831753`.
* [PR #26](https://github.com/ReelFurnace/cutline-studio/pull/26): Library
  pagination and export clarity, integrated with the foundation and newer
  account/browser fixes. Combined head
  `dca2a0b7a7c1fdf9cb8e4fcc48aba977bd289c48`, tree
  `e863572366bc37a5f3ab37d7a380a8ad93d117c8`: 230 local tests and seven
  browser recovery groups passed, along with push/PR hosted verification and
  image build. Merged to development at
  `249eea39bfd1860203330a7baf095eee6e10b8a0`.

## Working loop

1. Read the issue's complete acceptance and current implementation. A parent
   dependency does not prevent safe early offline fixtures or security work.
2. Assign separate file ownership and freeze the interfaces needed for parallel
   work. Use isolated worktrees; retain the actual published parent/tree mapping.
3. Implement a usable increment through the real entry points. Unit-only
   scaffolding cannot stand in for API, worker, media or recovery behavior.
4. Exercise the relevant failures and invariants. Freeze the candidate before
   independent review. Address concrete findings and rerun the affected gates.
5. Publish the exact tested tree, run hosted CI, and merge into development with
   an expected-head check. Refresh the resulting branch state.
6. Update the native board and issue evidence. Close only acceptance actually
   met; list unfinished work and missing evidence separately.
7. Continue to the next dependency-ready increment. Paid/account/production
   gates do not block unrelated authorized offline implementation.

The owner subsequently authorized validated development increments to merge
into staging and required owner verification before production promotion.
There is no fixed end time: if one task is blocked, continue independent work;
pause only when all useful remaining paths require owner input or every card
has honestly met its acceptance criteria.

An hourly ChatGPT continuation task named **Cutline development loop** was
created on 9 December 2026 and confirmed enabled. It must read the current
GitHub state/checkpoint, coordinate with any active session, retain expected-head
merge guards, and pause itself when every remaining path is blocked on the
owner. A saved schedule is not proof that a future run executed. Report actual
scheduled-run results separately. It grants no paid-call, production, beta or
credential-expansion authority.

## Current implementation boundary

The next increment combines a separate durable V3 graph queue, measured local
motion and narration, independent frame/sample tracks, immutable artifacts,
scoped API proposals, shared account exposure, and legacy admission/recovery
fixes. The local adapter produces explicitly synthetic test media. Technical
export verification cannot certify narrative relevance, subject identity,
voice quality, factual truth or production readiness.

Full acceptance remains traceable in the [execution ledger](board-execution-ledger-2026-12-09.md)
and the [94-issue GitHub project](https://github.com/orgs/ReelFurnace/projects/1).
Provider account access, live footage evaluation, release authorization and
post-release observation require their actual evidence; they are not marked
done by a successful development merge.
