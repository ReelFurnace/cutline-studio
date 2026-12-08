# V3 offline directing corpus

This versioned corpus contains **12 hand-authored candidate plans**, two in each
of six groups. It exercises the real director response parser, manifest semantic
validator and correction contract. It contains no newly generated model output,
paid request, media render, measured speech or verified account entitlement.

`corpus.json` records each complete brief and response envelope, provenance,
capability profile, prompt digest, invariants, acceptable variation and rationale.
The supplied 2/4/5/7-shot shapes are example fixtures, not required shot counts for
future model responses. Science, suspense and product examples share a 30-second
duration while using different motivated coverage. Two quiet window narratives
use the same scene and shot count at 15 and 30 seconds. The science/prism narration
crosses three cuts and finishes before an explicit silent ending. Other cases
include deliberate recurrence, an intentional material transformation and a
recurring subject across locations.

Scenes identify a world context and continuous story time. The prism, tabletop
product demonstrations and bird transformation each retain one scene across
multiple camera views. The courier has three scenes because the workshop, street
and destination are separate locations. Each case records the scene rationale.
Entity states track meaningful changes such as a door opening, a parcel handoff
and a cap being removed; entities absent from a shot are not declared visible.

## Reproduction

Run `python -m unittest discover -s tests -p test_v3_director.py -v` from the
repository root. The corpus test blocks sockets. Additional cases check malformed
JSON, Unicode, duplicate keys, unsupported modes, invalid references/cycles,
source maps, quote ceilings, brief constraints, bounded corrections, uncertain
callback failures and content-free public summaries.

For a local preview, put one case's `brief` and `candidate` objects in separate
JSON files, then run:

```sh
python tools/v3_plan_preview.py brief.json candidate.json
```

The tool reads bounded local files, uses only `fixture-video` with synthetic
pricing, performs one local callback, and prints structural results and held
requirements. Arbitrary local candidates are labeled `caller_supplied`; their
origin is not assumed. It supplies no network adapter and cannot authorize
generation.

## Review rubric and evidence limits

Review every case separately for brief adherence, purposeful events and coverage,
continuity, pacing, independent audio, factual provenance and feasibility. Do not
average away a critical failure. Deliberate repeated motifs and justified long
takes may pass; unexplained copied prompts and generic padding may not. Developer
rationales are recorded; independent creative calibration remains pending.

Nonfiction sources here are supplied fixture notes. Their existence and IDs are
checked; factual support is not established by a matching reference. Every
nonfiction result remains subject to `SOURCE_REVIEW_REQUIRED`, including claims
labeled inference. Generated imagery must remain identifiable as illustration or
reconstruction rather than historical evidence.

The current legacy main revision forces four beats, but this corpus does not
claim a controlled live-model baseline comparison. Such a comparison, real
worker-facing execution and rendering, complete pricing, actual motion/identity,
voice quality, caption sync and final-edit review remain downstream work for
#73/#74 and their dependent release gates. `valid_draft` certifies only the
implemented structural boundary; `dispatch_authorized` is always false.

Raw rejected responses are retained in memory only up to the response byte limit;
oversized output is explicitly not retained. Callers must persist bounded attempt
records and upstream receipts when durable history is required. Public summaries
omit brief text, source excerpts, raw responses and claim statements by default.
