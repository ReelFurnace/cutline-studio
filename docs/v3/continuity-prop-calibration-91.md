# #91: bounded synthetic prop-custody calibration

The calibrated question is **which of two authored hands holds one declared
prop**, not whether a general model can recognize a coming/going object. Use
this with #296's separate location evidence. Neither result is a creative
pass, approval, recommendation to replace a clip, or proof about a provider.

- Fixtures have two to four 32×32 H.264 clips with 24 actual frames per shot
  at 30 fps. Local fixture custody, exact clip/requirements digest, sealed
  byte copy and full-timeline RGB decode are mandatory. The media runner uses
  the same fixed profile and bounded no-reference decode as #296.
- Each independently authored shot declares entry state, bounded in-shot
  handoff if any, and final state. A normal cut must preserve custody; a
  declared off-screen change is allowed without asserting we witnessed it.
- A separate positive witness for each hand establishes which one holds the
  prop, or explicitly that neither hand does. Partial or contradictory
  visibility is unresolved; missing pixels are not evidence of loss.
- Findings specify exact shot, prop, requirement and footage revision,
  expected and observed half-open frame ranges, and where available the
  last/first observed frame across a cut. A known contradiction is a fail;
  unknown coverage alone stays inconclusive. A missing cut anchor cannot
  upgrade a claim that custody continued. The plan digest changes when the
  asset, prop, or relevant authored timing requirement changes.
- The fixture workspace is specific to this profile and is not a normal API
  route. It has no credentials, provider, ledger, repair or production
  hook. It never modifies retained artifacts or provides authorizations.

## Hosted regression cases

The hosted test creates moving, authored synthetic RGB fixtures and encodes
real MP4s with the pinned test toolchain, rather than passing labels into the
assessor. It checks continuity over a normal cut, observed in-shot transfer,
authorized off-screen change, a positive contradiction at a normal cut, a
positive interruption where neither hand holds the prop, obscured and
contradictory sightings, missing boundary anchor, unchanged markers after
a changed requirement, invalid native clock, foreign scope, and tampered
bytes. Actual media and machine truth are not published by these tests.

## Remaining #91 work

Identity and appearance, wardrobe, other action progression, general prop
recognition, persisted consumer integration, and human calibration remain
open. A useful next offline review packet should present complete adjacent
and recurring shots with randomized names and a separately held mapping.
The human reviewer should timestamp observations in the same shot/prop
units, mark unclear evidence inconclusive, and record disagreement with
the assessor. Generated-marker tests do not substitute for that review.
