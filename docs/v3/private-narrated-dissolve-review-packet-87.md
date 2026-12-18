# Private narrated dissolve review snapshot (#87)

The selected owner/default Review index can display one retained snapshot from
a genuinely completed offline narrated dissolve. This profile is distinct from
the private gain packet and the older silent/native vault readbacks. It never
opens a working database from HTTP, starts a worker, creates a normal Review
session, or qualifies the result for publication.

A trusted local operator calls
`write_private_narrated_dissolve_review_packet(store, run_id, verify_attempt, destination)`
with the exact opted-in narrated dissolve store. It reopens the unchanged
terminal result and its two completed parent receipts. Captions, Render and
Verify must be three different completed local claims, all on the selected
child. The packet binds that committed child MP4, its own VTT asset (the exact
unchanged parent cue bytes), and the real verification report digest reflected
in the durable terminal receipt. Its final local authoring snapshot rehashes
the retained Verify report before accepting that canonical proof. The offline
450-frame/30 fps profile and its
cue spanning the fixed dissolve are checked; the UI does not assess creative
quality. No raw receipt, voice WAV, live credential, source MP4, or database
is served.

Use a new standalone private directory for the fixed two media files and the
manifest. The existing gain packet writer's no-overwrite, copied-byte and
commit/interrupt rules also apply: only configure the returned digest after a
successful call; quarantine any path left by an interruption and try a new
directory. This is immutable evidence as of that capture, not live state.

Configure the private offline Review instance with:
- `CUTLINE_V3_PRIVATE_EXPORT_PROFILE=narrated_dissolve`
- `CUTLINE_V3_PRIVATE_NARRATED_DISSOLVE_REVIEW_PACKET=<new packet directory>`
- `CUTLINE_V3_PRIVATE_NARRATED_DISSOLVE_REVIEW_SHA256=<returned digest>`
- `CUTLINE_V3_PRIVATE_EXPORT_RUN=<that child run>`
- `CUTLINE_V3_PRIVATE_EXPORT_VERIFY_ATTEMPT=<that completed Verify attempt>`

Do not set the legacy native export vault or either gain-packet key on that
instance. A mixed startup selection, invalid/stale digest, wrong attempt or
changed artifact fails closed. Existing owner authentication, default scope,
private no-store, Range/HEAD and sealed file custody remain unchanged. Remove
the config and restart to deselect; already delivered bytes cannot be recalled.
Public or live mode cannot enable this panel.
