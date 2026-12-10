# #148 pending-command custody foundation (unintegrated)

Base: exact frontend blobs from PR #153 head `36cdcef11df5f07f38c00726178f96d90203db67`.
This isolated workspace contains the exact frontend subtree, not a complete server
checkout. Each original file was checked against its Git blob SHA. The local
baseline commit is a source snapshot, not an ancestor/merge claim.

## Contract

- New module `frontend/src/pending-command.ts` owns custody only. It has no fetch,
  ID allocator, retry loop, ACK parser, clear, delete, settle or replacement API.
- `stage` is an explicit caller action. It accepts the original request ID and
  already serialized UTF-8 JSON body. It never reserializes that body. Whitespace,
  numeric spelling, omitted fields and null survive persistence/remount unchanged.
- The command is frozen in memory and persisted before a pending custody result.
  Readback must equal the exact saved envelope. Quota/denial/readback failures
  hold additional writes while preserving validated visible input in the instance.
- Hydration is storage-read-only. Repeated actions, edited fields, generic conflict,
  lost ACK or feature disable/re-enable cannot replace the original command.
- Keys contain both account and workspace, plus a fixed page command slot.
  Persisted identity is checked at runtime. Foreign/corrupt records are retained
  in storage, never exposed as visible private input and never overwritten.
- Scope/access change and unmount MUST synchronously call `invalidate`.
  The old instance subsequently returns only inactive, including late actions.
  Original scope storage is preserved. The shell owns media unload/read cancel.
- Only tab-local sessionStorage is supported. Two instances in one tab detect
  changed entries before staging. A browser-cloned tab retaining the same pending
  bytes retains the same ID, but actual browser two-tab acceptance is NOT proven.
  localStorage cannot supply atomic cross-tab admission and is not supported.
- Existing page storage keys must be passed in `legacyKeys` on construction.
  Any present legacy record conservatively holds the new path and leaves the old
  handler available, even draft-only/empty/corrupt records. Create's signature+ID
  cannot manufacture a body. Director/review old exact-body records are NOT
  automatically migrated. Supplying an empty list is valid only where the caller
  has established there is no legacy namespace for that path.

## Deliberate boundaries and review targets

This module does not grant permission to send. A pending result means custody,
not authenticated active scope, server acceptance or safe-new-command authority.
The later route adapter still must validate complete payloads, exact allowlisted
endpoints, full scoped server response identity and authoritative reconciliation.
It must NOT treat a generic 409, a missing ACK or a feature flag change as
ADMISSION_NOT_COMMITTED. No response can release the command in this foundation.

The body check here verifies JSON object/request_id coherence only. It is not
the endpoint's duplicate-key/non-finite/schema validator. Paths are same-origin
API-shaped strings, not operation allowlists. Both are explicit adapter duties.
The scope object must have exactly account/workspace/header/identity; extract
those from PageContext (which also has job) before passing it.

Known legacy source contracts at the exact base:
- Create `cutline.pending-create.v1[:scope]` stores id+signature; owner mapping can
  omit owner prefix. Keep the existing handler; do not invent account scope.
- Director `cutline.director-ui.v1:account/workspace` stores pending.body.
- Review `cutline.review-ui.v1:account/workspace:runID` stores pending.body.
No current UI uses this journal. Old handlers remain entirely unchanged.

## Verification boundary

Pinned Node 24.22.3 / npm 11.21.3, committed package lock Git blob
`eae9b186f7eee3ccabd51193276363941c9dce8f`, SHA256
`ed1d807e39b9a2a8626c578487d5b4d4b0885b2f9ada1d525b7abbe23ac5488d`.
Offline npm ci first failed ENOTCACHED (xmlchars). Exact npm ci then succeeded
against the pinned public registry. Dependencies and lock were not changed.
Tests themselves make no provider/network calls.

- `npm run typecheck`: passed.
- `npm test -- tests/pending-command.test.ts`: 40 passed.
- Neighbor attempt: read-client and read-cleanup-independent suites failed during
  collection because this frontend-only snapshot lacks tests/frontend_fixture.py.
  The read-cleanup-review suite passed 5 tests in that attempt. This is NOT a full
  frontend/server regression pass. No fake fixture was substituted.
- Static build and combined focused rerun are recorded with the final handoff.

Not verified: real WSGI admission/replay/reconciliation, actual React write-page
lifecycle, browser sessionStorage quota/reload/two-tab behavior, media unloading,
authoritative response parsing, paid operations, image or complete server suite.
No remote edits, merge, deployment, production data or provider call.
This foundation does not close #148, #145, #150 or any release/product gate.
