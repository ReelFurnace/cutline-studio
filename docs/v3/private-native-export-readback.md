# Readback of an isolated native export (#87)

The private owner Review index can show one completed native synthetic export.
This is readback only: it does not start the private worker, adopt its run into
ordinary Reviews, or allow production publication. The ordinary API/UI,
including ordinary technical export status, still does not read these compilers.

A private, offline, non-live Studio with Review UI enabled must be started
with **all four** server-only settings:

- `CUTLINE_V3_PRIVATE_EXPORT_VAULT`: existing absolute standalone vault root,
  not inside or containing the ordinary app root. Root and V3 asset directories
  must be owner-only (0700), and the sealed existing SQLite file owner-only
  (one hardlink). Serve a separate, quiescent Linux vault copy after the producer
  stops. Checkpoint/close SQLite in DELETE journal mode; a WAL, SHM, rollback
  journal, changed file or shared app database is refused. The main image is
  limited to 32 MiB and read from its pinned no-follow fd into a query-only
  SQLite deserialized connection. This requires Python SQLite deserialize
  and Linux proc-fd support, not a read path for a running writer.
- `CUTLINE_V3_PRIVATE_EXPORT_PROFILE`: `silent`, `narrated`, or
  `dissolve`, matching the exact original compiler. `dissolve` selects
  only the fixed 450-frame silent native dissolve receipt, not a hard-cut,
  narrated or transitional export still awaiting Verify.
- `CUTLINE_V3_PRIVATE_EXPORT_RUN`: the exact original local run ID.
- `CUTLINE_V3_PRIVATE_EXPORT_VERIFY_ATTEMPT`: the original **completed** Verify
  attempt ID. Staged, failed, cancelled or interrupted evidence is insufficient.

The panel is hidden by default. Only an authenticated owner in the default
workspace can read a configured receipt; other scopes cannot access it or select
a path/profile. Restart without the setting to revoke the vault. Public and live
Studio modes never adopt it. Owner-selected files use the original read-only
SQLite graph and revalidate the same exact Verify attempt, immutable measured
edit, relevant sources, MP4, VTT and native pair receipts in a single snapshot.
A receipt-specific download fails if that receipt has gone stale or no longer
matches its bytes. A completed `dissolve` receipt shows “Fixed silent
dissolve” in the same read-only evidence panel. Its exact matching WebVTT
contains only the deliberate-silence notice, not placeholder cues. A
queued dissolve, Render-stage proof, or cancelled Verify has neither
metadata nor downloadable bytes through this panel. The profile itself
authorizes neither new rendering, ordinary approval, publishing nor live work.

On Linux the app hashes the requested file into a sealed anonymous fd before
giving it to the existing private range-response code. The download is bounded
to one held response, 64 MiB for MP4 and 1 MiB for VTT. Only one request can
validate vault custody at a time. Asset directories must already exist under
pinned directory descriptors; missing/replaced directories are not recreated.
No original pathname is followed at stream time. Partial downloads read only that sealed, already validated snapshot. The
opt-in WSGI response releases its sealed descriptor at the final chunk or
on explicit WSGI close, including an unstarted body. A HEAD, invalid range,
or dispatch error never transfers descriptor ownership to the response.
Ordinary WSGI and download behavior are unchanged.
This is scoped synthetic technical evidence, not a claim of creative or
arbitrary native export quality. The hosted regression checks actual WSGI and
private native worker evidence, not browser playback.
