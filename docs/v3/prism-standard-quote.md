# #77: what would the single prism planning request cost?

**Held, not an offer.** This is a read-only comparison of the two published
Standard text schedules, not a full Short price, account estimate, provider
hard cap or permission to send. Run from the checkout root:

```sh
python -B -m tools.v3_prism_quote
PYTHONPATH=.:tests python -B -m unittest -q test_v3_prism_quote test_v3_director_runner
```

The command rebuilds the local [#210 first POST](prism-interactions-projection.md)
for the sourced `science_prism_30` control: Interactions, `gemini-3.8-flash`,
18,521 bytes, SHA-256
`e1a01b6cf9edc7d83039554ba0882c550007710592cac5b470e1d424266ba591`.
Different bytes or projection require review. No database, account key,
token-count request, provider client or real response is needed.

## Conditional token arithmetic

Use the [published input window and Standard USD rates](https://aistudio.google.com/docs/models/gemini-3.8-flash#pricing)
and the [combined generation limit](https://aistudio.google.com/docs/thinking#token-limits).
The full 1,048,576-token input window is a deliberately conservative scenario,
**not** a count of this body or a contractual billable-input guarantee.
The POST sets one 8,192-token maximum for text **including thinking**;
low thinking does not mean zero cost. No caching discount is assumed.

| Published window | Input USD/M | Output USD/M | Input USD | Output incl. thinking USD | Token subtotal USD |
|---|---:|---:|---:|---:|---:|
| Through 2026-12-31 | 0.75 | 3.75 | 0.786432 | 0.030720 | 0.817152 |
| From 2027-01-01 | 1.50 | 7.50 | 1.572864 | 0.061440 | 1.634304 |

Tests compare both rows to the [dated evidence](provider-capabilities-2026-12-09.json).
There is no automatic switch based on local time. Account cutover timezone,
effective project rates, billed input coverage, minimums, rounding, other
charges, currency and tax remain unverified. No speech, video, media inputs,
references, critic, correction, retry, rendering, explicit storage/cache
creation or export is requested. This does not price those operations at zero.

## Why it cannot launch

The saved-job review uses the existing request fingerprint (workspace,
project, credential version and transport limits), saved intent digest and
protected Director namespace. It reads an offline import, not Settings.
Neither report proves key eligibility, account headroom or owner consent.
Both quotes include an unpriced planning line, so the invoice ceiling stays
unknown. The short local comparison window is not proof of tariff validity.
Even rounding the two subtotals up to cents or supplying an oversized budget
cannot create a Director approval or generic ledger reservation.

The [private runner test](../../tests/test_v3_director_runner.py) starts with
its **existing fictional** 21-cent reservation. Returning no valid authority
for either public quote holds that attempt, with no key resolution, no HTTP
open and no repeat. This differs from the fresh review, which creates no hold.
The [older 107-cent admission exercise](prism-admission.md) only tests synthetic
terms and integer rounding. Neither fictional number is an account limit.
This tool does not register a dispatcher, change live routes, replace trusted
transactional approval, or verify creative suitability. Keep #77 open.
