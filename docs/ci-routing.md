# When does CI run?

| Event | Workflow | What it checks |
|---|---|---|
| Push to a feature branch, with or without an open PR | **Feature push quick checks** | Python and browser JS syntax, plus the workflow routing contract. No install, full unittest discovery, image build or release evidence. |
| PR targeting `development`, or actual `development` push after merge | **Verify ReelFurnace Studio** | Frontend plus full four-shard offline discovery, independent result/evidence/image verification, and the stable `offline` check. |
| Other PR targets, or pushes to `staging`, `main`, `production`, `release`, `release/**`, `hotfix`, `hotfix/**`, or any tag | **Verify ReelFurnace Studio** | Existing full frontend and monolithic offline checks. Staging PRs and staging pushes retain their native ARM64 gate. |
| Manual Verify on an unprotected feature branch | **Verify ReelFurnace Studio** | Explicit opt-in to the same full, four-shard route on the selected branch's resolved SHA. Release refs, tags, protected branches and non-branch refs are rejected. |

A feature push associated with an open PR can show **two** runs: quick checks on the push and full Verify on the PR. It does **not** run a second full suite on that push. A new push to `development` must still run the full suite after the merge. Full verification requires a successful **whole** Verify workflow, including both `frontend` and `offline`; quick checks are not an alternative required status. If adding a protected release branch outside the reserved patterns, update both complementary push filters, the manual guard and the route tests together before relying on it.

## Commit and run evidence

- Record the PR's current head SHA, the Verify run/attempt URL and the **tested checkout SHA**. For PRs, GitHub's `github.sha` is the synthetic merge commit. For push and manual branch events, it is the resolved ref SHA. Shard results are bound to the tested checkout SHA, run ID **and** attempt.
- If comparing equivalent content, record both tree hashes, e.g. `git rev-parse <pr-head>^{tree} <tested-checkout>^{tree}`. Matching trees mean equal content, **not** that the two commits or the events are interchangeable. A green feature quick check never proves a full raw-head suite.
- If a full suite on the raw feature head is needed, explicitly dispatch `gh workflow run verify.yml --ref <feature-branch>` once dispatch is registered on the default branch. Confirm the selected run's actual SHA still equals the intended head; never infer this from the branch name. **Until it is registered on the default branch, do not assume dispatch is available**. Keep any raw-head-only gate pending unless equivalent full evidence exists. Do not change the default branch to enable it.
- Neither a PR run nor a manual run replaces the exact post-merge `development` push. Neither quick checks nor manual runs are a successful `main` push for the release workflow. Re-run **all** jobs to refresh failed-attempt provenance.
