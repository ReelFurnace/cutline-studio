# Bounded synthetic waveform evidence (#87)

An actual AAC render may have the correct duration and a nonzero peak yet
lose the last words, shift one channel, or replace a quiet beat with sound.
This check consumes the exact pre-AAC stereo PCM programme and the strict
decoded PCM already in one owned attempt. It verifies both digests, the
48 kHz stereo zero-origin continuous clock, whole decoded peak and bounded
AAC tail. It must not be called with browser-provided observations or used as
a replacement for authenticated custody.

The comparison uses fixed 20 ms windows and integer per-channel energies
and correlations; no time shift, rescaling, or channel averaging can hide a
difference. Informative windows must match polarity, energy (within a 4x
energy ratio), and squared correlation (at least 0.72). A known quiet
window or bounded decoder tail cannot contain substantial extra energy.
At least five informative windows are required for a narrated match. An
explicitly silent programme requires literal zero samples, including the
decoded tail. Ambiguity is not a pass. Thresholds are a deliberately narrow
synthetic diagnostic, not a loudness, transcription, mastering, or creative
acceptance specification.

Hosted fixtures use actual local Flite speech and AAC encode/decode, compare
an unchanged source with erased late speech or added quiet-section sound, and
verify zero-signal, clock, digest, channel, cadence and cancellation failure
paths. Only scalar facts and digests can leave the observation. No helper
here reads a path or persists PCM, and no route, native mux, worker,
publisher, or historical pin changes. Attaching these facts to a durable
exact render receipt and testing the integrated export gate are separate.
