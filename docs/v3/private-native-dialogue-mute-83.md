# Native clip dialogue muted under selected speech (#83)

The hosted fixture attaches one known local Flite sentence as AAC to
each of two retained visual sources. It independently decodes nonzero
native speech from those exact asset bytes. A private scoped Worker
synthesizes a distinct selected Flite sentence under its own immutable
audio claim and renders a cross-cut narration with explicit silence
before and after it. All media and dialogue are synthetic.

The test reconstructs the zero-filled 48 kHz stereo reference from the
verified selected WAV and saved mix plan, opens the exact retained MP4,
and independently decodes its AAC. The native clock, waveform, bytes
and cut duration must match the completed private Verify evidence. An
early interval has actual native speech in its source but stays digitally
silent in the final AAC. The cross-cut speech matches the selected
reference. As a comparison negative the test mixes independently decoded
native speech into a separate reference; the retained AAC must not match
that competing waveform. The negative is not a second export.

This is technical evidence for a fixed synthetic profile. It is not
transcription, proof of exclusion below the comparator thresholds,
listener approval, loudness mastering, rights approval, fades, ducking,
general source support, or #83 closure. It makes no provider requests
and changes neither runtime nor publishing.
