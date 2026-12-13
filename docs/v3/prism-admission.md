# #77: a price calculation cannot authorize the prism request

**Offline proof only. Keep #77 blocked for live use.** This exercises the
[reviewed #210 projection](prism-interactions-projection.md) from development
`3eb21f9ee347108adcee7cf12875a960f403d893`, not #205's 2,048-token envelope.
No application code, account settings, customer ledger, provider adapter or
live dispatch route changes.

```sh
python -B -m tools.v3_prism_admission
PYTHONPATH=tests python -B -m unittest test_v3_prism_admission test_v3_prism_projection test_v3_costing test_v3_plan_admission test_v3_spending_preview -q
```

The tool rebuilds the hand-authored Director control locally. Its mock callback
counter measures **only** entries into the fixed no-network timeout stub, not
Director's local prompt-building callback. There is no input, database-path
option, provider client, key lookup, correction, retry or settlement.

## Two different experiments

1. [Known public rates](../../cutline/v3/request_prices.py) at the documented
   full 1,048,576 input and combined 8,192 output/thought bounds yield an
   arithmetically complete USD 0.817152 example (82 cents rounded up).
   Even a mock approval of this fresh quote yields **zero** reservations,
   intents and timeout callbacks without authenticated fixture terms.
   Neither this arithmetic nor a budget alert establishes a real invoice cap.
2. **Invented** input/output rates (1,000,001 and 2,000,003 micro-USD per
   million tokens), 64-token minima, 128-token increments and no other
   billable items exercise integer rounding. The two maxima round up to
   1,048,578 + 16,385 micro-USD, or **107 fictional cents** reserved.
   This is neither a live price nor a suggested user limit.

The exact first-attempt body is 18,521 bytes, SHA-256
`e1a01b6cf9edc7d83039554ba0882c550007710592cac5b470e1d424266ba591`.
A second digest pins the full [fingerprint](../../tests/fixtures/v3_director/prism-interactions-projection-v1.json)
including method, destination, public headers and prompt identity. The offer
binds those identities to fixed workspace/run, fake project, credential version,
revision, rates and validity window. Separate domain-tagged HMACs under a
throwaway random secret authenticate the test terms and the single attempt's
quote digest and cap. This models trusted inputs, not real BYOK verification
or an authenticated customer consent flow.

## What a failure leaves behind

- The lab creates a new temporary Store with account-wide budget checks. It
  uses BudgetLedger.reserve. The signed source lives in the **same** temporary
  SQLite database. A lab-only ledger subclass rechecks the source, projection,
  credential and expiry after the tentative hold and audit event, inside that
  transaction. A previous revocation rolls both writes back; another writer
  cannot change the terms while the transaction owns the SQLite writer lock.
  The standalone intent transition rechecks terms under the account lock,
  before and after its tentative write. This is not a graph/plan attempt.
  The source and refusal tables are not application migrations. A verified pre-claim mismatch leaves the original
  prepared hold intact, with no intent. Restoring old terms or reversing time
  cannot revive that attempt through this lab. A transient account refusal
  rolls back without invalidating unchanged terms.
- After a committed intent, the lab checks the same pins again immediately
  before the stub. Only the local counter runs under that lock, never network
  I/O. If a known pin changes, no stub runs. If not, at most one
  competing caller reaches the stub and simulates a lost acknowledgement.
  Both cases conservatively retain uncertain exposure. Reopening the Store
  and ledger against the same SQLite file (same process and signer) cannot
  replay the attempt. A separate Python interpreter also opens the post-timeout
  SQLite file **without the signer**, verifies the uncertain 107-cent hold
  and observes ordinary BudgetLedger.mark_dispatching return False. That is
  a ledger restart check, not recovery of a production authority or receipt.
- This is not a production admission primitive. The fixture fence applies
  only inside this proof. Real account tariff coverage and cutover, isolated
  BYOK, actual consent, transport and reconciliation remain unqualified.
  No real request, live smoke, invoice ceiling or creative acceptance follows.
