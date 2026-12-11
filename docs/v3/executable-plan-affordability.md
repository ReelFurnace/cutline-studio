# Executable-plan affordability (#77)

## Boundary

This is an **offline-only** spending gate on the existing V3 SQLite graph and
worker. It does not activate Gemini, change the legacy generator or replace a
production budget. Do not attach a network callback to the fixture worker.
No database migration, credential lookup, automatic replacement or API for
spend approval is installed. The normal offline worker still runs unreserved
local plans without purchasing anything.

A quote covers **concrete requests**, not a target duration. The imported
manifest already exists, so there is no invented planning charge in its
executable graph. The only supported purchases in the simulation are synthetic
narration (input bytes and a fixed output charge) and synthetic motion (prompt
bytes and whole seconds of generated vertical 720p video). Local silence,
timeline, rendering, captions and verification create no provider requests.
Unsupported bindings, conditioning, unpriced modes, inconsistent graphs, missing
input prices and motion that can be bought before mandatory speech all hold.
This does not infer that a real TTS utterance has a known maximum duration.

## Source and units

[The pinned evidence](provider-capabilities-2026-12-09.json) records Google
[Standard prices](https://aistudio.google.com/docs/pricing) checked on 9 Dec
2026. The code tests those exact rates for the dated comparison, not the
current account's invoice. All calculations use integer micro-USD. Apply each
tariff's minimum, round up to its increment, apply the denominator and round up
to the next micro-USD. Sum the components of a purchase and round up to cents
**per purchase** before aggregating reservations. For a priced estimate,
input/output quantities have separate minimum, expected and maximum values.
An unknown required rate or upper bound is not zero. Text including thinking,
speech, video including separate text output, reference generation,
conditioning inputs and optional quality review have distinct request lanes.
An absent lane is not a declaration that a planned but unsupported call is free.

Documented 720p output is 5,792 tokens/second × $12/million = 69,504
micro-USD per requested second. A 7.5-second edit with an 8-second generation
therefore projects 556,032 micro-USD **for output alone**. The price helper
constructs and checks the adapter request locally, without an HTTP client.
Input bounds, ancillary output, invoice minimum/rounding, polling and
failed/cancelled operation terms remain unverified. Speech uses no estimated
tokens/second as a safety maximum. The December/January price transition is
not silently applied. Unknown terms prevent paid authorization.

## Read contract and service flow

* `GET /api/v3/runs/{id}/cost-projection` uses the existing authenticated,
  scoped, offline-only route. `cutline.cost-projection.v1` reports a dated
  video-output lower bound (null if unsupported); all-in estimate and maximum
  stay null. It shows missing terms, historical authorizations, settled amounts,
  outstanding reservations, timing hold and optional minimum separately.
  Historical authorizations are not current headroom. No prompts, credentials,
  opaque receipt references or approval buttons are returned. Existing
  `/api/v3/spending` and saved run schemas are unchanged.
* Internal `PlanAdmission.preview` recompiles the immutable revision using
  service-owned profiles and matches the queue. Its ten-minute fingerprint
  binds account/workspace, run, execution, node requests, synthetic model,
  provider account, credential version, scope of tariffs, expiry and run cap.
  Each node's stable attempt identity survives a changed request, which must be
  rejected instead of minting a new attempt. A run cap is an explicit,
  independently approved envelope; neither an editable workspace default nor
  the preview authorizes a purchase. `run_shortfall_cents` reports only the
  run cap; a UTC account-limit refusal includes the transaction-time shortfall
  and safe choices without disclosing sibling workspace data.
* `reserve` requires the exact plan digest and sum of rounded request ceilings.
  It checks a pristine queue, cancellation history, run/account limits,
  sibling workspaces, suggestion exposure and holds under the existing account
  lock and one SQLite transaction. All per-request holds and the immutable
  plan marker commit together or none do. Exact replay may inspect existing
  reservations after expiry but cannot refresh them. No committed intent is
  automatically retried. A normal worker skips reserved runs.
* `fixture_worker` matches the saved plan, scopes claims to that plan,
  revalidates the request, inputs, costs, original pin and cancellation,
  and commits the financial intent and synthetic transport marker **before**
  invoking local fake I/O. Asynchronous receipt polling uses the existing
  polling path. Missing acknowledgements retain full exposure. Settlement
  is a separate audited ledger action. An invoice above the authorization
  remains visible and holds the account, even in another workspace.
* Measured narration differing from its planned frame count saves the asset
  and freezes further purchases. `requote` is an internal offline contract
  for an unbound proposed edit, not a connection to the existing
  `TimingService` (which edits completed, asset-bound runs) or a priced UI.
  The freeze commits even when the replacement is rejected. The proposal
  must compile and preserve the optional minimum. Reuse requires the verified
  transitive producer chain, receipt, artifact and placements that fit the
  actual samples or motion duration. A placement-only edit does not buy the
  same speech again. The old hold is sticky across restart, ordinary resume
  and polling. In-flight evidence leaves the replacement total unknown:
  invoice settlement, no-charge and billing correction are never proof of
  delivery. A free but delivered, verified recording remains reusable.
  Cancelled or expired unsent purchases cannot be resumed; when no purchase
  remains, ordinary local completion is still available. The result reports conditional
  and unreleased shortfalls separately; it does not modify the original
  ledger, change the budget or grant a replacement. An authorized future
  replacement needs verified non-dispatch/reconciliation, a new approval and
  a supported revised execution. Ordinary resume is not that approval.
* With no minimum, quote the selected plan as-is. Do not extend it to fill
  the envelope. With a minimum, explicitly report the shortfall and permit
  revised authorization, an explicit edit, or cancellation. Never shorten or
  change quality behind the user's back. This service prices a selected
  concrete plan; it is not a creative duration optimizer.

## Reproduction

```sh
PYTHONPATH=tests python -B -m unittest -v test_v3_plan_admission
python -B -m unittest discover -s tests -v
```

The deliberately rounded **synthetic** equivalent of the retained #31 case
bills 10¢ for a block of narration input + 60¢ for one speech output + six
requests at 8 s × 8¢ = **454¢** for a 45-second edit. Motion input is explicitly
included in this example tariff. 430¢ and 453¢ buy no prerequisites. A changed
six-shot 9-second plan fits 48.6 s of measured narration and 5 s of silence:
1,608 frames = six 268-frame edits, each requiring 9 s. Its remaining motion
costs 432¢. The earlier 45-second timeline is rejected for that WAV. The previous 70¢ speech
and 384¢ unsent holds remain visible: 886¢ without release, **502¢ only after
audited unsent review** (48¢ short). No new attempt is authorized in either case.

The exact pre-change API and costing bytes are kept in
`tests/fixtures/plan_predecessor_95c34ba3` for the historical native witness.
The original inventories and historical digests remain unchanged. The current
native witness separately pins the API with its added read-only route.
Synthetic financial acceptance cannot establish provider billing terms, live
delivery, rollback qualification or creative quality.
