# Retained 45-second affordability fixture (research/QA preparation)

Status: **offline synthetic acceptance proposal only**. This does not implement
production preflight or close #77. It uses the existing `Quote`, `Tariff`, `Charge`
and `BudgetLedger` from development `c78acb668b79900b7265b76ea5d6f11102cf6a4e`.
Only a new test module and this document are proposed; no API, worker, schema,
provider, or existing ledger implementation changes.

## Evidence and dependency boundaries

- [#77](https://github.com/ReelFurnace/cutline-studio/issues/77) retains the
  superseded #31 regression: 430 cents generic lower bound versus 454 cents
  rounded complete purchases; reject before buying required speech.
- [#71](https://github.com/ReelFurnace/cutline-studio/issues/71) still needs the
  trusted execution/prerequisite admission boundary, measured timing revisions,
  and dispatch evidence. A creative draft is not executable authorization.
- [#63](https://github.com/ReelFurnace/cutline-studio/issues/63) still needs actual
  account/model entitlement and unresolved billing evidence. Synthetic pricing
  below is deliberately not current Gemini pricing, a supported provider request
  shape, or permission to spend. No live provider call is needed for these tests.

The issue explicitly permits a versioned equivalent example tariff. This fixture
is such an equivalent, not a reconstruction of undocumented historical rates.

## Synthetic tariff `synthetic-affordability-45s-v1`

All monetary arithmetic uses integer micro-USD (10,000 per cent). Each tariff is
revision `v1`, with evidence marker `fixture:synthetic-not-provider-pricing`.

| Required purchase | Synthetic price and billing rule | Cost |
| --- | --- | --- |
| Planning | One bounded request | 10 cents |
| Narration | One bounded request | 60 cents |
| Six video shots | Each requests 7,500 ms; round each to 1,000 ms; 8 cents/second | 6 × 64 = 384 cents |
| Complete executable fixture | 10 + 60 + 384 | **454 cents** |

The old shortcut is 45 seconds × 8 cents + 70 cents = **430 cents**. Final desired
coverage is 45 seconds, but purchased coverage is 48 seconds. Trimming does not
refund the three purchased seconds. The actual executable `Quote` reports 454
cents for minimum, expected and maximum because these synthetic quantities are
fixed; it must not mislabel the old aggregate shortcut as its lower bound.

Unused categories are explicitly excluded **only in this synthetic plan**. A
real required input/reference/critic charge must instead carry a supported price
and conservative bound. The tests introduce an unknown required video-input
price and verify it cannot silently become zero.

## Proposed ordering exercised by the test-only coordinator

1. Build the complete remaining quote, including all required prerequisites.
2. Reject unknown required rates/maximum usage before any reservation or callback.
3. Compare the whole remaining quote plus recorded exposure against the run and
   account limits before purchasing narration or other prerequisites.
4. For the admitted synthetic sequence, use existing exact per-purchase ledger
   reservations and `mark_dispatching` before invoking a local fake callback.
5. On measured timing changes, create a new remaining quote and revision; keep
   previous settled and unresolved exposure and do not repurchase saved stages.

With 430 or 453 cents authorized, the fixture records **zero callback invocations
and zero reservation attempts/rows**. At exactly 454 cents, eight fake purchases
reserve 454 cents total. No provider request is made.

After the synthetic planning charge settles at 10 cents and narration retains
60 cents unresolved, measured timing of 8,100 ms per shot rounds to six 9-second
purchases (432 cents). Required total becomes 502 cents, 48 cents above the
original authority. The changed plan is refused before new reservations or
callbacks, preserving all previous ledger rows/audit and the fixture's saved
artifact dictionary. This dictionary check is not a production artifact-resume
integration test. No increase of the run cap is performed or implied.

## What these passing fixtures cannot establish

The coordinator lives only in `tests/test_v3_affordability_preflight.py`. It checks
whole-plan feasibility and then makes sequential per-purchase reservations,
releasing the lock between those operations. It does **not** implement a durable,
atomic whole-plan admission/authorization workflow and must not be copied into
production. Concurrent competing work could change affordability after this
fixture's preflight; existing per-purchase safeguards alone do not prove that
paid prerequisites cannot be stranded. Scope/authorization freshness, trusted
manifest resolution, approved cap increases, actual worker/API wiring, crash
recovery, account/provider capability evidence and invoice accuracy remain #77
and dependency acceptance work. Existing costing tests cover some ledger races
and replay cases separately, not that missing whole-plan workflow.

The tests verify deterministic arithmetic and this explicit proposed ordering,
not creative quality, factual accuracy, visual consistency, actual speech
measurement or real provider cost. No source/API/CI, production data, remote
issue/board state, merge or deployment is changed by this fixture.

## Offline verification command

```sh
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p 'test_v3*costing.py' -v
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p 'test_v3_affordability_preflight.py' -v
```

Use a disposable local account database. These commands do not execute the full
application verification suite or a real dispatch-boundary test.

## Additional atomic reference (offline only)

`tests/test_v3_affordability_atomic.py` exercises a separate, narrower question:
can the existing accounting store reserve a pristine graph's known purchases
without a lock gap, new schema, or duplicate exposure? Its deliberately limited
fixture resolves an immutable saved offline graph through `V3Store`, then prices
each motion request at one **invented** rate. It is not a real provider quote.
Two requests at 720.0001 cents require **1,442 cents**, not the 1,441 cents
obtained by rounding the combined quote. A prepared row per planned purchase
represents its portion of the hold. All are inserted under the same real account
file lock and SQLite transaction, using the existing ledger with a test-only
borrowed-transaction adapter. Subsequent synthetic dispatch uses the *same* row;
there is no umbrella exposure or second reservation. Approval results never
confer dispatch permission.

The tests start two independent workspace processes with database connections
they open themselves, then contend for exactly one plan's remaining UTC-day
allowance. They check the winner's entire hold and the loser's empty ledger.
Other cases cover rollback after the first insert, persisted receipts, uncertain
exposure, replay and pin/cap mismatch after restart, stale and revised quotes,
scope mismatch and already-started graph refusal. The existing graph's saved
fixture receipt is still pollable, unchanged, after refusal. These are disposable
SQLite records and synthetic operations, not live receipts or measured prices.

**Boundary:** This does not change the API, worker, production accounting, schema
or dispatch authority. The fixture prices only an already-compiled, fresh
offline graph with video and explicitly local nodes. It refuses to convert a
partially purchased or retimed run, infer transferable authority from an asset,
or automatically release expired/unused portions. Real per-node materialized
inputs, expiry/cancellation at dispatch, durable operator authorization and
release/requote, and provider/model/credential mapping still need a production
design. No crash-kill, live/staging, billing, or production-readiness claim.

Run all three focused modules in one offline discovery invocation:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=tests python -m unittest -v test_v3_affordability_atomic test_v3_affordability_preflight test_v3_costing
```
