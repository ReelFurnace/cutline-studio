# Measured edit revision v1 (#84, offline)

`cutline.v3.measured_edit` compiles and persists an independent multitrack edit
from retained media. It takes an already-authorized, scoped `AssetStore`; it is
not registered as an HTTP route, does not admit a worker run and does not quote
or authorize a provider request. The default worker, existing timing API,
historical timelines and product duration ceiling are unchanged. This is an
opt-in compiler/reader contract, not rollout or native-volume qualification.

## Clock and supported decisions

- The program and video offsets use exact half-open integer intervals
  `[start_frame, end_frame)` at 30 fps. Each source reports its exact native FPS,
  frame count and rational decoded duration. A 24-fps clip is never rounded up
  to claim more source time. The supported cut renderer normalizes the source
  to 30 fps before applying integer trims.
- Narration uses the full verified PCM from source sample zero to the measured
  exclusive sample count. The placement has no rate change; its measured
  duration may end at most one 30-fps frame before the declared boundary
  (reported as a rational rounding remainder). A longer or materially shorter
  take holds with an editor-facing action. The compiler creates no substitute
  WAV for silence. Video source audio is explicitly discarded, never promoted
  to narration. Ambience and other tracks wait for the #83 contract.
- Color or transition rendering is not part of this compiler. A declared visual
  crossfade has a 1–30 frame overlap with its immediate predecessor. If a cut
  has zero overlap, its start is the predecessor's exclusive end. No gaps,
  nested clips, undeclared overlaps or overlapping transitions are allowed.
  A repeated original revision, including audio, names the first matching
  placement explicitly. The editor supplies purposes and exact trims; the
  compiler neither invents pacing nor fills a gap.
- Minimum, target and maximum are independent optional policy fields. The
  actual visual endpoint must meet any minimum/maximum; the target is reported
  as a delta, not enforced as a cap or exact length. Audio covers precisely the
  same endpoint and cannot extend it. Compiler limits are 24 visual and 32 audio
  placements, 120 seconds of edit arithmetic, and the existing per-file decoder,
  wall-clock, byte and frame limits. Each temporary decoder copy is private and
  authenticated before use. These are not product promises or changes
  to a provider's supported generation durations.
- A compatible saved #82 run can supply caption cues. Its verified report is
  tied to the exact same narration IDs, checksums, source revisions, sample
  rates/counts and output windows; the cuts need not be the same. Changed
  speech timing or sources require matching proof, or deliberate omission of
  captions with status `not_assessed`. Existing #82 evidence distinguishes
  complete and partial cues; it does not certify audible lexical accuracy or
  word timing. Do not treat absence of captions as successful measurement.

### Arithmetic example

Two unequal cuts `[0,128), [128,450)` and five unequal cuts
`[0,111), [111,131), [131,156), [156,299), [299,450)` both match a
450-frame target. The independent narration `[100,175)`
contains all 39,600 samples at 16 kHz (2.475 s); its 75-frame window is 2.5 s,
so the exact 25 ms excess is rounding. It crosses one boundary in the first
edit and three in the second. Explicit quiet placements cover both sides.
For a separate transition example `[0,230), [220,450)` has 460 source
frames and ten overlapped frames, so its measured edit is 450 frames.

## Immutable persistence and renderer contract

Internal sequence:

1. Call `persist_measured_edit(request, asset_store=store)` for an authorized
   existing workspace. It first verifies revision IDs and bytes, then stores
   a canonical bounded JSON asset containing the complete request, bound
   measurements, safe diagnostics, independent tracks and proof identifiers.
   The SHA-256 of those exact UTF-8 bytes is the edit digest. No execution or
   ledger row is written.
2. For reopen/restart, pass both the saved opaque asset revision and its exact
   digest to `reopen_measured_edit`. It reads only that immutable object,
   rechecks the bound inputs and source evidence, then requires an identical
   deterministic compile. Reopen hashes and parses the same bytes read from one
   bounded no-follow descriptor. Media readers only receive a bounded, private
   scratch copy verified against its retained asset hash through one descriptor.
   Existing workspace parent directories and scratch storage must be trusted;
   this is not a native or hostile privileged-writer qualification. Changed or missing source bytes hold, even when the
   original JSON object remains intact.
3. An asset replacement is a separately persisted edit. Compare the two
   exact verified edits with `affected_placements` to identify differing IDs
   and the opposite side of a changed crossfade for review/invalidation.
   The old edit, source, proof and any existing output remain unchanged. Caption
   rows that change are separately identified. The whole caption proof is
   invalidated distinctly when binding or coverage changes, even when cue
   wording and timestamps are identical. This is not a queue retry.
4. The existing renderer may consume `legacy_cut_projection` only for
   **cut-only edits of 450–1,800 frames**. It verifies source measurements
   again and mutes source audio. The integration regression requests a
   1,350-frame minimum and 1,650-frame maximum, retains 1,597 frames of actual
   moving coverage and original-rate speech, and verifies the source WAV
   hash did not change. It checks decoded AAC against complete active windows
   of the retained synthetic signal at its requested offset and samples image
   variation in each placement. These are technical samples, not human speech
   quality or a proof that every output frame changes. The distinct
   450-frame #82 handoff regression moves a visual cut through retained Flite
   speech, then reopens the exact measured edit and renders through the
   supported cut adapter. Its assertions compare the resulting timeline digest,
   identical VTT bytes, the original retained caption proof identifiers,
   decoded AAC activity and a one-frame speech shift that must hold. The source
   proof is not rebound to the changed visual timeline. This is a hosted test
   definition, not a result or a claim that the 53-second sample was captioned.
   An independent minimum-only 1,801-frame fixture reopens the same exact
   edit (60 seconds plus 1/30 second); the legacy renderer must still hold.
   Edits with overlap or beyond 1,800 frames never project to the legacy
   renderer. The new format is a handoff toward #86, not an implementation
   of crossfade or long-output rendering.

No server/worker admission, authority changes, pricing, background audio,
native retirement/rollback qualification, staging, or deploy are included.
Hosted results for this exact revision, independent review, the remaining
#82 acceptance and the #86 compatibility checks are separate; do not close the
parent rollout or claim supported long-duration output from compiler evidence.
