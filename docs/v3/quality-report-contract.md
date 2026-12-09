# V3 quality report boundary (first increment of #92)

The report contract is an isolated, offline-only foundation. It does not inspect
media, perform source research, call a model, persist reviews or authorize a
release. Tests supply simulated evidence records. Do not interpret their results
as human viewing or model quality evidence.

## Rubric v1

Each applicable dimension is scored 1–5 by a reviewer: 1 unusable, 2 major
defect, 3 needs correction, 4 meets the brief, 5 strong. Use inconclusive (no
score) when evidence is missing. A critical defect fails regardless of score.
Every applicable dimension must pass at 4 or above; no averaging.

| Dimension | Examine |
| --- | --- |
| story_relevance | Brief alignment, causal coherence, meaningful payoff |
| motion_intent | Actual requested movement or intentionally quiet/held action |
| temporal_stability | Flicker, transient warping, cuts and motion artifacts |
| object_quality | Anatomy, objects, surfaces or other relevant visual defects |
| continuity | Identity, state, location and action across relevant shots |
| pacing | Narrative timing, deliberate pauses, edit rhythm |
| speech_intelligibility | Words, pronunciation, clipped or missing speech |
| audio_visual_fit | Speech meaning and timing against the pictures |
| sound_intent | Audible mix or intended silence, no unintended noise |
| caption_accuracy | Transcript, timings, readability and layout |
| factual_support | Every material nonfiction claim against trusted source evidence; illustrations are not proof |

Applicability is resolved by the trusted service, not the assessor. The
silent-scene path still requires review of the intended sound/silence.
The service must bind evidence to the authenticated tenant, exact artifact and
manifest digests, measured frames, and reviewer/session identity before constructing
ReviewContext. This module is not an authentication or storage layer. A model
cannot declare full playback or manufacture source evidence. Evidence IDs must
resolve to authorized private evidence records; raw report reasons are private,
not suitable for logs or direct public display.

## Acceptance boundary

- Technical validity and creative acceptance are separate.
- Automated reports can identify failures or uncertainty; they cannot certify
  human acceptance. A human must review full playback of the exact edit.
- Full-length audio and caption comparison records are required where applicable.
- Nonfiction requires an explicitly complete claim map and positive source review
  for each material claim; known source contradictions override positive ratings.
- Missing, invalid, unsupported, stale or unavailable reports remain inconclusive.
- No score, including a pass, authorizes spending, repair, or production promotion.

Google's [video understanding documentation](https://ai.google.dev/gemini-api/docs/video-understanding)
describes sampled visual processing and adjustable temporal coverage. Sparse
samples can miss defects. This contract therefore does not equate a sampled
segment or a model confidence score with full human playback.

## Pending integration

Actual media decoding and coverage measurement (#87), continuity evidence (#91),
speech and alignment (#48), secure persistence and evidence navigation, reviewer
authorization and independent calibration (#94) remain open. The next integration
must bind trusted evidence to actual review sessions and prevent untrusted callers
from creating ReviewContext. Time-distributed real fixture defects, including
transient motion defects, and full human viewing remain required by #92. A later
review adapter must record its actual sampling configuration and validate
assessor output before persisting or displaying results.

No paid requests, provider calls, production change or release approval is
introduced by this isolated increment.
