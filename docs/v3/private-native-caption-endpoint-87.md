# Retained caption endpoint against the actual native program (#87)

This hosted-only check drives the actual private narrated Worker twice. Both
runs create a fresh same-run Flite take, measured timeline and canonical
WebVTT. Their retained caption revisions are separate, but their VTT bytes,
raw speech bytes, measured cue endpoint and exact pre-AAC mix bytes agree.
The timeline places the complete original-rate utterance at the end of a
450-frame program. Any final sub-frame gap is normal measured rounding, not
a synthetic silence pad or a manually moved subtitle.

The unmodified render must decode to 450 video frames (15,000 ms) with a
continuous 720,000-sample AAC program, retain the late cue within one frame
plus WebVTT's millisecond rounding, and reopen the genuine private Verify
receipt. The negative changes only the final encoder's video filter to emit
448 real frames. Before the normal validator continues, ffprobe must show
exact 448 zero-origin consecutive frames ending at 44,800/3 ms, and the
unchanged AAC stream clock. The freshly generated, byte-authenticated VTT's
actual cue ends after the shortened picture. Those asserted endpoints are
not an estimate of the cue's exact timestamp; it is read from the retained
timeline in each hosted execution.

The first owning check is the *Render* native video-clock validator. It
must hold with `NATIVE_MUX_VIDEO_CLOCK`, preserving every source, raw
speech, timeline and caption asset and creating no completed Render,
attempted Verify, native success receipt or public export. The later
private `FINAL_VTT_CLOCK` comparison is defense in depth: a genuine
canonical caption with an out-of-bounds actual picture cannot reach it
without weakening the earlier clock check. The ordinary verifier has its
own canonical-byte and decoded-program checks; this evidence does not
claim ordinary Verify ran, or qualify lexical accuracy, private playback
after audio truncation, creative quality or publication.
