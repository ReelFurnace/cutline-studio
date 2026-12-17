# Same-attempt native AAC and visual cut observations (#87)

The private synthetic hard-cut rehearsal now has a fixed, joint mode.
The same bounded attempt strictly decodes the candidate to PCM, observes the
AAC frame clock, and observes presentation timestamps plus independently
calibrated crops at the selected cut boundaries. It verifies the candidate
and strict PCM digests, sizes, and temporary file identity before, between,
and after those observations. It also rechecks the existing normalized slots,
WAV, and completed-speech binding. No external proof or path is supplied or
returned, and both observers share the same deadline and cancellation guard.

Hosted fixtures exercise an uneven 121/159/170-frame cut with measured,
explicit silence, a deliberately shifted native crop observation (the frame
clock must reject it), and a byte-identical private file replacement between
observers (file custody must reject it). A wrong or unknown marker remains
a diagnostic and does not confer any quality or export decision.

This is not an application render receipt or a proof against replay from an
independent byte-identical attempt. The temporary file identity only guards
current private custody. No VTT sidecar is emitted by this rehearsal, and
caption delivery and narrated waveform fidelity remain unassessed. No
worker rollout, candidate publication, provider request or paid path is
enabled.
