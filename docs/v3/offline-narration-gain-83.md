# Offline narration attenuation proof (#83)

An isolated pure helper reassembles the exact existing offline narration
and silence plan from caller-verified fixture takes. It requires both
the expected plan digest and the original assembled PCM digest. It
selects one existing narration placement, applies a Q15 gain in
[0.5, 1) with signed nearest rounding (half away from zero), and returns
a separate 48 kHz stereo s16le derivative with the same sample count.
It never boosts, trims, moves, stretches, fades, or writes to any other
window. The result records the source revision/hash, original and
changed PCM digests, exact window and numeric sample peaks. The existing
PCM/workspace/resource limits still apply; expected digests are identity
checks, not a grant for an arbitrary caller or proof of normalization
provenance.

Hosted checks cover signed rounding, two independent takes, exact
zero-fill and silence preservation, invalid gains and stale pins.
A native test starts with a completed scoped local Worker export,
reopens the same original measured speech and timeline, encodes only
the adjusted program as a scratch AAC, and strictly decodes its
sample clock, waveform and quieter peaks. The previously saved export,
verification, run and all source hashes remain unchanged. This scratch
file is not a revised export, new immutable execution, or approval.

Optional music, speech from visual clips, and sound effects are not
admitted. An image reference approval, synthetic provenance or a
provided checksum is not an audio grant. Optional audio still requires
its own authorized and revocable grant and ingestion policy before
probing or mixing. This proves attenuation mechanics only, not live
routing, mix-edit admission, clipping/true-peak mastering, fade/ducking,
licensed audio, listener acceptance, production readiness or #83 closure.
