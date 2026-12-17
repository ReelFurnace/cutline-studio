# Private gain source binding and admission (#83)

This slice records an immutable child request for a fixed 0.75× narration
attenuation. It requires an exact private owner/default workspace and
the run ID, completed Verify attempt, and receipt digest of a genuine
private narrated export. Its separate reader reopens that parent's
technical proof and the same verified timeline, captions, raw selected
speech, source video, prior MP4 and verification bytes. The child binds
the prior render recipe, original PCM and mix plan digests. Parent
source nodes bind existing revisions, not new child producers.

Admission recompiles from the actual retained parent before a write.
The transaction checks the current completed, uncancelled parent,
receipt, original producer facts and exact immutable inputs again.
The byte check is a preflight, not a claim that filesystem bytes
cannot change after admission. Any future worker must check current
proof and material bytes again before producing output. An identical
request replays only the existing child and rechecks the parent; no
callbacks, mutable guessed references or implicit source replacement.
The read path requires existing schema and asset directories. The
opt-in reader and writer reject installed app/admission authorities,
including a marker left by interrupted installation. A preexisting
dedicated standalone workspace is required. The shared workspace
admission file lock covers the final gain writer and exact replay, from
before the SQLite transaction through its commit/rollback. Preflight
stays outside that lock and outside the writer. A compatible installer
also refuses an already persisted gain compiler under the same lock,
before creating its authority marker. Never mount this private vault into
an older app: older binaries do not honor the private compiler guard.
No rollback compatibility is claimed.

The distinct compiler is opaque to normal app/worker modes. Even its
opted-in reader can only admit/read a held, explicitly non-runnable child; this change
deliberately prevents claiming **any** node or committing **any**
output. An exact parked identity is not included in the ordinary capacity
snapshot, even as an inactive ticket: ordinary reconciliation could
otherwise allocate history or block unrelated work. Only the internally
consistent exact gain revision in its original untouched parked state can
be excluded. The pending nodes, claim/attempt absence and sole admission
event are checked; a changed state is visible to ordinary reconciliation.
Its admission-only hold cannot be resumed or cancelled. No new gain
Render, Verify, downloadable result or decision is
created. The native fixture first makes one authentic parent and then
denies all child media, provider activity and spend. It covers a
stale/cancelled or foreign parent, changed source bytes, self-hashed input,
writer-time cancellation, exact replay and restart, old-reader
isolation and unchanged ordinary capacity, and unchanged original export.

Still separate: consuming the exact plan with a dedicated claimed
Render, acoustic level/clock verification against independent sealed
PCM, fresh child Verify, permanent child technical evidence and any
owner-only readback. No optional audio, audio rights/consent, fade or
ducking, public or paid provider action, route, deployment or #83
closure is implied.
