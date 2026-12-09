# Short generation quality review

## Confirmed findings on PR #30

| Severity | Reproduction on the original draft | Fix / verification |
| --- | --- | --- |
| High | Supply every visual field at its advertised maximum. Beats 2–4 compile to 1,504 characters; the renderer rejects over 1,500. | Shorten the repeated shot instructions and regression-test the whole maximum-sized prompt, including both end states. |
| High | Return deeply nested JSON from a completed text response. A JSON recursion failure can escape the generation worker's expected errors. | Bound size and nesting, reject non-finite numbers (including overflow) and distinguish confirmed bad inner text from an unverified outer response. |
| Medium | Return four feasible beats with repeated visual action for comparison, a refrain, or fewer words due to a technical term. An exact-duplicate or word-count gate rejects useful work. | Make count a planning target, keep rendered character bounds and reject only total repetition. The audio, not word count, determines timing. |
| Medium | Use valid JSON with an out-of-range action or missing story state. The UI can't distinguish which type of field was rejected. | Fixed messages for structure, each visual field, narration and total repetition. Never display raw provider text. Preserve the existing one-attempt replacement rules and earlier exposure. |

New scripts remain four beats. The minimum-duration work is separate: make the user value a floor, not an editorial ceiling. Do not treat a provider clip limit, account budget, or upload limit as the product's target duration. The existing draft does not implement user-selected lengths.

## Offline benchmark

The ten hand-authored pairs in [the fixture](../tests/fixtures/short_quality.json) include science, what-if, history, fiction, technology, animation, conflicting facts and instruction injection. Offline tests supply saved fake replies to the real planner, assert one request, preserve the transcript and validate the positive and malformed cases. The editorial negatives are examples for human scoring; these are not measured Gemini outputs.

### Script critic (design; no paid call)

Review each dimension independently as **meets / concern / unknown**: hook/stakes, progression, audience fit, spoken naturalness, repetition/refrain, emotional turn, payoff, feasible visual action, and factual support. Record a finding with a stable code, severity, beat number, expected and observed evidence, and one actionable fix. Unknown fact support is not a pass; verify stable claims against primary references and mark invented or counterfactual premises. Keep the planner's single-call self-check advisory, not an independent score. Judge engagement with blinded human comparison before making claims about retention; real retention needs viewing data.

### Visual critic and character consistency (design)

Review the actual edited adjacent shot boundaries, plus representative intra-shot frames: narration alignment, identifying features/wardrobe, setting and style, movement and artifacts, text/logos, framing, first/last frames. Record findings with timecodes and references to the storyboard, not a pass from file shape alone. A fixed frame sample or contact sheet can miss motion errors; it cannot prove identity or semantic alignment.

Keep pinned recurring identifiers and wardrobe in the subject contract; document deliberate transformations and retain identifiers across them. Keep the existing opt-in single-run pilot using validated saved frames only. Don't commission stills or widen rollout. A later workspace-owned reference profile should version-pin safe assets and source hashes. Replacing a shot preserves unrelated outputs: flag dependent reference shots for comparison by hash rather than repurchasing them, and recheck both neighboring edit boundaries. Gemini Omni references don't guarantee continuity.

### Audio, caption, export and recovery follow-ups

- **High:** valid 24 kHz all-zero PCM can pass the current narration format and timing gates. Add a narrow local unusable-signal gate before video, with fixtures for silence, soft legitimate speech, sustained clipping and noisy audio. Warn on pauses/level variation first; normalize a versioned local derivative without repurchasing narration. Only transcript alignment and human listening can assess missing words, pronunciation and voice consistency reliably.
- **High:** a completed but out-of-window TTS file is a definitive billed result with no existing replacement quote; a definitive unusable Omni asset can remain accepted and Resume just redownloads it. Add separate known-delivered quality states and test that receipts and previous estimates survive a single explicit replacement. Ambiguous requests never get a new purchase. Local re-export and same-receipt download remain free recovery paths.
- Captions currently cover entire beats. Align phrases against the final paced, trimmed audio using local alignment with confidence and monotonic cue checks; keep beat-level cues as a labeled fallback. Don't spread word times uniformly or accelerate text to hide missing audio.
- Assembly should first check decoded streams, exact frame accounting, A/V alignment and local export recovery. FFmpeg silence, blackout and freeze runs are diagnostics: flag intentional dark/static shots for review, not automatic replacement. Inspect the first frame, both edit boundaries and final frame.
- Advanced music, effects, ducking, thumbnails, titles and channel-brand profiles are separate work. Start with optional locally mixed audio, script-aligned sound cue intentions and reviewable metadata; never gate core generation on an additional purchase.

Any future automated critic should be an opt-in shadow check with a separate bounded reservation on the pinned run/account, validated reproducible input, exact model/version fingerprint and no retry after an ambiguous outcome. Keep real-provider canary approval separate from merge/deploy. A future quality evaluation should blind old/new pairs, use two independent reviewers, adjudicate disagreements, and report misses by genre rather than claiming a universal quality score.

Primary technical references: [Gemini structured output](https://aistudio.google.com/docs/structured-output), [Gemini speech annotations](https://aistudio.google.com/docs/speech-generation), [Gemini Omni references](https://aistudio.google.com/docs/omni#subject-reference), [Gemini video understanding](https://aistudio.google.com/docs/video-understanding), [FFmpeg filters](https://ffmpeg.org/ffmpeg-filters.html).
