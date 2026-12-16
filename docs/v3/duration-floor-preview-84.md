# #84 Slice A: bounded, non-executable duration floor previews

This patch implements the preview-only portion of
[`adr-floor-preview-revision.md`](adr-floor-preview-revision.md). It does not
install a production route, expand the 60-second runtime profile, run media,
change old readers, move a workspace, approve a new quote, reserve spend, or
grant access to a provider. #84 remains open; #86 is not unblocked by this
isolated slice alone.

## Supported scratch boundary

`FloorPreviewWSGI(studio, enabled=True, accounts=..., root=...)` is an explicit
fixture wrapper around `Studio`, disabled by default. The application,
worker, deployment and environment flags do not install it. It requires a
pre-created regular fixture marker, a synthetic HTTPS `.invalid` origin, and
an existing fixture root `studio/studio.sqlite3`. Preview storage is a
separate, explicitly provisioned `floor-previews.sqlite3` at the fixture
root: outside all tenant/worker scans, not a tenant database or a queue.
Missing or damaged storage is refused, not recreated. The ordinary WSGI
application receives other routes unchanged.

Exact scratch routes:

- `POST /api/v3/duration-floor-previews`: strict bounded JSON, intended Studio
  origin and headers, existing member and workspace, immutable create/replay.
- `GET /api/v3/duration-floor-previews/<floor_preview_…>`: same fresh
  verification, scoped read only, no cache.

The existing Google member-session checker validates a synthetic fixture
member against the current root database; the request never supplies its
path, identity or capability. Scope must match the authenticated member and
selected catalog workspace. Owner/basic-auth, unknown/foreign workspaces,
uninitialized accounts and missing hosts do not fall back. Validate method,
path, origin, intent, credential-cookie shape and bounded strict request
envelope before opening SQLite. Authentication uses existing authorized
read-only rollback-journal fixture databases. Scope mismatch and cold-account
refusal precede tenant opening. The resolver never instantiates a tenant
`Store`, changes journal mode, opens a database marked WAL, ignores existing
sidecars or promises no native SQLite bookkeeping in another environment.
The fixture does not qualify concurrent native authority replacement,
response-time revocation, WAL checkpoint/rotation, storage permissions, or
a production session/volume. No native-volume inode, sidecar, or other
filesystem invariant is guaranteed by this scratch-only implementation.

## Record and replay

The authoring schema accepts the existing `cutline.duration-intent.v1`
minimum and advisory preference, and a deliberately cut-only video candidate:
unique stable source IDs with text-to-video intent, prompt and full requested
source frames; ordered, contiguous placements with stable IDs, source in-point
and output trim. The server owns the fixture capability, per-source clip
limits/increments, portrait output and bounded study profile. No user maximum,
external credentials, mode grants, media, transition syntax, model IDs or
prices are accepted; this is not an executable manifest. Arbitrary durations
beyond a qualified fixture envelope may safely be held, never cut, padded or
retimed to fit. Inputs are descriptive only; no provider or transcoder
interprets prompts in this path.

The sealed document contains the exact canonical request, scoped request
identity, source and edit lengths, measured=false, and server-owned policy
snapshot (registry/profile/resource) plus explicit unqualified tariff and
unread credentials. Its checksum, scope and schema are checked on reads.
An atomic SQLite transaction after the authenticated read binds a scope/key
to one immutable record; a same-key retry after reopen or a race returns the
same bytes and original policy, and changed input conflicts. Replay checks
authorizations again before accessing the record. The separate scratch table
has no implicit SQLite row ID. Its explicit preview and scoped request keys
cannot be replaced, updated or deleted through row operations. Store space
is bounded; storage/retention promotion still needs separate review.
No execution plan ID, attempt, provider grant, ledger entry or run is
produced. Existing admission will not accept the `floor_preview_…` namespace.

Five distinct 450-frame sources are 2,250 planned source frames. Trimming to
1,845 frames exceeds the 1,830-frame floor by 15 frames; 1,829 is one frame
short. The 900-frame preference is advisory, never a ceiling. Neither case
claims measured motion, technical capability, billed seconds or affordability.

## Hosted verification plan

`tests/test_v3_duration_floor_preview.py` constructs actual Studio WSGI and
fixture member sessions, then explicitly wraps the new scratch routes prior
to tenant bootstrap. It proves planned shortfall, byte-identical scoped replay
(race, lost response, changed input/policy), immutable explicit row identity,
fresh authorization, no credential disclosure, malformed source/trim/coverage
rejection, rejected admission, and
protected existing run/pin/uncertain scoped receipt/exposure preservation.
Denials include cold tenant or invalid envelopes, revoked/expired or foreign
sessions, and both WAL-only header and active named WAL sidecar cases. Fixtures
compare existing logical rows and file bytes/inodes/mtimes; they do not observe
native filesystem events beyond the guarded SQLite opens. A canonical archived
worker reopens the same held legacy graph and never sees the floor preview DB.
No provider/network, live admission, app activation or media output is tested
here. Tests must pass hosted Verify; authored fixtures are not results.

Remaining gates: exact eligible #82 production-independent evidence; native
existing-volume authorization, compatible process lifecycle and rollback;
separately reviewed versioned executable compiler/timeline/renderer/media
resource envelope; source-request costing and no duplicate submission with
original held receipts; actual >60-second full-motion export and narration
verification. Do not weaken protected existing caps, replay semantics or
manual production approval.
