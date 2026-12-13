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
  service-owned profiles and matches the queue. Its approval fingerprint
  binds account/workspace, run, execution, node requests, synthetic model,
  provider account, credential version, scope of tariffs, expiry and run cap.
  The trusted fixture schedule requires an explicit `[valid_from, valid_until)`
  window. All quotes expire at the earlier of ten minutes or that cutoff.
  A new quote requires new approval even at the same amount. A service-owned,
  local `read_schedule` must supply the current terms across workers (the
  default reads only the static comparison fixture). Keep this independent
  of the historical pin. Missing or changed terms block new purchases even
  within the original TTL. Recheck at reservation, financial intent and
  immediately before fake I/O. Worker-observed expiry or confirmed tariff
  replacement latches a re-quote hold across restarts and clock rollback.
  A temporary inability to check rates or budget before intent blocks the
  attempt without consuming the original, still-valid approval. If
  validity lapses after intent commits, skip the callback, keep the full
  hold as uncertain and reconcile; never buy again. Expiry does not erase
  accepted receipts: reopen with the original pinned fixture to poll them.
  These synthetic boundaries do not establish a Gemini account's billing date.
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

## Comparing automatic-duration previews

Use the existing offline plan preview first. The authenticated, read-only
`POST /api/v3/plans/compare` accepts one to four distinct active preview
IDs, **not** manifest replacements, prices, keys or consent:

```json
{
  "api_version": "cutline.api.v3",
  "mode": "offline",
  "ranked_plans": [{"plan_id": "plan_00000000000000000000000000000001", "rank": 1}],
  "comparison_cents": 480
}
```

This is an explicitly synthetic **comparison**, not a paid quote or an
automatic purchase. The planner or editor supplies the ranking (1–4, best
first); the server supplies the frozen rounded-v1 fixture tariff. It
recompiles each saved graph and checks current policy, account/workspace,
local resource limits, account exposure and expiry. No candidate can be
active or previously admitted under that revision. No new graph, draft,
ledger entry, request, or account limit is created by comparison.

For an optional minimum set to null, the candidates must be timing variants
of the same story. Shot prompts, sources, event order, narration text,
dependencies, placement identities, quality settings and duration policy
stay fixed. Only requested source durations, planned audio windows, ordered
placement timing, resulting total duration and draft revision label can differ.
The selector never writes those changes itself. It prefers the highest
editorial rank **among affordable variants**, then the lowest sum of
per-request rounded maximums, then input order. It never fills a ceiling or
adds silence. A fixed minimum permits a single exact preview only. No
affordable option yields no selection, explicit gaps and choices, not a
shorter edit. Missing, changed, stale, already admitted, bound or incompletely
priced input holds the entire comparison. Bound-source edits are separate.

The `cutline.offline-plan-comparison.v1` result labels all amounts as a
synthetic scenario, not an invoice. Each preview has a rank, frame count,
maximum in fixture cents, ceiling gap and applicable account-window gap.
An account check is only a snapshot. When rank 1 is a 1,608-frame edit
costing 502¢ and rank 2 is a 1,350-frame edit costing 454¢, 480¢ selects
rank 2 and 550¢ selects rank 1. A tie prefers 454¢ even with an 800¢ ceiling.
A selected ID is just the existing preview for explicit review. Ordinary
offline admission still requires independent confirmation and current
policy checks; any hypothetical paid purchase would need a new complete
quote, approval and atomic reservation. No live price is inferred, and this
does not generate creative alternatives, grade their quality, or remove
existing execution resource limits.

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

## Review and retained edits

On the authenticated offline **Review** page, open **Costs and reservations**
and choose **Check saved costs**. This makes one read for the selected run.
It does not call a provider, save a review, start a run or approve spending.
The panel separates prior approved amounts, outstanding reservations and
settled charges. The dated output-only figure is neither the cost of making a
local fixture nor an offer to buy it. Unsupported sources have no output
figure. Refreshing, changing scope or beginning a save clears earlier results;
an unavailable or mismatched result cannot stand in for a current quote.
The control is part of the existing gated Review UI, not the legacy Create
flow. There is no payment form or spend authorization endpoint.

`GET /api/v3/timing-plans/{id}/cost-projection` reads **existing, bound**
offline timing proposals. Unlike the internal unbound `requote`, this path
requires every source to be complete. It uses the original scoped
`TimingService` checks (including re-probing media, checking original
provenance and recompiling the decision), then verifies the graph, binding
and inventory in the same database snapshot as the immediate parent's
ledger. A stale source yields a hold, never a free replacement. The response
`cutline.bound-edit-cost.v1` carries:

* plan ID and proposal digest, parent run and revision IDs, reused-source count;
* `parent_exposure` (settled, unresolved and past approvals in cents) and
  `parent_requote_required` for **that parent only**, not the account balance,
  cost of all ancestors or remaining headroom;
* `new_provider_requests: 0` and `incremental_provider_cents: 0` for that exact
  local edit only; local resources are unmetered, `is_paid_quote` and
  `provider_dispatch_authorized` are false.

Rechecking a proposal does not admit it. Offline admission still needs its
own confirmation and rechecks the binding. Older clients can ignore both
read routes. No schema, codec or stored decision changes. Re-probing a saved
edit costs local CPU, so the Review page does not prefetch timing projections.

## Evidence map and outstanding gates

| #77 requirement | Offline check | Remaining boundary |
|---|---|---|
| Request units, minimums, rounding | `PriceTests` compares pinned rates, per-call rounding, conditioning, references and critic components; `test_v3_costing` checks final trim | #63: model selection, invoice minimums/rounding and exact account tariff for each enabled request type |
| Required inputs, bounded output | Missing rates/upper bounds refuse; dated adapter output remains separate from the synthetic rates | #63: enforceable input, ancillary text and speech bounds, polling, failure and cancellation terms |
| Lower bound, estimate, ceiling, actuals | Scoped run projection + Review allow unknown totals; internal offers include bounded request amounts | No qualified all-in paid preview or consumer approval |
| Scope, digest, expiry | `PlanTests` exact approval, changed pin/identity and expired replay; tenant and workspace WSGI checks | Trusted synthetic schedule only, not live credential or price attestation |
| Atomic caps, stable attempts | Sibling race, transaction rollback, competing dispatch, complete-prefix exposure property | Only the fixture transport can consume this cohort |
| Safe refusal | 430/453¢ run caps and 1¢ account gap; reserve exact plan or none | No new paid mode, no speculative headroom |
| Cancellation, replacement, receipt history | Lost response, free delivery, invoice before arrival, correction, held resume; bound edit retains exposure | No automatic authorization, release, retry or replacement purchase |
| Timing and automatic duration | Measured retime, ranked affordable previews, no filler, fixed floor, bound recompile, stale/foreign refusals | Does not author new duration variants or rank creative merit |

The #63 planning dossier is closed; it does not qualify a live account.
Open release gates: actual provider terms and exact-shape bounds,
a supported live dispatcher using the same atomic contract, and explicit
customer consent bound to that authenticated quote. #107 owns the actual test
workspace; #113 and #114 own capped approval and paid evidence. Do not infer any of
these from passing local or hosted tests. No live canary is part of this work.

Additional focused checks:

```sh
PYTHONPATH=tests python -B -m unittest test_v3_costing test_v3_timing_revisions test_v3_review_ui test_v3_routes
node --check web/review.js
```
