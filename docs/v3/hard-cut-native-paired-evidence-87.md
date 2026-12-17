# Private paired native evidence (#87)

A new fixed offline entry keeps the exact assembled pre-AAC program,
its audio-only WAV seal, the independently strict-decoded candidate
samples, AAC sample clock, native cut observations and the VTT sidecar
inside the same owning attempt. Existing native reprobe entry points
and result types are not changed. This entry intended only for the
existing 15–60-second pinned synthetic profile.

The waveform observer takes the immutable bytes already checked by
the mux assembler, never samples reconstructed from the candidate.
It independently reopens the strict PCM by bounded no-follow read
under the same runner clock, verifies the pre-AAC and exact decoded
pins via #265, and requires the outcome appropriate to the speech
or silence policy. Even a correctly sized, clocked, sealed AAC signal
holds if its waveform is different or inconclusive. The candidate,
PCM, WAV, sources and sidecar are rechecked before the owned scratch
closes. Only structured technical facts and hashes leave; no byte
paths, PCM, creative result, or publication decision are returned.

Hosted coverage exercises the pinned Flite sentence across an
actual cut with measured VTT, and a separate actual zero AAC
program and tail with zero cues, both fused with native marker
observations. Private adapter controls distinguish wrong content with
a matching strict rate/count/hash from a same-extent decoded file
changed after its seal. An invalid or uncertain waveform is not
reported as a paired witness. This is still not lexical alignment,
mastering, or verified human caption acceptance.

## Durable boundary not provided by this rehearsal

The scratch scope is not a graph-owned render attempt. The preview
cannot supply a durable `CandidateSubject` or prove non-replay across
separately rendered byte-identical output. A later worker-owned
local render/verify step must admit the current scoped recipe,
bind the verified candidate and actual VTT revisions to its durable
attempt and producer, and atomically record those identities with
final evidence under the ordinary writer fence before review
publication. Reopen and interruption paths must verify that exact
binding and retain earlier approved exports. No fake run/attempt
identifiers or hashes are treated as receipts here.
