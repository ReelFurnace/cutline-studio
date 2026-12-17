# Private Verify hold receipt (#87)

This additive optional internal worker handler checks the real current local
Verify claim in the original workspace transaction. It is not part of the
ordinary handler mapping, application API or deployment. It records that the
existing completed render and VTT **lack same-attempt native evidence**, then
stops Verify without producing a verification asset or offering any export.

The immutable receipt binds the execution revision, authenticated scope,
Verify node and **attempt**, materialized request, and exact completed
producer attempts and bytes of the existing timeline, MP4 and VTT. The VTT
must match the expected bytes from the pinned timeline. The writer does not
accept a user-supplied candidate, digest or evidence; no filesystem paths,
fencing token, PCM, captions text, or provider credentials are persisted.
Missing/unsupported provenance, cancelled or stale claims, changed bytes and
interrupted-output reuse hold. Private receipt creation does not complete,
requeue or settle a run. The existing worker owns the failed Verify state.

A reopened receipt is identified by the exact run and Verify attempt, not
the latest run or equal bytes. It resolves the saved graph again, rechecks
the retained bytes, and rejects a malformed/tampered receipt. It cannot be
used as authority for a new claim, Review, publishing, creative approval,
spending, or provider dispatch. This is not protected against rewriting or
restoring the entire workspace outside the application.

The hosted native fixture uses the actual existing worker/render and VTT,
then checks restart, cross-run/attempt identity despite equal predecessor
bytes, missing active claim, mutated real files, and the unchanged export
gate. Binding private native mux, waveform and VTT proof to a genuinely
produced application candidate remains a separate integration step.
