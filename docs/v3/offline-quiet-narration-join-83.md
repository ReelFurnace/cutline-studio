# Fixed synthetic quiet-edge taper (#83)

The existing native fixtures already prove that selected external speech
replaces measured embedded dialogue and that explicit silence stays silent
even when raw visuals contain sound. The existing private gain derivative
does not change narration joins. This add-on addresses one narrower gap:
reduce a measured raw PCM step at an explicitly selected adjacent pair,
without cutting, overlapping, retiming or altering identifiable utterance
windows. It is not installed in normal or private app workers.

The trusted synthetic caller supplies independently pinned existing plan and
assembled source digests and the exact ordered pair of distinct placements.
Every sample at both edges must come from the prepared source, not assembly
padding. The entire observed stereo 10 ms band on each side must be outside
the measured caption windows and no channel sample may exceed 32 signed s16
units (about -60.2 dBFS sample peak). This conservative engineering threshold
is not a human speech or hearing guarantee. An unmeasured caption, padded
edge, wrong selection or changed input, loud sample in either channel, or no
measurable step returns a hold without exposing changed bytes.

Authorized changes use a fixed two-sided linear integer ramp over 5 ms per
side. It is unity at each inner-program-facing endpoint and zero immediately
before and after the join. Signed rounding is deterministic. Samples have
identical positions, lengths and channel counts; both ramps are attenuation
only and neither channel's maximum observed adjacent step may worsen across
the whole guard. The baseline, entire mix outside those two ramps, authored
silence and the exact canonical VTT remain unchanged. The result records
baseline/result/caption digests and original/tapered numerical edge witnesses.

The hosted fixture checks the signed ramps, exact unaffected regions including
late programme samples and authored silence, and rejects high or unknown edges
and potentially protected utterance intervals. A separate hosted native test
uses actual mono 24 kHz resampling and stereo 48 kHz calibration inputs. Both
untapered and tapered signals are encoded and independently decoded as AAC.
It checks the real continuous zero-origin clock, equal decoded coverage,
nonclipped waveform and bounded near-join energy without assuming AAC preserves
individual tiny samples or guarantees an audible improvement. The synthetic
signals are not listening or phoneme evidence; no sample is trimmed.

No capture, consent/rights grant, optional music/SFX/ambience, native dialogue,
ducking, provider calls, mastering targets, true peak, human intelligibility,
worker/Review change, or publication authorization. Adding this to a real
narration product path requires its own approved profile, scoped retained
evidence and listening validation; #83 remains open.
