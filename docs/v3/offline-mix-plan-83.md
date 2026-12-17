# Offline soundtrack envelope (#83)

The opt-in `compile_offline_mix_plan` is a deterministic, pure description of
the existing measured timeline. It does not change the historical worker,
renderer, routes, output formats, speech, captions or asset approval. The
plan pins the validated timeline and full speech source hashes. It has no
path, subprocess, rights store, download or provider.

Output is 48 kHz stereo s16 at 1,600 samples per 30 fps frame.
Every declared audio placement receives a half-open output interval.
Narration uses the full original sample window and crosses cuts unchanged.
For a rational sample-rate conversion, both exact floor and ceiling output
counts are recorded. A consumer must verify the normalized count is one of
those values, pad the observed end to the exact assigned window with zeros,
and hold if the measured take cannot fit without trimming or stretching.
Both the admitted window and actual decoded output still need native QA.
Explicit silence windows are separate intervals of exact zeros in the PCM
plan, not permission to add room tone or music. AAC's decoded edge ringing and
tail remain distinct from the PCM plan.

The pinned attenuation-only, no-boost sample-peak ceiling matches the existing
offline mix. The policy is not a true-peak or target loudness claim. Native
clip audio is always muted. Music and SFX cannot enter via synthetic fields or
visual-reference approval: the repository's existing reference-rights grant
only covers image-to-video reference use. The optional lane is reserved,
always empty, and fail-closed until a trustworthy audio-specific admission
contract is implemented. Future audio grants must at least bind tenant, exact
asset revision/checksum, use scope and current approval/revocation evidence;
they must not allow an implicit background track or override explicit silence.

Remaining: authenticate source bytes at the consumer, use bounded native
resampling and verify PCM/AAC counts and silence; independently design and
test rights-backed tracks, fades/ducking, mix derivatives and reuse, delivery
targets/true peak where required, and human listening. No media was rendered
by the planner.
