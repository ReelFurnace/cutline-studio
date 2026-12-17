# Ordinary technical export status in Review

A private owner can open **Technical export check** in Video reviews and read
the saved Verify result for the current execution. This requires a private,
non-live Studio started with the existing offline Review UI; a request cannot
enable it. Public and live deployments do not expose this result.
The check does not queue a render, contact a provider, reserve money, change
an attestation, or approve creative quality or production release. The
status lookup reads the existing workspace's saved data. On a cold
workspace the standard V3 factory can initialize its own empty schema and
directories, so this is not a promise of zero cold-start filesystem writes.

A pass names the exact execution, video and Verify revisions. The read checks
their immutable producer attempts and materialized dependencies, reads the
saved Verify/timeline/captions, and checks the MP4's current SHA-256. Missing
or mismatched bytes hold the status; incomplete, cancelled and separately
edited runs do not inherit a pass. An opaque private native run is reported as
unavailable, exactly like a missing run. The ordinary result is not a #87
private native success receipt and grants no delivery or release authority.

A recorded Verify failure is shown only if the immutable Verify artifact
actually recorded it. A worker that stopped before producing Verify evidence
instead leaves the run on hold. For a known portrait/video-clock, AAC-track or caption-sidecar
rejection, the panel gives suggested checks only when the current
failed local Verify node, latest failed attempt, pinned inputs, and saved
failure event agree. Otherwise it keeps the generic hold. Tool messages,
paths and internal attempt identifiers are never returned.
This panel does not change download behavior.
The hosted regression uses real authenticated WSGI and an isolated DOM
harness; it is not a Chrome playback or browser-rendering qualification.

The hosted caption fixture retains a real worker output whose last WebVTT cue
ends one millisecond after its exact 24-second video. The ordinary Verify
claim rejects the retained caption bytes; no media is offered for that run
and Review displays an actionable, scoped caption hold. An independent
same-length byte error in a previously verified sidecar is denied on GET,
HEAD and range reads; the technical status holds until original bytes are
restored. This does not establish word alignment or caption creative quality.

A separate coverage summary describes what the retained report observed, not
what a pass implies about unmeasured media. Ordinary Review displays the actual
count of reduced video samples, or the native long profile's two per cut. It
distinguishes overall decoded sound presence, verified declared silence, and
matched waveform windows for the pinned narration profile. Samples do not
entitle the app to claim continuous black/freeze detection, individual spoken
words, or creative quality. Missing coverage metadata leaves the existing
technical verdict unchanged and is shown as unavailable.
