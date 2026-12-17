# Sealed native synthetic speech preparation (#83)

The local diagnostic `prepare_scoped_fixture_speech` uses an already-authorized
`AssetStore` and an exact completed, uncancelled synthetic fixture run in
Review. It resolves the saved same-run timeline, asset map and producer
requests before decoding and rechecks that binding after decoding. It
prepares exactly one named narration placement and does not accept a path, a
runner, an optional track, or provider credentials. It returns
`NativeFixtureSpeech`: original asset/immutable bytes, checksummed prepared
PCM, timeline/plan digests, measured signed sample peaks, observed frame
count, and the attenuation applied. This is not a worker, upload or route.

The adapter holds non-s16 originals and malformed or clipped source bytes.
It authenticates source bytes using their verified asset descriptor and
checks the private snapshot before and after FFmpeg. The bounded offline
runner uses fixed file aliases, one 48 kHz stereo s16 PCM output, no shell or
network protocol, no trim/stretch and no gain above unity. Floating point is
retained through resampling and attenuation until final conversion. The
source-peak-derived attenuation never replaces output verification:
the produced count must be one of the plan's exact rational floor/ceil
candidates and a sample peak above the existing ceiling is a hold, not an
additional automatic gain pass. AAC and true peak are not measured here.
Cancellation and errors drop the temporary directory; no output is published.
The per-take memory, subprocess, stdout, timeout and file size envelopes are
bounded independently of any caller limits.

The native test definitions exercise local FFmpeg format/count/handoff and
scratch cleanup, and fail before media on malformed scope, clipping or
cancellation. The completed-worker wrapper check reuses the existing narrated
render to assert exact source/timeline hashes, successful assembler handoff,
silence, unchanged history and pre-tool holds for a foreign workspace, silence
placement and mismatched input. This change intentionally does not wire the
pipeline to use it.
A pre-completion worker would need authority for exact current in-flight
inputs and a revocation/cancellation checkpoint of its own. Hosted native
integration, verified PCM/AAC export, audio-specific rights, fades/ducking,
mix editing/reuse and listening remain separate.
