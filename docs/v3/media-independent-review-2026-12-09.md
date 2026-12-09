# Independent review: measured media, HTTP integration and saved-run recovery

Date: 9 December 2026 (Asia/Calcutta)

## Exact scope and current verdict

This report extends `v3_execution_review.md`. Media was first reviewed at **`d192ee47ccb7ff2da12a4c656149d35ee8c3082d`**, the integration cherry-pick of `69faadbc8d75045914cd4b1a72f98e763d383614`. Corrective changes and HTTP/recovery integration were examined at **`f897502df031823a33d0c1e7fd188bf44a715398`**. The final media fix and route regressions were reviewed at **`b50b367c062a6d7e780ee7338ea8b7cec28f01cf`**.

**There is no unresolved blocking finding in the media, HTTP integration and saved-run action scope reviewed at `b50b367`.** This is a development-integration verdict for those components. The server supervisor is still a separate pending review at the time of this report; the old main loop in this candidate has not yet been replaced with the V3-aware shared supervisor. Consequently this is not approval of the complete service entry point or production release.

All inspection used detached worktrees for those exact commits. No product code was changed. Probes used temporary files, local FFmpeg and mocked provider adapters where a receipt path was exercised. No external request or paid operation was made. The real-media suite was not repeatedly rerun; the integrator owns combined-tree and full-suite evidence.

## Findings, reproducers and resolution

### M1 — Generated source dimensions did not honor the admitted request

**Priority:** P1 for the pinned execution contract. **Location:** `cutline/v3/render.py`, `generate_motion_fixture`.

The registry and admitted shot requested 720×1280, but the original generator used `testsrc2=size=360x640`. Its actual measurements correctly recorded the smaller source, and the renderer subsequently enlarged it. Thus the final export's 720×1280 profile hid a source-level mismatch; it did not satisfy the admitted generation request.

**Independent real-media reproduction at `d192ee4`:** a 90-output-frame request for 720×1280 produced a source measured as **360×640, 24 fps, 72 frames**. The three-second duration was correct; dimensions were not.

**Fixed in `c13eccad99d5f836c34208348fbc4c9c3b706c0a`:** the generator accepts the supported pinned dimensions, uses them in the source filter, enforces the 3–15-second registry duration grid, and compares measured dimensions, rate and frame count with the generation request before publication. The source regression now checks dimensions instead of only the export dimensions.

**Independent verification at `f897502`:** the same three-second request measured **720×1280, 24 fps, 72 frames**. This fixes the request/asset discrepancy without treating upscaling as source evidence.

### M2 — Python-written PCM bypassed configured file and temporary-storage limits

**Priority:** P2 resource-contract defect. **Location:** `cutline/v3/audio.py`, `mix_audio`; associated accounting in `render_timeline` and `validate_export`.

The original WAV writer allocated and published PCM in Python, outside the child process's `prlimit`. The configured file and temporary-storage ceilings were not checked before that write. Audio normalization files were also retained until the mix directory closed, while the outer renderer accounted for only the final mixed file afterward.

**Independent reproduction at `d192ee4`:** set `max_output_bytes=1024` and `max_temporary_bytes=1024`, then mix a 450-frame all-silent timeline. The operation succeeded and published **2,880,044 bytes**, despite both limits being 1 KiB. The duration cap still bounded the allocation; this was not an arbitrary unbounded-allocation finding.

**Fixed in `c13ecca`:** PCM sizes are checked before allocation/write; the mix checks its memory allowance and disk headroom; normalized PCM files are removed before the final WAV is written; the renderer passes the remaining temporary allowance into mixing; speech synthesis counts its retained take and text; export verification reserves and enforces a bounded decoded-PCM file allowance, including AAC tail tolerance.

**Independent verification at `f897502`:** the original 1 KiB probe returns `OUTPUT_LIMIT` and publishes no WAV. Source inspection confirmed that normalized pieces no longer accumulate alongside the final mix, and the outer render accounts for segments, playlist, mixed PCM, candidate MP4 and verification scratch.

### M3 — Motion generation still ignored its temporary-file ceiling

**Priority:** P2 resource-contract defect. **Location:** `cutline/v3/render.py`, `generate_motion_fixture`.

After M2 was fixed, the motion generator still supplied only the default per-child file bound to FFmpeg. Its sole motion intermediate was not constrained by `max_temporary_bytes`.

**Independent reproduction at `f897502`:** a three-second 720×1280 fixture with `max_temporary_bytes=1024` succeeded and published **1,567,267 bytes**.

**Fixed in `b50b367`:** the motion FFmpeg call supplies the temporary allowance as its file limit, which `ToolRunner` also caps by the ordinary output ceiling.

**Independent verification at `b50b367`:** the same 1 KiB request returns the safe `MEDIA_TOOL_FAILED` error, publishes no artifact, and leaves no temporary files in the operation directory. This resolves the remaining observed media resource gap.

## Media boundary assessment

The media implementation uses server-generated filenames, argument arrays rather than a shell, a restricted child environment, process groups, bounded pipe capture and `prlimit` for child address space, CPU, descriptors and output-file size. Timeouts and cancellation terminate the process group. Tool diagnostics are converted to safe constant errors instead of exposing stderr, secrets or private paths.

MP4 and WAV are handled through fixed supported formats. Local inputs must be canonical regular files with bounded sizes; the asset store additionally verifies immutable revision records and checksums. MP4 probing and decoding restrict protocols and disable external MOV references. The concat file contains only server-generated segment basenames. Narration goes through generated text files rather than interpolation into filter syntax. Caption markup is escaped. Publication uses a new hard link and fsync instead of overwriting an existing artifact.

Video source timing is measured as rational frame coverage, normalized to the 30 fps edit clock, and explicitly trimmed. The code rejects measured short sources, discontinuous/variable timing and unsupported source dimensions. It does not extend a short source with a frozen ending. Output verification checks exact frame count, 720×1280 at constant 30 fps, a single 48 kHz stereo AAC soundtrack, full decode and bounded audio coverage.

Narration timing is independent of visual cuts. The primary local Flite output is retained as 16 kHz PCM, and the mix derivative performs explicit rate/channel conversion and peak attenuation. Silence is a declared track intent; native clip audio is muted even when no narration exists. A speech placement mismatch exceeding one output frame is held instead of stretched or silently padded. Caption evidence is explicitly limited to measured utterance windows; unsupported or too-long cues can be inconclusive rather than receiving invented word timings.

The asset/timeline/evidence path binds source revision IDs, hashes, measured core fields, timeline digest and final artifact hash. The final verify node checks the saved caption bytes against the pinned timeline and revalidates the export. Earlier output-binding fixes ensure that completion cannot substitute an unrelated same-kind asset for a node.

### Qualifications that remain explicit

The output is synthetic software evidence, not AI-generation quality evidence. Sampling reduced frames at 5 fps and requiring variation does not establish motion in every clip, identity consistency, absence of partial freezes, factual correctness or creative quality. The code and documentation retain `creative_status=not_reviewed` and `production_qualified=false`.

The local speech voice is not a provider TTS qualification, measured utterance windows are not word alignment, and peak attenuation is not a LUFS or intelligibility certification. Source conditioning, native dialogue, licensed optional audio and live provider behavior remain outside this implemented media profile.

## HTTP integration assessment

Reviewed `cutline/v3/integration.py` and the V3 routing changes in `cutline/server.py` at `c13ecca`/`f897502`; neither changed between `f897502` and `b50b367`.

- V3 requests require authenticated owner/member identity and an explicit feature flag. Scope comes from the authenticated account and active workspace catalog, not a request field.
- Mutations require the studio intent header, matching workspace scope and the existing origin controls. V3 additionally compares a supplied origin with the configured or current origin. Body length is bounded and checked against the actual read; strict V3 parsing handles duplicate keys, nonfinite values, invalid Unicode and excessive nesting.
- A V3 capacity snapshot is registered unconditionally, including when new V3 operations are disabled. Queued/running work and unresolved accepted/dispatching/uncertain nodes remain counted. Non-UUID client request IDs are deterministically mapped into the separate V3 admission namespace.
- Shared admission governs both new runs and resume. Replay retains the original run after an acknowledgement failure; a workspace-owned immutable plan remains necessary for admission.
- Artifact access checks the requesting workspace, reviewed run state, allowed export association and saved checksum. Byte-range parsing is bounded; invalid ranges return 416; `If-Range` mismatch falls back to the whole file. Filenames and ETags derive from server-owned artifact values. HEAD returns headers without the body.

I read the seven integration tests, including the real authenticated seven-shot narrated MP4 and export download case. The root reported all seven passing in 20.288 seconds. That full execution is integrator evidence, not an independently repeated heavy suite.

**Independent focused tests at `b50b367`:** authentication/feature/scope/origin guards, lost-acknowledgement concurrent replay, and shared legacy/V3 hosted capacity with cross-account isolation all passed.

## Saved-run recovery and prompt consolidation

Source review of `f897502` covered `actions.py`, the transactional rechecks in `db.py`, recovery handling in `engine.py`, the server routes and browser action payloads.

Recovery distinguishes polling an existing receipt, rebuilding entirely from purchased local outputs, and continuing new provider purchases. Original credential/model pins are loaded instead of borrowing the currently selected workspace key. The server's action revision binds saved run/step/exposure state, and the write transaction rechecks it. A stale polling control cannot become a paid Continue operation without a fresh matching intent.

Polling and local recovery persist `recovery_only`. Current dispatch code and database triggers block new budget reservations and transitions into dispatching. The trigger boundary is inside the older Engine's per-run exception handling; it is not the earlier PR31 design that poisoned the pre-try run claim. This source-level rollback assessment is not a complete deployed rollback drill.

**Independent focused tests at `b50b367`:** removal of the current key while polling with the original pin and stopping before a purchase; stale poll-action revision rejection; and global live pause with direct database purchase guards all passed.

The legacy prompt consolidation at `d9dcd513520ad568539e92b186a09ccdcf5bb847` was also source-reviewed. Structured output excludes thought parts and rejects duplicate/nonfinite/deep JSON. Plain-text and shared length checks prevent malformed fresh output from entering the saved script, while legacy persisted pairs remain on the old reader. Exact historical retry reasons, including the PR29 four-beat failure, remain eligible only through the existing bounded replacement mechanism. No additional blocker was found. No live model-output quality claim or separate full prompt-suite rerun is made here.

## Verification record and remaining release gate

| Candidate | Independent check | Result |
| --- | --- | --- |
| `d192ee4` | Three-second generated source versus admitted dimensions | M1 reproduced |
| `d192ee4` | 1 KiB PCM output/temp ceilings | M2 reproduced |
| `f897502` | Corrected source dimensions and original PCM limit probe | Both fixed |
| `f897502` | 1 KiB motion temporary ceiling | M3 reproduced |
| `b50b367` | Motion temporary ceiling, no publication or leftover scratch | Fixed |
| `b50b367` | Three focused HTTP/capacity regressions | Passed |
| `b50b367` | Three original-pin/recovery-authority regressions | Passed |

The deployable image must still prove FFmpeg, FFprobe, `prlimit`, Flite and the required V3 filters/codecs on its actual architecture. The current media test class can skip when the tools are absent, and the existing Docker smoke covers H.264 encoding/decoding rather than the complete V3 dependency set. I have not established that a dependency is missing; the point is that image build success or an unreported skip is insufficient qualification. An image-level V3 preflight and short fixture belong in staging/release evidence.

Supervisor review and combined-tree validation remain pending. No merge, deployment, credential change or paid call was performed by this reviewer.

## Image qualification addendum: `0529098`

Source-reviewed **`05290981414985ed6ed73202c4972db6a020480c`** after the report above. It adds an explicit `util-linux` dependency and a non-skipping `python -m cutline.v3.preflight` command. That command checks the installed filter/encoder set, synthesizes and measures actual Flite speech, and generates/probes a three-second 720×1280 motion source through the bounded tool runner. Failure returns a nonzero exit code; success retains `production_qualified=false`.

CI now runs this prerequisite before the full suite and in the built image with network disabled, a read-only root, dropped capabilities, no new privileges and writable scratch owned by the application's UID. A staging-specific ARM64 job builds and runs the preflight on the target architecture. The existing future published-digest smoke also calls the preflight; the deployment trigger was not changed.

No new source blocker was found in that change. It addresses the earlier possibility that missing required media tools could produce a green suite through skips. Actual CI/container/ARM success is still needed; I did not run Docker or GitHub jobs. This source-and-speech capability check also does not replace complete image-level service startup, end-to-end export, recovery and production-quality qualification.
