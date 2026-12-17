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
The read path requires existing schema and asset directories and does
not modify the historical pinned AssetStore or create a missing directory. The
opt-in reader and writer reject installed app/admission authorities,
including a marker left by interrupted installation. A preexisting
dedicated standalone workspace is required. Its operator must explicitly
call the trusted local `enroll_private_gain_vault(legacy)` once before
opt-in. That private marker binds the owner-only root and database device
and inode: a copied marker, repointed SQLite main file or interrupted
enrollment does not authorize a write. Exact-mode reads also check this
on each new snapshot. There is no route or implicit enrollment.

The separate private guard takes the unchanged app installer's exact
physical `admission.lock` before SQLite, through the final gain writer's
commit/rollback (including replay). Media preflight stays outside it.
The historical installer code remains byte-identical and does not honor
the new private marker: **never mount this root in any ordinary app or
older worker**. It can be installed later if this operator boundary is
violated; that causes all further gain access to fail closed, not an
automatic rollback/migration or an ordinary app compatibility guarantee.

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
