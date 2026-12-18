# #91 offline synthetic geography calibration

This isolated calibration exercises one dimension of cross-shot continuity:
declared location, including a return after another location. It reads only
explicitly pinned, retained synthetic footage in the dedicated offline fixture
scope. It does not assess a live clip, call a critic/provider, select a repair,
change Review, or grant creative approval. #91 remains open.

## Evidence boundary

An independently authored binding names each shot and requirement, its
half-open program frame interval, declared location and transition, exact
footage asset revision and SHA-256, and any earlier return anchor. The
binding digest identifies these frozen facts, not an authorization token.
Where footage exists, a bounded no-follow copy must match the retained asset
before decoding. FFprobe must measure one supported H.264 stream on the
fixed zero-origin 15,360-tick clock and every 30 fps presentation timestamp.
FFmpeg then decodes every frame to 32 × 32 RGB with no resize or timestamp
synthesis, exact byte count, an explicit duration/resource envelope, and
retained bytes rechecked before observations are returned.

The color/complement pair in two defined regions is a fixture-only location
code. Neither it nor a matched prompt/reference ID identifies a real person,
prop or place. Consecutive frames with the same observation are summarized
as half-open intervals; all 24 decoded frames per shot still participate.
A middle occlusion between good frames must not pass. Missing, stale,
corrupt, extra-frame, unknown or mixed-location evidence remains
inconclusive. A verified location contradiction fails the named requirement;
declared moves are not contradictions merely because pixels differ.
A return also requires that its earlier nonadjacent anchor passed.

## Hosted cases and later independent review

| Case | Expected automated geography result |
| --- | --- |
| Changed shot pixels, same visual location code | Pass scoped requirement |
| Declared move and nonadjacent return, with stable code | Pass scoped requirements |
| Identical observed move without an authored move | Fail exact location requirement |
| Complete unmarked shot or occluded middle interval | Inconclusive, with exact unknown interval |
| Missing originating shot, visible return | Inconclusive return anchor |
| Stale pin or retained bytes, wrong scope, invalid clock or media | Inconclusive |

All clips are locally authored synthetic patterns, not recordings or stock
media. Hosted tests generate their own fixtures; no independent human scores
or preview packet have been collected by this change. For a later blind
review, assign neutral case IDs and give the reviewer the frozen shot
requirements plus complete aligned clips and the 30 fps clock. Withhold the
automated labels and case answers until scoring is complete. Record case,
shot, requirement, interval or exact frame, pass/fail/inconclusive, reason
and ambiguity. Then compare scores to the automated outcomes, retain
disagreement and unassessed cases, and bind the review to the exact clips
and requirement digest. Do not convert unavailable cases into a pass.

This calibration does not cover face/salient identity, wardrobe,
important-prop loss, action progression or impossible handoff. It does not
assert location meaning in arbitrary footage, creative quality, or
provider readiness. These tests add neither a repair workflow nor a new
runtime or release gate.
