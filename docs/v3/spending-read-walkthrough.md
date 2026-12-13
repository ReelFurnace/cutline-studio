# #78: read-only spending walkthrough (offline)

At development commit `da5daf2e9cab59117173eeb7daf9e979367faca8`, the
existing `GET /api/v3/spending` returns spending attempts for the authenticated,
cookie-selected workspace. It is an offline-V3 route, not a billing provider
or a settlement action. Reproduce this walkthrough using only temporary,
synthetic accounts:

```sh
python -m unittest discover -s tests -p test_v3_spending_read_walkthrough.py -v
```

## What the operator can infer

| Saved state | Current amount | Interpretation |
| --- | ---: | --- |
| Prepared | 30¢ | Reserved, no dispatch intent recorded |
| Uncertain | 20¢ | Reserved, outcome unknown; not a confirmed charge |
| Corrected | 12¢ | Synthetic charge originally recorded as 15¢ and corrected to 12¢ |

Summing the three current ceilings gives **62¢ of exposure**, including **50¢ reserved**.
Only 12¢ is represented by a final, corrected ledger amount. Do not add
the original 15¢ again. These amounts use USD cents, fabricated tariffs and
local evidence; none represents real money. The read returns individual rows;
the table above is a **fixture-only summary**, not an existing API response.

## What was checked

- The owner makes two authenticated GETs and a third after reopening the
  fixture database and application. Current rows match exactly. The fixture
  compares full values before and after reads for spend reservations, events,
  evidence, holds, execution attempts/events, and provider attempts/events.
  No provider transport runs. This is not a claim that a fresh V3 application
  creates no schema when it first opens.
- A sibling workspace sees its own empty list. A stale workspace pin gets
  HTTP 409; a guest gets 401. Two separately authenticated synthetic public
  accounts confirm one account cannot read the other's attempt.
- The authenticated response contains operational attempt, run and revision
  IDs; **do not share the raw response** as a redacted report. The summary
  contains only counts and amounts, never an ID, receipt, reason, actor,
  credential pin or timestamp.

There is no demonstrated API for an operator to inspect underlying evidence
or approve a settlement. No data is imported from legacy suggestions. This
fixture does not verify provider charges, billing-window policy, corrected
amount provenance outside its own setup, or the release readiness of #78.

## Inspect a held whole-plan fixture without changing it

The original spending list above is unchanged. With the offline Review UI
enabled, open the saved run, expand **Costs and reservations**, then choose
**Check saved costs**. The same authenticated
`GET /api/v3/runs/{run_id}/cost-projection` now also explains unresolved
holds for #77's `rounded-v1` synthetic comparison plan. Reproduce the
example via the real WSGI application and Review client using disposable data:

```sh
PYTHONPATH=tests python -B -m unittest -v test_v3_spending_preview \
  test_v3_review_ui.HumanReviewUI.test_hold_preview_uses_the_same_read_and_clears_on_lost_scope
```

The test admits the six-shot plan, reserves its synthetic maximum, and
simulates one accepted narration request **before** measuring the read.
Previously, **$0.00 settled / $4.54 reserved** did not tell the reader
which requests had left the queue. The same totals now include this breakdown:

| What the reader sees | Why it is held | If one request is proven uncharged |
| --- | --- | ---: |
| Motion, 6 × 64¢ | No send intent recorded | $3.90 still reserved |
| Narration, 1 × 70¢ | The operation was accepted, not confirmed billed | $3.84 still reserved |

These are independent what-ifs, not an adjustment or a promise of available
account funds. For example, a **confirmed full** 70¢ narration charge instead
would move 70¢ to settled and leave $3.84 reserved. Without evidence all $4.54
stays reserved, including after restart, timeout or calendar rollover. A
local handler marker is not an operation receipt. No already-resolved amount
gets a second preview.

The optional `fixture_holds` object contains only categories, reason codes,
counts and amounts. It is read from the aggregate's SQLite snapshot after
enabling query-only mode. The reader checks the recorded approval and pinned
quote, held-event sequence, original request and worker state. A whole-plan
marker with unverifiable or unsupported records yields `null`, not zero;
Review keeps the independently validated historical totals visible but
withholds the hypothetical breakdown and says the details are unavailable.
An empty verified group list means no remaining holds. Runs without a
whole-plan marker retain their original response without an error message.
Invalid run, workspace or aggregate data still suppresses the entire display.

No new role, export, attachment, settlement, retry, provider call or permission
is added. The full API envelope still contains scoped run information; do not
publish it as a redacted audit export. Evidence ingestion, account-specific
billing, authorization to reconcile, corrections and export remain separate
requirements. This walkthrough alone does not complete #77 or #78.
