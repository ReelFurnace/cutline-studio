# Private pinned WebVTT witness on the joint native candidate (#87)

The separate fixed private VTT rehearsal uses the same attempted render,
AAC decode, and native cut observations as the joint AV rehearsal. It refuses
narrated mode unless the complete pinned cue proof still matches the exact
completed speech origin, execution, source timeline and unchanged placements.
An explicitly silent edit emits the canonical not-applicable zero-cue track.
This does not change the existing isolated AV modes.

The canonical UTF-8 sidecar is created exclusively under the shared deadline
after the last marker control file has been removed. An independent no-follow
rehash must match the pinned bytes and temporary file identity. The sealed
candidate and PCM are checked again with the same origin and mix inputs.
The last cue must fit the actual presented video endpoint and audio program
clock. Only digest, byte count, coverage/endpoint and proof identities leave
the owned scratch context. The projected edit timeline digest is intentionally
distinct from the source caption proof's timeline digest.

Hosted tests reuse the exact pinned Flite fixture with a cue spanning a new
native cut, a reject-before-mux check for missing proof, and a same-length
sidecar alteration whose digest cannot satisfy the original bytes. This
checks an utterance-window sidecar, not word alignment, auditory transcription,
waveform equivalence, durable receipt custody, publication, or real-user
acceptance. No worker route or durable asset is added.
