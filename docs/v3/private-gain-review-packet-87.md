# Selected private gain Review packet (#83/#87)

This is one read-only offline snapshot for the authenticated owner/default
Review index. It does not make the active gain database visible to the app,
enable gain generation on the app, or create an ordinary Review session.
It binds the exact child Render and distinct independently completed Verify
from the retained gain vault. The technical verdict is already committed;
no creative approval, public release, paid work, or provider use is implied.

## Authoring and selection

A trusted local operator, only after the private gain run completed, calls
`write_private_gain_review_packet(store, run_id, verify_attempt, destination)`.
The store must already be the exact opted-in concrete gain store. A DTO or
arbitrary file/URL is not authority. The exporter performs genuine durable
readback and validates the exact terminal event, producer assets, closed
scope, prior receipt and assessed measured state. It copies strictly bounded
bytes from verified source descriptors, then reopens the durable evidence
again before committing the packet. MP4 is the committed gain video, VTT the
unaltered parent sidecar. `manifest.json` includes the exact canonical Verify
receipt, current-at-capture lineage, verification artifact SHA/size, and both
distribution file identities. Both copied SHA-256s must match their roles.

Choose a new directory under a separate owner-only 0700 parent, not inside
the execution vault or the app. Two fixed media names and a canonical manifest
are the only files. Files are written exclusively in owner-only mode and
fsynced; the manifest's completed name is installed last without overwrite.
An incomplete inventory, including an interrupted copy with no final
manifest, fails closed. A failure after the manifest name was installed may
leave a structurally complete packet. The manifest is the on-disk publication
boundary, not a guarantee the entire authoring operation returned successfully
or rolled back. Configure only a digest returned by a successful authoring
call after both directory syncs. An exception or process interruption gives
no such pin: keep that path quarantined, do not derive a replacement digest
from surviving files, and use a fresh directory for any retry. The writer
does not overwrite or auto-delete an ambiguous path. No HTTP endpoint creates
or imports a packet.

On a private, offline, non-public/non-live development Review instance set:
- `CUTLINE_V3_PRIVATE_EXPORT_PROFILE=gain`
- `CUTLINE_V3_PRIVATE_GAIN_REVIEW_PACKET=<dedicated packet directory>`
- `CUTLINE_V3_PRIVATE_GAIN_REVIEW_SHA256=<returned canonical manifest SHA-256>`
- `CUTLINE_V3_PRIVATE_EXPORT_RUN=<exact gain run>` and
  `CUTLINE_V3_PRIVATE_EXPORT_VERIFY_ATTEMPT=<distinct committed Verify attempt>`

Leave `CUTLINE_V3_PRIVATE_EXPORT_VAULT` unset for this profile. The app
accepts only the pinned packet, never mounts the live gain DB, and never
selects a source, path, run or file from an HTTP request. The digest is a
server-pinned identity, not a bearer token. Review's owner/default session
check and scoped, no-store, exact SHA-256 ETags/HEAD/Range remain unchanged.
Packet custody rejects wrong, stale, partial, tampered or unsupported entries
before releasing any bytes. Download uses the same sealed response custody as
the older private export profiles. The packet carries no API key, raw input
audio or working database. Raw verification JSON does not appear in HTTP.

This is retained as-of-export evidence, not live state: later database
changes are intentionally not read from the app. Remove startup configuration
and restart to deselect; removing/replacing the packet also prevents new
requests from returning it. Already delivered or in-flight sealed bytes
cannot be withdrawn. No automatic expiry or availability of future revisions.
