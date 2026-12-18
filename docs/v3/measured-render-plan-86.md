# #86 measured render plan, offline preparation

This is a *pure*, default-unwired plan for a future #86 worker/backend. It does
not create a run, open a source, call FFmpeg, enable profiles or authorize spend.
#84/#82 acceptance and #86 native integration still gate execution. Current
runtime behavior, existing 15–60 second rendering envelope and all old saved
graphs are unchanged. Crossfade arithmetic is **not** a working FFmpeg fade.

## Planner boundary

Obtain the exact edit through #84's authenticated `reopen_measured_edit` and
collect a `dict[revision_id, size_bytes]` from the same authorized asset store.
Pass both to `plan_measured_render`. The caller is responsible for obtaining
those objects from retained immutable bytes; neither a directly constructed
`MeasuredEdit` nor supplying a matching JSON digest grants authority. The
planner uses #84's shared placement checks rather than a separate editor schema.
Canonical plan bytes bind the exact edit digest, retained revision/sha256/size
and current resource allowances. Materialized file names, editor prose, cue
strings and paths are deliberately omitted from the command input contract.

- The listed operation windows use exclusive endpoints. A cut joins at the
  next clip's absolute `boundary_frame`. A crossfade duration is its explicit
  overlap, at that same offset into the preceding **accumulated**, zero-origin
  composition. Use exact rational frame values until the chosen backend's one
  conversion point, then test the actual one-frame neighbors. Never discard a
  declaration or silently replace it with a cut. Two-/five-shot vectors and
  independent audio clocks are defined in the hosted regression source.
- Video input trims apply **after** normalization to the output cadence. Only
  normalized slots are fed into transition jobs. Narration uses the full
  measured PCM and independent output sample windows, with bounded rounding
  silence and original delivery rate. Source-native video audio is discarded.
  Caption proof follows its #82 edit binding and delivery remains exact sidecar
  WebVTT, not a filter expression. Background/rights-backed audio needs #83.
- The plan reserves aggregate scratch for distinct retained snapshots,
  normalized clips, **at most two** reusable composite stages, one resampled
  narration take at a time, mixed PCM, the MP4 candidate, its decoder
  verification PCM with AAC tail, and control files. These are file ceilings
  with a preflight free-space floor, not unconstrained encoder targets or
  guarantees about actual usage. If an intermediate cannot fit, hold with an
  actionable reason. Enforce actual free disk and remaining byte allowance
  independently before the first file and as each write occurs. Preserve the
  existing mixer memory allowance and decoder per-file caps; leave available
  free-space headroom. Profiles only tighten the current bounded envelope.
- Use one monotonic operation deadline, bounded per-process/per-segment
  limits through `ToolRunner`, cancellation fences and private canonical
  work directories. Use existing preflight tooling, plus observed `xfade`
  only for fade plans. Neither an installed filter name nor these clock
  vectors proves exact decoded output. Command paths are verified private
  slots only; hard-code demuxers, protocol restrictions, disabled MOV data
  references and no shell/stdin/overwrite in the consumer. Apply format,
  codec and tool version checks to executable preflight, not to user input.

## Integration sequence once dependencies clear

1. Rebase/retarget the reviewable plan module, its tests and this document
   against the then-verified development tree; keep #242's test-only patch
   separate. Re-run exact hosted checks. Do not change #84's measured-edit
   digest or assumptions, or overwrite legacy serialized graph identities.
2. Integrate through an explicit, versioned offline worker dispatch that
   accepts only the reviewed profile and exact edit/plan pins. Reopen
   retained edit and scoped source inventory before any media operation.
   Verify/snapshot input bytes under bounded no-follow reads and hand those
   same authenticated bytes to the decoder; do not reuse unverified
   paths. Guard expiry/cancellation and historical retries. No availability
   expansion or legacy route activation is inferred.
3. Execute cut/crossfade filters with actual FFmpeg/ffprobe on the target
   native worker. Use the 450-frame two-/five-shot vectors from
   [the separate QA handoff draft PR #242](https://github.com/ReelFurnace/cutline-studio/pull/242), real decoded neighbors,
   independent PCM/caption windows and required negative preflight paths.
   Retain verified evidence for #87. A test plan, no-network fixture or
   successful hosted suite cannot close the creative acceptance gate.
