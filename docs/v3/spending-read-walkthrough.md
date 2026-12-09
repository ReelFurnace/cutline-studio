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
