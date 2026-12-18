# Private offline gain verification (#83)

The independent level observer is a scratch-only technical check for the
fixed synthetic 0.75× whole-take attenuation. The existing waveform
validator still checks clocks, source shape, quiet intervals, clipping
and the decoded tail. That validator alone is insufficient to prove
attenuation: an unchanged signal can share its shape and still fall
inside the original broad energy tolerance.

The new check binds the exact expected original and derived PCM digests,
verifies signed gain for every sample in the named window, and preserves
the identical surrounding bytes. It compares decoded and expected
energy independently for both channels using full 20 ms windows tied to
sample zero, excluding weak and incomplete windows. It needs at least
five informative windows per channel. The fixed synthetic band is
81%–121% of expected energy (±10% amplitude); if that band does not
separate the intended and original level, or if evidence is weak,
nothing passes. This is not LUFS normalization or mastering.

The hosted regression uses the same retained Flite take and plan from a
real offline Worker for two separate, genuinely encoded scratch AAC
files. Both clocked files must match speech shape; only the adjusted
file may satisfy gain evidence. Unit controls cover an unadjusted
single channel, low-information audio and a forged reference whose digest
is internally consistent. The original Worker export and revisions
remain unchanged.

No application or receipt consumes these diagnostics. A future private
child must pin an authorized original verified export, exact prepare
basis and fresh Render/Verify attempt, then require this observer on
the same sealed candidate before storing child technical evidence.
No routes, provider work, rights, publication, listening verdict or
full #83 closure are implied.
