# #83 private offline Video Review wiring

The ordinary authenticated **Video reviews** page has an optional **Narration
level check** for one server-selected, previously verified, private offline
narrated export. The owner sees and can play the exact original before making
a decision. Checking the box and selecting **Check narration level** queues a
separate normalized comparison. Reload recovers the same operation without a
second request. The original stays playable when the child is queued, holds, or
is rejected. Verified comparisons have separate playback and downloads; the
VTT, picture and timeline do not change. Source and comparison links are
scoped, receipt-pinned, byte-verified, private downloads.

### Setup for a private offline Studio

Use an existing local dedicated owner/default vault and retained
offline-native-narrated-claim-caption-1 export. The source must have its
completed verified narrated receipt, one pinned original narration track,
captions and real synthetic clip/phase evidence. The vault must be physically
separate from Studio data, already enrolled with its original physical
identity, non-symlinked, owner-controlled, and contain no app admission
authority. Never mount it as Studio's normal data root. Use trusted operator
configuration, not browser-submitted IDs:

- CUTLINE_V3_OFFLINE=1 and CUTLINE_V3_REVIEW_UI=1
- CUTLINE_V3_OFFLINE_NORMALIZATION_REVIEW=1
- CUTLINE_V3_NORMALIZATION_VAULT: absolute path to the separate enrolled vault
- CUTLINE_V3_NORMALIZATION_PARENT_RUN: exact retained source run UUID
- CUTLINE_V3_NORMALIZATION_PARENT_VERIFY_ATTEMPT: its committed Verify attempt UUID
- CUTLINE_V3_NORMALIZATION_PARENT_SHA256: SHA-256 of the canonical retained receipt

Run the existing Studio worker supervisor as usual. No CLI action is needed
when the owner uses Video reviews. The default workspace worker fairly gives
a turn to the separate local chain, which claims at most one Render or Verify
node per tick. Its dedicated compiler and worker lock are unchanged. Other
workspaces, public members, live mode, missing configuration, ordinary
legacy/standard renderer receipts, arbitrary uploads, and media from another
vault cannot submit to this feature. This change does not convert ordinary
legacy exports into eligible native source receipts, treat arbitrary mobile
uploads as input, or enable app purchase or publication.

The source is selected at startup, checked on each use and bound again during
admission and actual Render/Verify. A deterministic key creates at most one
comparison per configured source; a dropped response or repeated click checks
the same state. The POST does not launch media work itself. Restart preserves
existing holds and never relaunches synthesis. Quiet sources may hold and an
in-range source may have no level change. No arbitrary gain, automatic retry,
new TTS, paid requests, optional music, or listening verdict is introduced.

Hosted integration uses authenticated WSGI, genuine native Render/Verify and
a deliberate numerical calibration take. Its tone is not a spoken listening
sample. Use a separate matched original/after pair from the same genuine
retained spoken take for listening acceptance.
