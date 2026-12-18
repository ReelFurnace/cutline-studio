# Fixed private narrated dissolve rehearsal (#86 / #87)

This offline rehearsal authenticates two **completed** private Worker Verify
receipts in the same owner/default workspace: the exact #291 two-shot dissolve
and a proved synthetic narrated cut using the same two retained video revisions
in the same order. There is one exact 450-frame program, with a ten-frame
transition at frames 220–229. Its narration and canonical WebVTT are reused on
the unchanged absolute clock. A real cue must start before 220/30 s and end
after 230/30 s. A paired receipt with translation, shifted cue times, new media,
different source order, different duration or a different workspace is not an
eligible substitute. This does not transcribe, align words, or synthesize speech.

The new fixed command stream-copies H.264 from the verified dissolve and AAC
from the verified narrated parent with explicit clocks and an MP4 edit list.
The output has a scoped scratch lifetime. Strict native observations require:

- Actual continuous 720x1280 30 fps video: all 450 decoded frame hashes and every
  frame timestamp equal the verified dissolve, including the real blend.
- Actual continuous 48 kHz stereo AAC starting at sample zero, with 720,000
  program samples. Independent full strict decodes of the narrated source and
  new candidate must have identical bytes (including the observed AAC tail),
  and equal the prior receipt digest and decoded frame sample count. The
  blend start, midpoint and last frame must each contain nonzero samples.
- The checked original VTT bytes, cue extent and both final clocks agree. Both
  completed producer receipts, their source assets and both scratch output
  seals are rechecked before returning, and at clean context exit.

Stream copy does not itself prove timing or source retention; the native checks
above are mandatory. FFmpeg [stream copy and timestamps](https://ffmpeg.org/ffmpeg.html#Streamcopy)
and the pinned [MP4 edit-list/timescale implementation](https://github.com/FFmpeg/FFmpeg/blob/n6.1.1/libavformat/movenc.c)
are reference behavior, not evidence of a passed hosted execution.

No arbitrary transition or media input, no fallback to nominal clocks, no edit
to an existing qualified render, no new output row or receipt, and no ordinary
worker route, account/provider action, release or creative qualification. The
scope assumes private app-owned storage during the rehearsal, not a hostile
filesystem after the last bounded hash. The hosted fixture creates both source
receipts through the real local Worker, reopens the same workspace with fresh
stores, denies a completed Render-only source, and measures the actual combined
candidate without persisting it. Run checks only in GitHub CI.

**Next durable boundary:** create a distinct default-off compiler that pins both
parent Verify IDs, whole receipt digests, ordered exact source revisions and the
fixed remux profile. Its dedicated Worker should privately copy only this
checked MP4/canonical VTT into the active Render spool, bind actual asset
producer attempts, then independently validate retained bytes and clocks in a
separate exact Verify attempt before committing a new receipt. Reopening, cancel
and mount behavior must use that third attempt's own fence, not either parent's
success status. General clips, changed narration windows, creative acceptance
and an owner-facing Review route are separate.
