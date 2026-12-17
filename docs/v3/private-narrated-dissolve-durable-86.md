# Durable private narrated dissolve (#86 / #87)

This is a separate, default-off 450-frame execution compiler for the fixed
two-shot native dissolve at frames 220–229. It requires two genuinely
completed private Verify attempts in the same owner/default workspace:
the audited silent dissolve visual master and the existing fixed narrated
hard-cut master of those exact two retained video sources in that order. It
preserves the narrator's exact program clock and canonical VTT; an actual
cue must span the complete blend. It does not retime, re-synthesize, infer
word alignment or support arbitrary edits or transitions.

A trusted local worker must first use the existing dedicated-vault enrollment
(the historical helper name includes "gain"). The physical workspace may
not be mounted as an ordinary app or as an old runtime; no default route
installs this mode. SQLite detects an unsupported later app-authority mount
and denies admission, claims, reopens and writes. The dedicated worker uses
the frozen local Worker state machine, an existing-only asset/work adapter,
and the #294 physical flock for protected ingest including cleanup. It does
not protect against process death during a filesystem write, untrusted
out-of-process writes or use of the root by an older installer. Nothing in
the frozen app installer is changed.

The immutable child descriptor pins both role-tagged parent run IDs, Verify
attempt IDs, revision and whole receipt digests, exact media and ordered
source pins, original VTT bytes, and the fixed transition profile. Both
completed receipts are reopened on one SQLite read snapshot. The final
writers and reopened child invoke both original authoritative Verify
proof readers on their own current shared SQLite snapshot. This includes
the raw narration WAV, retained timeline and measured edit as well as the
Verify bytes, original VTT, parent MP4 and shot hashes. These checks are
bounded file reads and static recipe validation only; no FFmpeg or
decoder process runs under the writer.

The child has its own three local attempts. Captions retains the exact
original sidecar under a new producer. Render loans the checked native
remux to its own worker spool and commits a child-specific output record.
Verify copies and independently decodes the actual committed child MP4,
not Render scratch or a second remux. It checks all 450 frame hashes and
native timestamps against the verified visual master, exact decoded PCM
and post-edit-list clock against the verified narrated master, and exact
retained child VTT and crossover. Node, claim generation, prior Render
producer, receipt, SHA and length are checked before the terminal writer
atomically commits the new child Verify receipt and its actual node
completion. A staged measurement, a parent receipt, or a completed Render
alone never counts as a child success. Fresh-store reopen checks those
bindings; a later hash cannot protect against unrelated post-check writers.

The hosted fixture uses actual local Workers for both parents, child Render
and independent Verify after restart. It tests a wrong and Render-only
parent, unchanged old receipts, no default Worker claim, no staged-output
success, missing raw narration or replaced child MP4 after genuine Verify
ingest, fresh restart with an unavailable original timeline or measured
edit, and cancellation before terminal Verify. The receipt is affirmative **technical** offline
evidence only, with no ordinary Review/download, publish authority, provider
call or account spend, deployment, arbitrary source/transition support, or
creative release qualification.
