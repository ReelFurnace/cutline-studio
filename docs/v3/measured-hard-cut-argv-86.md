# #86 fixed hard-cut command recipe

This is a **pure, unwired** derivative of the reviewed
[measured render plan](measured-render-plan-86.md). It emits immutable
argument arrays, file aliases and resource bounds. It never invokes a program,
admits a run, snapshots a file, deploys or qualifies output. The first profile
allows **2–5 video placements** with cuts only and inherits the existing
450–1,800-frame envelope. Overlaps hold explicitly; there is no cut fallback.

- Normalize each slot by its existing integer trim on the 30 fps grid, reset
  PTS and pin encoder and track clocks. A declared video clip's audio is never
  mapped. The final graph uses video-only concat with start-zero inputs, then
  resets presentation timestamps to the 30 fps frame ordinal. Unlike a concat
  playlist with rounded segment durations, the final exact timing is not
  inferred from encoded container durations. This design uses a second encode;
  scratch, memory, exact cadence and quality still need native verification.
- The single 48 kHz stereo PCM input is independent of cuts and must already
  be prepared from the retained exact narration/silence windows. Recipes
  retain the full native sample count/rate, absolute output sample windows
  and visual-audio discard policy. Do not pass a separate mix per clip or pull
  unverified original paths from the asset store. Require actual mix count and
  stereo profile before mux; use the existing verified mix primitives only
  when they read the authenticated snapshots. #83 owns broader mix provenance
  and policy. VTT remains a separately verified sidecar, not a filter or input.
- The future consumer must resolve scoped revisions, prove each immutable
  snapshot's size and SHA in a private no-follow workspace, and pass only
  those aliases and newly created intermediates to the process. Preflight
  actual bounded FFmpeg/ffprobe, required formats/filters, no-reference MOV
  options and storage. Pass arrays verbatim to ToolRunner; no shell, command
  interpolation, caller-supplied aliases, external URLs, overrides or overwrite.
  Use one monotonic deadline and remaining total scratch; enforce each stage
  cap, check space and re-probe each normalized slot's exact frame count/timebase
  before joining. Missing, short or incompatible intermediates are holds, not
  a reason to pad, trim or generate a source.
- Bench native two/five-cut controls before any integration. Their one absolute
  39,600-sample/16 kHz take crosses one/three cuts; surrounding silence and
  720,000 total planned samples must agree with decoded AAC. Inspect first/last
  and one-frame neighbors with the #87 witness plan. Neither pass-through frame
  mode nor a route-free argv test proves the mux clock; require strict profile,
  exact primary decoded count and zero origin, actual endpoint and bound
  output+VTT hashes. Do not expose the provisional result before verification.
  Exercise resource/cancel/rollback as in the measured plan handoff.

References for the chosen tool semantics: FFmpeg
[video options and timestamp policy](https://ffmpeg.org/ffmpeg.html)
and [concat and timestamp filters](https://ffmpeg.org/ffmpeg-filters.html#concat).
The hosted unit definitions in this patch check recipe shape, not those
runtimes. Preserve all legacy exports, historical compiler behavior and
current restrictions while #84/#83 and native #86/#87 acceptance remain open.
