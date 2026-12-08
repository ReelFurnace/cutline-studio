# V3 open-PR architecture disposition

Date: 9 December 2026 (IST). This is the preliminary architecture disposition for [#70](https://github.com/ReelFurnace/cutline-studio/issues/70), based on the exact heads below and upstream `main` at `7d4911ee335c86933289ed2e15ee16c059f35253`. It does not replace a fresh review and CI result on the eventual integrated candidate. All four PRs remain open; nothing is merged by this document.

| Pull request | Inspected head and base | Disposition |
| --- | --- | --- |
| [#26](https://github.com/ReelFurnace/cutline-studio/pull/26), launch Library and export | Head `c71fbf53f56ca3948c9acb6d611bf424003432bb`; target `main` | Retain stable Library pagination and manual export work. Rebase and test against the chosen candidate separately. Its database, server and UI changes belong with the Library/export package, not the isolated creative-draft module. |
| [#29](https://github.com/ReelFurnace/cutline-studio/pull/29), storyboard prompt contract | Head `08018f4461a3f8a86a594dde71b8b4df9cf6fc4d`; target `main` | Adapt consistent prompt/validator field limits and recoverable diagnostics. Reconcile overlap with #30 while preserving saved legacy error/retry compatibility. Its four-beat and global subject/world assumptions do not become the V3 contract. |
| [#30](https://github.com/ReelFurnace/cutline-studio/pull/30), short-generation quality contract | Head `b20c454ccaf8d1719449aa6c47853182835fd5d0`; draft targeting `main` | Adapt strict parsing, text hygiene and saved-script recovery. Reassess progression rules against legitimate recurrence, transformations and partially duplicated coverage. Preserve legacy retry behavior; do not silently reinterpret saved plans. |
| [#31](https://github.com/ReelFurnace/cutline-studio/pull/31), optional minimum duration | Head `88008eaac8b2a397702ebb04c60ef46609449e88`; draft stacked on #30's `quality/short-generation-contract-v2` | Retain optional minimum-duration semantics and migration-safety intent. Replace duration-derived creative beat counts with event-led coverage. Re-review rounded video costs after measured voice and old-worker queue/fencing behavior before adapting implementation. |

## Integration requirements

- Recheck the current base and head before applying any patch; these SHAs are evidence snapshots, not a claim that a branch cannot move.
- Keep legacy paid artifacts, receipts, credential pins and uncertain exposure interpretable by their original execution contract.
- Resolve overlapping behavior from #29 and #30 once, with tests for saved legacy failures and retry eligibility.
- Verify #31's stacked base explicitly; it is not an independent patch directly on `main`.
- Test the eventual combined tree, including cost rounding, unavailable-tenant admission, definitive rejection versus lost acknowledgement, and old-worker migration/rollback behavior.
- Record exact candidate CI and independent reviewer findings before moving the integration task beyond review.

The first V3 foundation deliberately changes no existing implementation file. It allows the new draft contract to be reviewed without obscuring these outstanding legacy integration decisions.
