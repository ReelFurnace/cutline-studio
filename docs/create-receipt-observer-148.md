# #148 gated Create receipt observer

## Exact base and scope
This local integration starts with published #160
`c7c7149621570c57986c8236d3b87a7a58afae53` and development
`da5daf2e9cab59117173eeb7daf9e979367faca8`.
The clean local composition is `cb920b0bc84a13c2f9a675c380395d197c84447b`,
tree `e6ac111477f8a1f4b857330955701099a4b1e5d9`.
No remote write, deployment, production data or paid provider was used.

The new observer is **default off**. The actual authenticated `/create` page
includes it only when `CUTLINE_CREATE_RECEIPT_OBSERVER=1`, the existing
`CUTLINE_V3_OFFLINE=1` and `CUTLINE_V3_DIRECTOR_JOURNAL=1` asset gate is enabled,
and the reviewed build is available. These are code gates, not an instruction
to activate any production environment.

The existing single `src/main.tsx` Vite entry, checked manifest and asset
allowlist are reused. No second entry, endpoint, server process or dependency.
Missing/incompatible build leaves original Create and its recovery controls
unchanged. Observer HTML is private/no-store, uses the existing CSP, and exposes
only server-authenticated account ID, workspace ID and scoped pin. No email,
session cookie, key or account-profile content is embedded.

## Explicit observation only
A separate **Check saved receipt (read-only)** button owns only
`#create-receipt-root`. The original `#check-submission` handler, legacy
`studio.js`, journal and validated receipt reader remain byte-identical.

Mount/remount/reload does not read pending storage or fetch a receipt.
The existing legacy Create page still performs its pre-existing background
collection reads; this change does not claim to remove them.

On an explicit Check:
1. Read only the exact original legacy sessionStorage key, with owner alias
   matching the existing Create implementation. Require a bounded valid original
   UUID/signature record. Never reconstruct request bytes from its signature.
2. GET the existing legacy receipt endpoint for that original ID.
3. Before displaying any outcome, GET the existing `/api/workspaces` once and
   require its server-derived `workspace_scope` and `active` to match the
   trusted bootstrap. Public account scopes include the account ID; private
   owner scope uses the server-declared owner alias, never a visible name.
4. Recheck generation/abort state and unchanged saved record, then display only
   admitted/rejected/unknown observation. Failed scope verification is an
   unavailable/changed-scope hold, not an unknown admission or retry permission.

No storage write/removal, new UUID, POST, automatic fetch/retry, redirect,
navigation, billing inference or replacement authorization. The observer never
changes Create controls or calls their handlers. Unknown and rejected states
both explicitly retain the original recovery ownership.

Busy activation is suppressed synchronously without dropping keyboard focus.
A local deadline clears a stuck view and ignores late results; a subsequent
read requires another explicit click. Pagehide, pageshow, blur, hidden document,
relevant storage event, and interaction outside the observer clear its result.
Original handlers still receive their events. Scope-loss hold remains disabled
with its reload explanation even after subsequent page events.

## Scope limits
The two reads are not an atomic transaction with browser-cookie changes.
The extra current-cookie scope read catches an old authorized receipt delayed
across a scope switch *before that final check*. No client-only observer can
detect an otherwise silent cookie change *after* the final successful check
without an auth notification mechanism or polling. Neither was introduced.
This remains gated, read-only snapshot evidence, not instantaneous revocation,
authority to release a journal, or complete #148 acceptance.

## Offline author verification
Pinned Node24.22.3/npm11.21.3 and unchanged lock; existing isolated exact-lock
dependencies. Python3.12.16/cryptography51.0.1 for real WSGI fixtures.
- Final full frontend suite:173 tests in9 files passed (21.73s).
- Strict TypeScript and production Vite build passed.
- New authenticated Create/bootstrap tests:6 passed.
- Existing asset boundary7, account-scope1, admission-recovery9 tests passed.
- Existing actual-built-assets WSGI preflight passed, zero new runs/provider
  requests and same single-entry manifest. Node-absent image was not tested.
- `git diff --check` passes.

Relevant commands:
```sh
cd frontend
npm run typecheck
CUTLINE_FIXTURE_PYTHON=/absolute/pinned-venv/bin/python npm test
npm run build
cd ..
/absolute/pinned-venv/bin/python -m unittest discover -s tests -p test_create_receipt_observer.py -v
/absolute/pinned-venv/bin/python -m unittest discover -s tests -p test_frontend_assets.py -v
/absolute/pinned-venv/bin/python -m unittest discover -s tests -p test_frontend_scope_review.py -v
/absolute/pinned-venv/bin/python -m unittest discover -s tests -p test_admission_recovery.py -v
/absolute/pinned-venv/bin/python -m cutline.frontend_preflight
```
Set PATH to the pinned Python venv as well for neighboring frontend fixtures.
Logs are retained as local evidence. Browser QA results are reported separately
against the exact final source/build; this section does not preclaim them.

## Still outside this increment
Actual write-page migration, legacy record conversion, reconciliation/release
authority, shared auth bus, provider retries and #148 full acceptance. No broad
server/media suite, physical mobile or manual screen-reader acceptance claimed.
