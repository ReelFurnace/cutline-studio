# Manifest admission (#71): acceptance evidence and open gates

Scope: fresh generic V3 saved plans, Director creative decisions and measured child edits for the
**offline** worker. An offline run is not a live-capability or price claim.
The ledger and provider contracts have separate acceptance: [#77](https://github.com/ReelFurnace/cutline-studio/issues/77),
[#107](https://github.com/ReelFurnace/cutline-studio/issues/107) and
[#113](https://github.com/ReelFurnace/cutline-studio/issues/113).

| Validator stage | What is covered | Remaining gate |
| --- | --- | --- |
| 1. Strict parse, size, types, version | [Manifest parser](../../cutline/v3/manifest.py) and [bounded/error fixtures](../../tests/test_v3_manifest.py). | Covered for the named V1 offline envelope; never reinterpret unknown versions. |
| 2. Stable IDs, references, DAG | The same suite exercises graph membership, allowed dependency kinds, cycles and generated chains/rings. The [compiler](../../cutline/v3/execution.py) binds immutable node requests. | Covered for the offline node types; new execution profiles must explicitly register their dependency rules. |
| 3. Entity state, recurrence, references | Draft validation checks scene membership, declared transformations and motivated recurrence. The [reference contract](entity-reference-contract.md) and [continuity tests](../../tests/test_v3_continuity.py) distinguish considered sources from applicable, scoped revisions. Generic offline requests requiring unsupported conditioning are refused. | This is reference/plan validation, **not** proof of visual identity or account-enabled provider conditioning. |
| 4. Tracks, trims, measured media | [Placement/order and saved-plan route tests](../../tests/test_v3_routes.py) cover missing/overlapping intervals, trim/order holds and historical replay alongside the manifest suite. A known, bound video's source end or a whole narration's sample length can now rule out a cut before saving/queueing. [Timeline](../../cutline/v3/timeline.py) and [media tests](../../tests/test_v3_media.py) still probe actual bytes. | For uncreated media, final measured timing is explicitly deferred to the worker. No source stretching, padding or provider retry follows. |
| 5. Pinned capability parameters | [Registry](../../cutline/v3/registry.py), [saved-plan pin contract](saved-plan-admission-policy.md), and the WSGI route tests bind fresh offline admission to current trusted values while preserving admitted replay. | The documented provider envelope is **not** account entitlement. Live admission stays disabled. |
| 6. Conservative resources and complete cost decision | [Shared assessment](../../cutline/v3/plan_assessment.py) measures aggregate requested work; generic, Director and measured-edit routes apply it before new decisions and fresh queue admission. The public live route still refuses *all* requests. A dated, output-only component can rule out a stricter planning ceiling; unpriced inputs never become zero. | No quote, reservation, real-account affordability or dispatch permission follows. [#77](https://github.com/ReelFurnace/cutline-studio/issues/77) owns complete transaction-bound spending controls before any paid adapter is enabled. |
| 7. Actionable errors and no purchase on invalid plans | Draft findings carry rule, location, corrective action and item ID when appropriate; [route tests](../../tests/test_v3_routes.py) cover current and predecessor data, refusal before admission, and preserved rows/receipts. | [Authenticated case matrix](../../tests/test_v3_routes.py) and [Director test](../../tests/test_v3_director_execution.py) intercept queue, reservation, provider submit and transport while checking database identity. No claim about behavior of a future live route. |

## Bound source timing

Both initial preview and **fresh** admission resolve opaque source revisions
from the authenticated workspace; caller-supplied measurements are not used.
An already-bound source that cannot cover the requested source offset plus
duration yields `VIDEO_SHORT` at the placement. Narration that overflows its
window, or leaves more than one output frame of slack, yields
`SPEECH_TIMING_HOLD`. These are necessary checks on retained measurements,
not proof that a file is decodable or that the narration is good. Asset
integrity and independent byte probes remain mandatory downstream. A replay
of an already-admitted request returns its original run without revalidation.
No byte decoding, capacity claim, reservation or provider operation is added
to the check.

## Whole-plan decision and versioned ceilings

The `cutline.plan-assessment.v2` bounds are service-owned constants, not
client-supplied policy. Generic proposals pin the registry, contract version
and all aggregate limits in an immutable policy identifier. This includes the six measured-input sanity limits used to accept trusted video measurements (maximum width, height, pixel count, native frame count, cadence and per-input duration). A change in one value, even when the old and new bound both fit the current plan, invalidates its decision for fresh work; historical replay remains valid. Director decisions
bind the same identifier. New measured-edit proposals also pin that identifier, and fresh edit admission runs the same check before re-probing the original measurements. All paths recompute the assessment for fresh admission.
Historical registry-only proposals apply the current rules before a fresh
queue claim; already-admitted exact replay returns the original run first.
A changed policy requires a new preview for a previously pinned proposal.
Compatible historical records are not rewritten. This does not qualify a
downgraded worker or replace the native startup/rollback gate.

| Quantity | Current maximum / behavior |
| --- | --- |
| Requested full-source pixel-frames | 6,635,520,000. For each unbound source use width × height × requested frames. For each bound source use the greater of these declared units and measured source width × height × full native frame count. A source bound to multiple logical shots is counted for each. Missing, unsupported or inconsistent scoped measurements hold the request; there is no decode on this new check. This is not the cut duration. At 720×1280, 16 sources of 450 frames meet it; 17 exceed it even when both edits last 24 seconds. |
| Narration text per plan | 16,384 UTF-8 bytes, summed across narration segments. For an unbound offline voice, each text must also fit the actual synthesizer (4,096 bytes and 32 utterances per segment). |
| Existing V1 envelope | [Versioned draft limits](../../cutline/v3/manifest.py) also govern shots (24), scenes (16), audio (32), events and entities (64 each), assets (96), JSON bytes (262,144), depth (32), and existing clip/edit constraints. The aggregate limits add **no new finished-video duration cap** and do not remove the existing V1 cap. |
| Physical media | [Worker bounds](../../cutline/v3/media_probe.py) still enforce host, process, decoded file/format and temporary-storage limits; plan-side work units are not guaranteed host memory, execution time or disk availability. |
| Provider exposure | Exactly zero **only for the local synthetic execution adapter**. Local compute/storage is not metered and all-in cost is unknown. All documented provider requests remain held for incomplete price/account/adapter evidence and live review. |

The optional integer `planning_ceiling_cents` (0–1,000,000) is a comparison
on the existing categorically denied `mode: "live"` preview only. No accepted
live route or new mode exists. The dated service registry estimates requested
output with per-shot billing increments; successful comparisons do not verify
prices, balance, account access or affordability. For example, 24 seconds at
the documented test snapshot yields an output estimate of $1.668096: at
166 cents this component alone exceeds the ceiling; at 167 cents the live
request is **still rejected**. No plan ID, hold clearance, spending authority
or provider request is produced in either case.

## Acceptance and release boundaries

- [Strict parser, generated boundary and editorial fixtures](../../tests/test_v3_manifest.py)
  cover 2/4/7 shots, independent narration and silence, unequal scenes, motifs,
  declared transformations, long graph chains/rings and unsupported parameters.
  [Real-media fixtures](../../tests/test_v3_media.py) check deterministic bytes,
  not creative/visual quality.
- [Generic WSGI](../../tests/test_v3_routes.py) exercises invalid JSON, size,
  schema, duplicate/dangling IDs, cycles, recurrence, track overlaps/gaps,
  negative time, reference mode, known bad measurements, aggregate resource
  overrun and the non-purchasing cost gate. Valid 2/4/7 plans can start; the default inclusive source limit is exercised; a genuine predecessor's oversized plan
  cannot queue new work, but its original receipt still replays.
- [Director WSGI](../../tests/test_v3_director_execution.py) covers the same
  aggregate gate at prepare and fresh admission before a queue call, honest
  review eligibility and historical replay. The [measured-edit API](../../cutline/v3/timing_revisions.py) reuses a parent's exact bound sources. Both generic and Director edit admissions recheck the whole-plan envelope before any fresh queue claim; same-ID replay returns the existing child.
- [#71](https://github.com/ReelFurnace/cutline-studio/issues/71) is a validator
  gate. Independent review/CI and tracker evidence precede closure. This
  evidence neither activates [#77](https://github.com/ReelFurnace/cutline-studio/issues/77)
  nor clears the provider-account, native, staging or release gates.

## Raw transport evidence boundary

Malformed/duplicate/non-finite JSON reaches the V3 reader and receives
`INVALID_JSON` with a root location and safe corrective action. The unmodified
pinned WSGI server rejects too-large HTTP bodies **before** the reader. It
returns a safe generic 400 and does not consume the body or queue work, but
does **not** yet carry the V3 rule/location/action. Keep that stage-7 edge
open until the separate server change is reviewed and its relative native
qualification is proven; do not reinterpret old native evidence.
