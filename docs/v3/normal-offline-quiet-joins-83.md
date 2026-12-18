# Normal offline Render: pinned quiet narration joins

In a private owner Studio with offline Review enabled, the optional startup
setting `CUTLINE_V3_QUIET_JOINS=1` pins the new mix profile on **new** ordinary
preview graphs containing at least two narration segments. Admission, actual
Render/Verify, and Review delivery reuse existing paths. No request can select
the profile, and neither hosted public users nor live mode can newly admit
it. Once a graph is admitted its policy survives worker/server restart and
does not depend on the later environment setting. Historical unpinned
previews, runs, artifacts, and fixed private normalization stay unchanged.
Both the historical graph/PCM files and their Director byte pins stay intact.
The new renderer uses a distinct compiler version; an older worker holds that
graph as unsupported rather than silently rendering with the untapered recipe.
A saved but not-yet-admitted preview or timing proposal cannot start after
the opt-in is disabled. Replays and already-admitted work keep the original pin.

This activates the authenticated ordinary V3 preview/worker backend and adds
a private owner action on a completed ordinary **Video Review**. The owner
explicitly confirms a separate offline render. The action requires the exact
old execution, original producer/Verify receipt and retained sources, admits
a new immutable run with bound originals, and remains idempotent for the same
saved source. If no caption-unprotected candidate boundary is found it holds
before admission. The normal Review readback grants its MP4 and VTT only after
actual Render/Verify. No legacy Create form or Director import changes.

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

Hosted fixture exercise: submit the genuine authenticated ordinary
preview/admission, bind two measured tones (24 kHz mono and 48 kHz stereo),
restart with the opt-in absent, run the ordinary worker on two moving clips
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
