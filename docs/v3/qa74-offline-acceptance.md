# #74 offline benchmark and independent review

Scope: [#74](https://github.com/ReelFurnace/cutline-studio/issues/74), evaluated against
development [680272ce](https://github.com/ReelFurnace/cutline-studio/commit/680272cedd462f80147d1ac97d6d83bccb89be3b)
(tree 86e9903457ada30f01ca4cecba3988e72cac3229). The original corpus, expected
digests and editorial decisions remain unchanged. Nothing here authorizes
provider execution or certifies actual media, factual truth, or release.

## Structural baseline and attempt evidence

The [baseline packet](../../tests/fixtures/v3_director/qa74-offline-baseline-v1.json)
covers all 12 inputs, two per group. Seven authored legacy controls compile:
six are comparable on the core brief and one is partial. The travel-record
control cannot supply its required visible reconstruction label; a spoken
disclosure does not satisfy that requirement. Five other briefs are incompatible
and have explicit no-comparison rows. A legacy artifact lacks the adaptive
structured source map. The test binds the frozen brief, adaptive prompt and
response, semantic manifest, compiled worker graph,
and local callback/attempt evidence. The adaptive input fixtures are not
model-generated. The legacy compiler is real; its injected responses are newly
hand-authored controls, not saved results from the old model.

| Brief | Adaptive scenes / shots | Exact fixed-four legacy comparison |
|---|---:|---|
| science_prism_30 | 1 / 4 | N/A: continuous narration across cuts and a silent final observation are not represented by four positional voiced beats |
| science_water_cycle_30 | 4 / 7 | Four beats compile; no structured source map |
| suspense_door_30 | 1 / 2 | N/A: required silent ending |
| suspense_pendulum_30 | 1 / 4 | Four beats compile; the return to the original motif is intentional |
| recurring_courier_30 | 3 / 5 | Four beats compile; compare how cuts advance the delivery |
| recurring_glass_30 | 1 / 7 | Four beats compile; deliberate glass transformation must preserve character and props |
| documentary_route_30 | 3 / 4 | Partial: four beats compile with spoken provenance, but the required visible reconstruction label is unsupported |
| documentary_workshop_45 | 3 / 5 | N/A: 45 seconds is outside the pinned legacy 30-second planning contract and standard timing range |
| product_bottle_30 | 1 / 7 | Four beats compile; do not add performance, health, price or sustainability claims |
| product_notebook_30 | 1 / 4 | Four beats compile; final observation and truthful product claim still need editorial review |
| silent_window_15 | 1 / 2 | N/A: 15-second no-voice observation |
| silent_window_30 | 1 / 2 | N/A: no-voice observation |

Same-duration prism, doorway and bottle plans use four, two and seven
purposeful shots. The window pair preserves the useful one-scene/two-shot
structure across 15 and 30 seconds. Neither structure is a universal target.
The old compiler rejects two, three, five or seven beats and a silent fourth
beat; these refusals do not imply a model quality score.

Nine adversarial/attempt controls pin the actual disposition and callback count:
conflicting duration and unavailable references are refused before callback;
excessive entities, an invented source, and an unaffordable plan are rejected;
imported directions remain data; and a bounded correction retains the rejected
response digest and stops on exhaustion. A false spoken claim with a valid
citation is still structurally valid, but remains on SOURCE_REVIEW_REQUIRED.
The source reviewer must reject the contradiction; the parser is not a fact
checker.

Historical [worker evidence](../../tests/fixtures/v3_director/README.md#74-replay-the-saved-director-plan-through-export)
remains pinned to development 248aa05f: 12/12 local technical results, 202 local
worker attempts, ten narrated originals correctly held and ten explicitly edited
children passed. Two silent originals passed directly. All creative fields
remained unreviewed. The worker replay is historical evidence, not a fresh
render of 680272ce or this documentation patch.

## Owner-submitted storyboard reviews

The owner submitted two reviewer scorecards, reported to us as independently
scored. They cover all 12 original briefs across two rounds. Dimensions were
brief and events, shot purpose and pacing, continuity, planned speech and
silence, claim support, and feasibility. Agent-generated scores were excluded;
how the submitted scorecards were authored was not independently audited.
Reviewer identities, raw ratings, draft labels, answer keys, recordings, and
private provider artifacts are not included.

| Round | Coverage | Agreement between submitted scorecards | Pair decisions |
|---|---|---|---|
| Pilot | science_prism_30, product_bottle_30, silent_window_15, silent_window_30, recurring_glass_30 | 49/54 jointly rated dimensions; six jointly N/A cells excluded | 5/5 agree; both flagged the seeded continuity break at 16–20s as critical |
| Follow-up | science_water_cycle_30, suspense_door_30, suspense_pendulum_30, recurring_courier_30, documentary_route_30, documentary_workshop_45, product_notebook_30 | 59/62 jointly rated dimensions; ten cells excluded if either rating was N/A | 4/5 agree; notebook both need revision, no winner |

Follow-up covered 12 draft presentations across seven briefs. Each scorecard
recorded six passes, six revisions and no critical findings across those drafts.
Two incompatible comparison sides were not applicable. The notebook pair had
different preferences, and both scorecards rejected both versions as written.
It stays held for revision without a winning draft. N/A feasibility judgments
are unmeasured, not passes.

| Follow-up comparison or critical control | Adjudicated record | Proposed variant and objective check |
|---|---|---|
| Water-cycle planned speech | One reviewer requested revision; the other passed it. Keep the disagreement. | Align the spoken handoffs to observable cycle stages; preserve illustrative labeling and the supplied science bound. Speech timing remains unmeasured. |
| Pendulum planned speech | One reviewer passed it; the other requested revision. Keep the disagreement. | Specify the tick and a clear end cue so the repeated motif changes meaning. Do not claim actual audio or the final silence has been heard. |
| Travel-record planned speech | One reviewer requested revision; the other passed it. Keep the disagreement. | Tighten narration while the required reconstruction label remains visible; retain ordered places and add no historical date or identity. Actual rendering stays held. |
| Both notebook drafts | Revise both. No winning variant. | Show the pencil writing on the same page through the edit; end with an explicitly silent, readable view of that page. Keep the sole supplied product claim. Test the revised timing before acceptance. |
| Seeded bird negative, 16–20s | Both rated the unrelated subject/prop/place break critical. Refuse the seeded negative, not the motivated transformation. | Continue the same transformed bird, bead and table from the preceding shot. Still requires actual visual continuity review. |

These are proposed editorial variants with stated checks. No frozen brief or
result has been rewritten, passed by averaging, or claimed as an approved film.

## Scope and reproduction

The written offline criteria are covered: a versioned 12-brief set; an
executable, honest structural baseline; adversarial inputs and bounded
attempts; worker-facing graph and historical technical replay; and submitted
per-dimension review with disagreements and critical findings retained. This is
a recommendation for the **offline benchmark** evidence only. The older
recorded-comparison follow-up remains explicitly open: no paired legacy and
adaptive provider responses were located. A single recorded V3 Prism result is
not that comparison. Tracking or deferring that separate work needs an explicit
release decision; no real provider baseline or finished-media acceptance is
claimed here.

Run the current structural suite without a network or credential:

    PYTHONPATH=.:tests python3 -B -m unittest -v test_v3_qa74_offline_baseline test_v3_director test_v3_director_benchmark

For the archived replay, place the public tree at
[7d4911e](https://github.com/ReelFurnace/cutline-studio/tree/7d4911ee335c86933289ed2e15ee16c059f35253)
in a separate directory. Use the same Python dependencies as the project and a
network-isolated environment:

    python3 -I -B tools/v3_qa74_legacy_baseline.py --archive /path/to/7d4911e --output /tmp/qa74-legacy-outputs.json

The helper verifies exact archive byte hashes for six pinned files and blocks
socket access. It compares the requests against the 12 fixed hashes, checks
seven compiled authored output hashes (six core-comparable and one partial), retains five incompatible rows, and
refuses the five impossible legacy shapes. It does not fetch code or use a
provider credential.
