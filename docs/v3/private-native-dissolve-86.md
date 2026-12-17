# Fixed private native dissolve calibration (#86)

This adds one actual offline native executor and hosted evidence, not a
release capability. The caller explicitly uses `plan_private_dissolve`
and `rehearse_private_dissolve` with the saved measured-edit revision,
edit hash, exact recipe hash and its trusted retained asset scope. It
reuses the normalizer's immutable synthetic-source custody and strict
native export inspector. It does not install a route or Worker registry,
admit jobs, write a success receipt, retain an export path or authorize
spend. The existing hard-cut and long-silent command identities,
planner contracts and default activation stay unchanged.

## Fixed contract

- Two distinct retained source revisions clipped to their first 230
  output frames, already normalized to 720×1280, 30 fps with verified
  zero-origin timestamps. The first placement is [0, 230), the second
  [220, 450): exactly 10 overlapping frames and 450 output frames at 30
  fps, not 460 frames or a replacement cut. The hosted sources exercise
  differing input sizes and frame rates before normalization.
- Require explicitly declared full silence and no caption proof or
  cues. The private note-only WebVTT says captions do not apply.
  Narration or captions are **unsupported**, never dropped silently.
  AAC is an independent 48 kHz stereo zero PCM program of 720,000
  samples per channel and a bounded, zero-valued decoded encoder tail.
- Preflight actual `xfade` discovery before processing normalized
  media. The only filter is a literal FFmpeg `fade`, not application
  text or the unrelated randomized FFmpeg `dissolve` enum. Set matching
  yuv444p inputs on 1/30, then encode the final output in yuv420p
  without resetting away missing output timestamps. [FFmpeg n6.1.1
  rescales fade duration](https://github.com/FFmpeg/FFmpeg/blob/n6.1.1/libavfilter/vf_xfade.c#L1956-L1975)
  and [offset](https://github.com/FFmpeg/FFmpeg/blob/n6.1.1/libavfilter/vf_xfade.c#L2133-L2174)
  from microseconds to the filter timebase. The literal 0.333333 and
  7.333333 seconds map to exact frame ticks 10 and 220 on that clock;
  actual pinned-host output still has to prove the clock and blend.
- Existing measured-stage file/byte/free-disk caps apply; the extra
  full-frame filter requires at least a 256 MiB process allowance. The
  same private normalization/spool owner, time budget, cancellation and
  process isolation cover all actual native stages, including exact
  frame checks, final retained-byte rechecks, and the small sample
  decodes. No full-resolution frames are copied into Python.
- The final validator reads exact native frame timestamps and exclusive
  end (230,400 ticks at 15,360 Hz), strict AAC, and verifies retained
  slots and candidate bytes. In the calibration, gray samples at
  program frames 219/220/225/229/230 must match their actual normalized
  source and expected blend; midpoint needs substantial difference
  from each source. Unclear source contrast holds as inconclusive.
  These samples are limited technical evidence, not creative approval.

## Hosted evidence and next component

The integration fixture invokes the intended executor using a real
persisted measured edit, scopes the isolated native output, checks both
transition neighbors and an interior blend, and verifies exact duration
and silence. It rejects another overlap, unsupported narration and
ordinary hard-cut substitution. A separate missing-filter negative masks
only the capability inventory returned by the actual tool and proves no
normalization or mux starts. No arbitrary transition, licensed audio,
staging or public/default behavior is included.

To turn this into a real private Worker/Review export, add a distinct
immutable private compiler/revision profile that stores the authorized
measured-edit revision/digest and overlap recipe before claim; require
completed timeline/caption bindings before Render, admit only the compatible
worker, retain the exact validated MP4/VTT and attempt-scoped evidence
atomically, and have the actual private Verify rebind those exact producer
rows after restart before exposing Review. The old compiler must stay
opaque to the new profile, and no hard-cut projection may remove the fade.
Narration/caption transitions need their own proof (absolute PCM/cue
bindings without retime, measured decoded output, and cross-dissolve
caption retention). This first executor does not complete those pieces
or close #86.
