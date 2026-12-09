# Independent review: retained-review host compatibility

Review date: 9 December 2026 (Asia/Kolkata).

**Reviewed source:** `a9febf0ae669c6a5fcf3c96ecdfba5e3abe9669d`, including the
initial allowance at `6da1a1bfa9be58896012a130ffd90826c327c317`.

**Verdict: no blocking finding in this read-only compatibility increment.** The
review-object discovery gap identified in the first candidate is closed. This
supports integration of the helper source; it does not install the helper,
authorize a deployment, clear paid activation, or qualify production recovery.

## Correction verified

The preflight now discovers any SQLite object under the application's
`v3_review_*` namespace before requiring all four supported review tables.
A view, index or trigger without the table family is rejected as incomplete.
With the family present, the fixed fingerprint is checked against every
discovered object's name, type and normalized SQL definition.

The new ordinary compatibility test covers a view, an index and a trigger
separately, with none of the review tables present. Each case is refused and
the test confirms the database bytes remain unchanged. It directly covers the
previously skipped call path.

## Boundaries retained

- The host's fixed fingerprint matches the reviewed service's sixteen
  table/trigger definitions, including every insertion, update and deletion
  guard. The host does not derive its expected schema from application imports.
- Metadata must contain exactly the supported singleton, version and contract,
  with canonical scope matching the saved execution workspace. Existing
  execution-version validation runs before review-history validation.
- Review tables require complete execution and spending families. Sessions
  without runs, or evidence/decisions without sessions, hold preflight.
- Legacy/V3 queue states, unresolved receipts and purchases, provider journals,
  image compatibility and protected activation holds retain their existing
  checks. The change adds no path that clears one of those holds.
- The addition uses SELECT queries through the existing read-only SQLite
  connection and snapshot. Its only new import is standard-library `hashlib`.
  It contains no application import, schema migration, repair, history deletion
  or host mutation.

## Independent validation

The reviewer ran only the ordinary supplied regression group in an isolated
worktree at the exact source above:

```text
python -m unittest -v test_release_review_history test_release_deploy test_release_budget_contract test_budget_contract_review
Ran 45 tests in 0.716s
OK
```

These tests use disposable workspaces and mocked deployment operations. No
Docker host, registry, live service, provider or production data was contacted.
No implementation changes or earlier forensic scripts were used for this
review. This report is a separate documentation-only commit.

The allowance establishes compatible review storage shape and preserves idle
checks. It does not validate creative verdicts, authenticate backups, prove
all media recoverable, install the root-owned helper, or approve the separate
review-service and spending implementations. Exact-head CI, approved helper
installation, restore rehearsal and production activation remain separate gates.
