# CI #151 shadow qualification (draft)

Base reviewed: `6db0321dd41936c3b634a83981b7f45bbfa6abb9`.
This is an isolated follow-up to the PR #159 trial workflow, not a required-check cutover.
Do not apply it to the running trial head; use a separately reviewed follow-up commit.
Compose with the independently reviewed `tools/v3_ci_inventory.py` and its tests.

## Scope and identity
- Original workflow content, both existing jobs, triggers, permissions, timeouts,
  media/export/recovery/image commands and staging ARM applicability are unchanged.
- Only same-repository pull requests whose head branch is exactly
  `fix/ci-shard-151` run the six additional jobs. Feature pushes, other PRs,
  forks, development/staging/main pushes do not run this shadow lane. GitHub
  expression equality ignores case, so each shadow job also checks the actual
  `GITHUB_HEAD_REF` with case-sensitive shell equality before checkout or
  qualification. Case-variant branches can schedule guard-only jobs but cannot
  execute paid/expensive work or qualify as the authorized branch.
- Every new checkout explicitly uses `github.sha`: the PR merge-test commit,
  not the head branch SHA. The helper verifies clean commit/tree, Python version,
  helper digest and ordered canonical discovery; artifacts stay outside checkout.
- Artifact names contain current run ID, attempt and merge-test SHA. Downloads
  use the current run only. Each shard has a separate directory; the aggregate
  rejects missing/extra directories, wrong filenames and extra contents.
  Result verification binds source, inventory, run, attempt and shard, and
  verifies exact executed occurrences/order plus nonpassing outcomes.
- Four contiguous safe module partitions run with `fail-fast: false`.
  No fixture/module reordering or selective test omission is intended.
- All shadow attempts with `GITHUB_RUN_ATTEMPT != 1` fail qualification.
  **Use a fresh PR synchronization/event, not Re-run failed/all jobs.** This
  conservative pilot restriction is intentional: untouched legacy jobs have no
  attempt outputs, so accepting their prior-attempt results would be unsafe.
  Supporting full reruns requires separate verified job-attempt provenance.

## Jobs and proof boundary
1. `ci151_plan`: syntax checks, real media prerequisites, canonical inventory.
2. `ci151_shards`: four actual test executions, media preflight on each runner,
   strict result upload even on failure (upload cannot make execution pass).
3. `ci151_media_recovery`: actual Create recovery plus generated and verified
   retained offline exports, with independently named shadow media artifacts.
4. `ci151_image`: Compose/build plus network-disabled, read-only,
   capability-dropped non-root image media preflight.
5. `ci151_candidate`: bounded status-first fail-closed check, then fresh
   same-source inventory/result verification. No checkout/download after a
   failed, cancelled or skipped prerequisite. Aggregate job conditions use
  `!cancelled()` rather than `always()`: ordinary dependency failures still run
  the fail-closed guard, while cancellation of the workflow stops qualification
  instead of starting checkout/downloads. Shadow diagnostic uploads also exclude
  workflow cancellation. Cancellation is not a passing qualification result.
  This job is the independent
   candidate completion point, NOT a release/parity verdict.
6. `sharded_offline_shadow`: requires legacy `offline`, candidate and applicable
   native ARM64 gate. ARM must succeed for staging-target PRs and be skipped
   otherwise. No shadow success can override a legacy failure.

Existing required checks, branch protection, release and deployment policy are
not changed. Shadow is not marked continue-on-error. No providers or production
are called by this implementation.

## Verification executed locally
- PyYAML parsed the workflow; original file is an exact byte prefix. Assertions
  confirm unchanged old jobs/triggers/permissions and strict shadow gating,
  checkout identity, upload policy, dependencies and four-way matrix.
- Official release `actionlint 1.7.7` downloaded, SHA256 verified against its
  release checksums, and executed successfully against the draft.
  Shellcheck is unavailable; actionlint success does not imply shellcheck ran.
- Executed 54 positive/negative guard scenarios covering every required
  dependency's failure/cancellation/skipping, missing/extra dependencies,
  staging/non-staging ARM applicability, stale attempts, missing/extra/wrong
  shard artifacts, extra contents and symlinks.
- Follow-up: six exact-branch guards tested against exact, uppercase, mixed-case,
  wrong, empty and shell-metacharacter values; 36 cases passed. Both aggregate
  expressions were checked against the documented cancellation/status semantics;
  ordinary dependency rejection checks remain unchanged.
- No complete repository suite, Docker build, hosted Actions run, hosted
  cancellation/rerun scenario, or duration improvement has been verified here.
  Helper qualification and independent review are separate evidence.

## Hosted acceptance before any cutover
Open the narrowly scoped branch PR with helper+tests+workflow together. Run
both monolith and shadow on its exact merge-test SHA with all checks retained.
Record workflow/run/attempt, commit/tree, inventory and all artifacts; verify
held export cases and image/ARM results where applicable. Test missing result,
failed/cancelled shard and stale attempt rejection in disposable candidate runs.
Inspect actual outputs, not only upload/check presence.

Compare legacy job execution and candidate wall critical path from this workflow
run's start through `ci151_candidate` completion. Report runner queue/setup,
slowest shard, retained media, image and aggregate overhead separately. Measure
both elapsed time and total runner minutes: duplicate monolith+shadow work raises
compute cost and can increase queue time. Do not claim the final workflow is
faster while parity still waits for unchanged `offline`. Module counts are not
runtime balancing. Native ARM remains a shared same-run gate, not a duplicated
shadow speed measurement. Recheck any frontend gates introduced after this base.
A follow-up reviewed cutover is needed to replace `offline`; this draft cannot
close all of issue #151, including its independent browser-acceptance work.

Official references reviewed:
- [Workflow jobs, needs, expressions, matrix](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)
- [Status check expressions](https://docs.github.com/en/actions/reference/workflows-and-actions/expressions#status-check-functions)
- [Artifact upload behavior](https://github.com/actions/upload-artifact)
- [Artifact download isolation](https://github.com/actions/download-artifact)
