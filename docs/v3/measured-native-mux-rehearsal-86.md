# Offline hard-cut mux rehearsal (#86)

Use a freshly reopened, scoped measured edit and exact recipe digest. This
opt-in diagnostic opens all normalized slots, in order, in one private attempt.
It accepts explicit full silence, or one whole narration whose placement,
absolute 48 kHz sample window and exact source identity/format are identical to
an authenticated completed synthetic run in Review. A run ID only locates a
record within existing scope; it is not authority. Audio preparation is clamped
to the same absolute native-phase deadline (after recipe resolution) by its
cancellation callback. Reject tighter inherited limits before touching media
if the fixed #83 preparation runner cannot honor them, including any higher
free-space reserve. The preparation
spool is nested in the owned mux attempt and cleaned before muxing.

The exact assembled PCM is wrapped to exclusive basic stereo s16 WAV. PCM
and WAV identities differ and are checked independently. The native FFmpeg argv
comes only from the reviewed recipe. Every normalized input and the same sealed
WAV are checked before and after use; the candidate is checked around strict
full video decoding and a bounded AAC decode. Require actual zero-origin 30 fps
timestamps/tail plus exact audio metadata start and duration, with no more
than one AAC frame of decoded tail. Explicit silence must also decode to zero
PCM. The positive hosted fixture is a 24-second program. Other durations are
not assumed to have exact representable container endpoints, including duration
not on an integral millisecond. Reject incompatible observations instead of
trimming or padding to get a pass. The owned
video and speech sources remain unchanged.

One rehearsal returns only temporary byte identities and numeric observations.
It does not return paths or publish, persist final media, or connect any worker,
provider, credentials or routes. Upstream edit reopening is separately reviewed.
Scratch and child limits are bounded, and the assembly buffer is conservatively
budgeted; these are not OS-wide memory/disk quotas or protection against a
privileged same-UID writer. #87 still needs final export identity at visual cut
neighbors and the exact VTT sidecar, checked narration waveform and historical
availability/producer fencing. Technical scope does not imply creative review.
