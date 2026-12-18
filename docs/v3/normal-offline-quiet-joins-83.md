# Normal offline Render: pinned quiet narration joins

This is the dedicated Render recipe for a versioned ordinary offline owner
graph with retained narration. Generic Create, ordinary plan preview/admit,
Director import and timing endpoints retain their previous behavior. A matching
private Review admission may pin the recipe; it is not a public request
parameter. Already admitted graphs carry their exact mix pin across process
restart. Older workers do not recognize the new compiler version and hold it
instead of producing the wrong soundtrack. Earlier API, Director, timeline,
render and PCM bytes remain exact for lifecycle and rollback witnesses.

Actual Render uses its measured source PCM, not a new voice/model request.
The measured 10 ms guard on each side must be from different retained
synthetic sources, contain no supported protected caption windows, be quiet
in both channels, and have no assembly padding at the join. Only the center
5 ms per side is attenuated. Any ineligible boundary retains the exact mix
and records a bounded reason; this is not blind noise suppression or a
phoneme detector. Per-join evidence records source revisions, sample index,
before/after edge steps, and original/result PCM digests. No delay, tempo
change, overlap, new purchase, or change to the authored silence, caption
sidecar, or underlying source bytes occurs.

Hosted fixture exercise: verify the unchanged authenticated ordinary preview, then use trusted
fixture admission to bind two measured tones (24 kHz mono and 48 kHz stereo),
restart without using a mutable render switch, run the ordinary worker on two moving clips
with native audio, and download and independently decode its actual MP4 and
matching VTT. The expected evidence is two active narration regions, zero
decoded audio inside explicit silence, no clipping, unchanged exact source
artifacts and caption timestamps, and a tapered join pinned to both source
revisions. These are engineering calibration signals, not actual speech
listening or rights-backed audio evidence. Earlier separately reviewed spoken
normalization evidence does not cover a new join-specific listening claim.

Optional music, SFX, ambience, ducking and unsupported input provenance still
cannot enter this path. No deployment, provider authority, or global
normalization activation follows from this offline profile.

## Visible owner Video Review
With `CUTLINE_V3_QUIET_JOINS=1` and private offline Video Review enabled, an
owner can choose **Quiet narration joins** on an already verified ordinary
run with two or more retained takes, and confirm a separate render. The
server verifies exact prior output, Verify and VTT, and binds the existing
sources before admitting a new, immutable local copy. The same confirmed
action recovers that same saved copy if repeated. No new speech, shots,
provider cost or modification of the original. A bound join outside protected
caption windows is required, and the worker still confirms low-level signals
against the actual source. The new Review copy grants playback and downloads
only after normal verification. This is not enabled in default Create,
Director import or public/live accounts.
