# #148 legacy Create receipt reader: source audit and bounded follow-up

Base: draft #160 head `db3449cd58768910c138b27dd1e373390ea4fb68`.
Separate isolated source snapshot; relevant source blobs were Git-SHA verified.
Current development checked at `6db0321dd41936c3b634a83981b7f45bbfa6abb9`.
Its admission.py, studio.js and director.js blobs match #160; server.py differs
for the inspector addition, with the same Create routes shifted by 31 lines.

## Actual authority, not an invented shared envelope

All line references below are at exact #160 unless noted.

1. `cutline/server.py:438-450`: GET /api/submissions/{UUID} invokes the scoped
   authority lookup, then consults the workspace submissions table if unknown.
   It returns JSON without the V3 identity response headers. On unavailable
   authority it returns 503 with error only. Development equivalent: 407-419.
2. `cutline/admission.py:355-364`: the legacy shape is
   `{id, admission:{status,safe_to_start_new,request_id,workspace_scope,reason_code}}`.
   Pending rows and missing rows read as unknown; GET does not reconcile or fence.
3. `cutline/admission.py:373-417`: POST /api/runs replays under the exclusive
   admission guard. Changed payload produces a 409 carrying the OLD outcome.
   An admitted old request is not made replaceable by that conflict. A prior
   pending request becomes rejected only after a readable fenced snapshot proves
   it never committed. Interrupted/uncertain outcomes otherwise remain held.
4. `cutline/admission.py:254-259,366-371`: authoritative rejection is retained as
   a durable tombstone, not inferred from an empty lookup or client timeout.
5. `cutline/server.py:625-637,685-702`: successful Create returns 201+outcome;
   AdmissionError carries outcome, but ordinary 400/409/503 errors do not
   establish definitive non-admission.
6. `web/studio.js:15-19,144-157,199-214,221-263`: Create retains only signature+ID,
   checks workspace_scope/request identity, and clears/navigates through its
   existing handler. Exact request bytes cannot be reconstructed from that record.
7. Do not use V3 recovery parsing for Create:
   `cutline/v3/api.py:252-259` returns ADMISSION_NOT_COMMITTED with details[0];
   `web/director.js:233-244` checks that different contract's full account/workspace
   and original request ID.

## New bounded files

- `frontend/src/legacy-receipt-reader.ts`: explicit closed GET-only reader,
  bounded streamed JSON and runtime status/ID/scope/coherence validation.
  Body scope is required; nonexistent V3 response headers are not invented.
  Abort/invalidate ignores late results and cancels owned reads.
- Output is a frozen status observation with original request ID, run ID and
  reason code. safe_to_start_new is checked for consistency but never exported.
  There is no journal import, storage, POST, clear, ID allocation, automatic read
  or retry. This cannot authorize a new command.
- `tests/legacy_receipt_fixture.py`: reuses the existing real AdmissionRoutes
  WSGI fixture with temporary databases, fake keys, no worker and socket-connect
  trap. Separate fake accounts retain the actual one-active-run guard. Captures
  unknown, admitted, cross-account unknown, post-conflict admitted, interrupted
  unknown, authoritatively rejected after explicit replay, lost-ACK admitted,
  feature-disabled admitted and authority-unavailable responses.
- `frontend/tests/legacy-receipt-reader.test.ts`: tests those actual envelopes
  plus runtime invalid inputs, stale scope/cancellation, invalid MIME/UTF-8/size,
  malformed/V3 envelopes, unavailable/errors and no passive work.

No existing file is changed. Original #160 journal remains byte-identical.
No actual Create event handler or write UI is moved. No current page uses this
reader; do not claim real-page adoption or completion of #148.

## Safe independent subset vs page-integration blockers

This reader/real-service-contract subset can advance independently of #150,
because it neither sends mutations nor releases pending records. A later
read-only receipt status panel is the smallest plausible actual-page adapter:
explicit Check, display only, old Create recovery/mutation owner unchanged.
Do not attach a second handler to the existing Check button until a single
event owner is qualified; the current handler clears/navigates on some results.

Required coordination before that actual-page step:
- Build/allowlist owner #147: `frontend/vite.config.mjs:7-19` has one inspector
  entry; `cutline/frontend_assets.py:15-18,82-95` rejects any additional manifest
  entry. An ad hoc extra bundle would make the inspector unavailable.
- Scope bootstrap: Create is static `web/index.html` via server.py:386-395.
  studio.js:615-636 bootstraps workspace_scope from /api/runs, which does not
  carry a separate account_id (server.py:468-477). The new reader requires a
  trusted full account/workspace context; it must not invent account identity
  from the legacy owner shorthand. A minimal server-rendered bootstrap should
  expose only account/workspace/header identity, no emails/keys/credentials.
  This is a separate reviewed follow-up, not implemented here.
- Old pending records stay with the old handler. The journal's conservative
  legacy hold is not lifted by receipt observation. No signature-to-body import.
- Shell must synchronously invalidate on sign-out/account/workspace changes.
  Media unload and cross-tab user-visible behavior remain shell/browser tests.
- A future release transition requires its own exact real-service qualification;
  neither this observation type nor a generic 409 may be treated as authority.

## Evidence and reproducibility

Node24.22.3/npm11.21.3; exact unchanged npm lock SHA256
ed1d807e39b9a2a8626c578487d5b4d4b0885b2f9ada1d525b7abbe23ac5488d.
Installed dependencies from the previous exact-lock install are reused read-only.
Python3.12.16, isolated venv with committed cryptography51.0.1; resolved
transitives cffi2.1.1/pycparser3.12 (repository requirements do not pin those).
An initial system-Python run used cryptography50.0.0 and is not qualification;
the existing nine WSGI tests were rerun successfully under the pinned venv.

Commands from snapshot root:
```sh
.venv/bin/python -m unittest discover -s tests -p test_admission_recovery.py -v
.venv/bin/python tests/legacy_receipt_fixture.py
cd frontend
npm run typecheck
CUTLINE_FIXTURE_PYTHON=/absolute/snapshot/.venv/bin/python npm test -- tests/legacy-receipt-reader.test.ts
```
Results: existing nine WSGI recovery tests passed; nine actual response captures
validated; new reader 45 tests passed; TypeScript typecheck passed.
Initial capture tried multiple active Shorts in one fake account and correctly
hit the real guard; fixtures were separated by account, not guard-bypassed.
One initial test command used a wrong relative Python executable and failed
collection; corrected absolute-path run passed. These are not hidden passes.

No complete server/media/image suite or real browser/page-integration run.
Build/foundation focused rerun and final hashes are provided in the handoff.
No production data, provider call, external communication or remote write.
