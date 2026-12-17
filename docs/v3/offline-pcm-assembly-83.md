# Trusted synthetic PCM handoff (#83)

The internal `assemble_offline_fixture_pcm` has no route, subprocess, file or
store calls and authorizes nothing. Its trusted caller must resolve the
canonical workspace-scoped plan and source revisions, verify current local
fixture authority, and control the native PCM preparation. The dataclasses
are not credentials or attestation. A hash proves input identity and retained
handoff integrity, not that arbitrary prepared audio was honestly transformed
from the original. Do not expose this as a lossless resampler or an upload API.

The original WAV hash, revision, synthetic provenance, measured header layout
and all original sample frames are checked against each placement binding.
Every prepared input must be little-endian interleaved 48 kHz stereo s16 with
its own byte checksum, no missing or extra PCM beyond the pinned rational
floor/ceil output count, and a positive measured signal at or below the pinned
attenuation-only ceiling. The assembler never changes gain, stretches, trims
or fades. Its one prezeroed program buffer permits writes only at planned
narration starts and only for the verified count. Declared silence and the
bounded resampler remainder stay zero. Native clip audio and optional music
or SFX never enter the assembly.

The program is bounded to 11,520,000 bytes (60 seconds); output finalization
may briefly hold one equally sized immutable copy. Original WAV bytes are
bounded in aggregate to 24 MiB, original frames are verified in chunks, and
the helper does not allocate a per-take resampling buffer. The native caller
also needs to enforce its own resource envelopes before producing inputs.

Still required: native preparation and ownership/provenance handshake, a
worker adapter with cancellation and atomic publish, exact measured
resampling/ABI coverage and independent AAC validation, plus rights-backed
music/SFX, fades/ducking, mix editing/reuse and listening acceptance.
