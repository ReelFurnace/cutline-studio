# Supplemental mid-story silence benchmark (#74)

Base: PR #154 at `9c557b941c45c9c8096bdd56c4bc6aa06be81109`.
This independent hand-authored supplement does not change the original twelve
briefs, their expected digests, or their measured editorial edits. It adds no
application or provider capability. The dedicated regression pins the original
corpus bytes and the supplement's prompt/manifest digests.

## Authored case and expected placements

`supplement_door_listening_gap_30` is a fictional, continuous hallway mystery.
Three ten-second shots establish a closed door, observe its handle turning,
and reveal a cat. The six-second middle silence directs attention to visible
movement; it does not promise a sound effect or insert arbitrary ending padding.

At the contract's 30 fps:

| Track | Half-open frame interval | Purpose |
| --- | --- | --- |
| Shot 1 | [0, 300) | Anticipation |
| Shot 2 | [300, 600) | Observe the handle |
| Shot 3 | [600, 900) | Reveal |
| Narration 1 | [0, 360) | Anticipation; bridges the cut at 300 |
| Silence | [360, 540) | Let the visible action carry suspense |
| Narration 2 | [540, 900) | Distinct reveal text; bridges the cut at 600 |

The explicit minimum is 900 frames, equal to this planned thirty-second edit.
The existing schema still requires `maximum_frames`; 1800 is retained as a
fixture/schema field, not a new user-facing duration decision or a claim that
production maximum-duration policy has been removed. Alternate authored cuts
can be valid; these exact placements are golden only for this regression.

## Actual boundary exercised

The test imports a caller-supplied offline response into the real director
journal, then uses authenticated application WSGI routes to save an execution
plan and admit that exact saved plan. It verifies manifest/claim/source lineage,
the complete six source-node plus four downstream-node graph, source-node
payloads, planned independent audio/video intervals, and six persisted root
attempt requests. It claims roots but does not dispatch media generation;
dependent compile/render/export nodes cannot run without input artifacts.
All cases are canceled and drained using the existing local recovery path.

The fixture setup denies socket creation and disables live execution. Admission
and persisted requests retain `provider_dispatch_authorized=false`, no receipt
is accepted, and no budget record is created. A separate negative case raises
the floor to 930 frames without lengthening the edit, verifies `DURATION_POLICY`,
and proves saved-plan preparation fails through WSGI before any run is admitted.

Run from the repository root:

```sh
python -m unittest discover -s tests -p test_v3_director_supplemental.py -v
python -m unittest discover -s tests -p 'test_v3_director*.py' -v
```

The dedicated three-test suite passed locally. Exact command output and broader
regression outcome accompany the review handoff; do not infer an unexecuted
full application suite, hosted CI or deployment from this document.

## Limits and follow-up

These are **planned acoustic placements**, not measured PCM timing. No TTS,
video generation, rendered export, source truth, identity continuity, retention,
pronunciation or human creative calibration is verified by this supplement.
A measured worker/render pass must separately prove the two real narration
assets fit, the middle interval is silent and captions follow actual speech.
Do not loosen existing speech-timing holds to fit these authored intervals.

No seed field exists in the inspected manifest generation schema. The execution
compiler explicitly refuses offline reference conditioning. Generic dependency
edges exist, but this root-only fixture does not establish conditioned-provider
capability or dependent request input-asset provenance. Seed/reference-dependent
request coverage needs a separately supported adapter and retained asset-bound
requests; this supplement neither invents support nor expands production scope.
Independent creative calibration, recorded-provider baseline comparisons and
all other #74 acceptance items remain open.
