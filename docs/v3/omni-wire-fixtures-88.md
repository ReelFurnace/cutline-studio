# Gemini Omni offline wire fixtures (#88)

The [versioned corpus](../../tests/fixtures/v3_omni_wire/2026-12-16.1.json) describes
the one Cutline motion fixture: server-pinned Gemini Omni 1.2 Flash,
Interactions v1beta, portrait 720p, text-to-video, 3–15 whole seconds, no
references. It does not enable Gemini in normal Studio, supply a production
transport, or price a real request. Shape limits come from
[#80](https://github.com/ReelFurnace/cutline-studio/issues/80), the source dossier
from [#63](https://github.com/ReelFurnace/cutline-studio/issues/63), and the
worker boundary from [#85](https://github.com/ReelFurnace/cutline-studio/issues/85).
[Delivery integration #55](https://github.com/ReelFurnace/cutline-studio/issues/55)
and [release requirements #32](https://github.com/ReelFurnace/cutline-studio/issues/32)
remain separate.

## How to read each case

- **Documentation shape:** small author-written examples of the portions of
  the [Omni guide](https://aistudio.google.com/docs/omni),
  [Interactions API](https://aistudio.google.com/api-reference/interactions-api/create-interaction),
  [background execution](https://aistudio.google.com/docs/background-execution)
  and [Files API](https://aistudio.google.com/api-reference/files) that this
  adapter recognizes. IDs, prompts, timestamps and content are authored
  fixtures, not vendor golden transcripts.
- **Synthetic fault:** forced errors and controlled mutations, not observed
  Google behavior. A failed fixture labeled policy refusal and an injected
  HTTP 402 test safety behavior, not a universal refusal status, live billing
  policy or evidence that Google uses these codes.
- **Approved live capture:** none. The corpus cannot establish project access,
  effective billing, visibility of receipts, production compatibility or media quality.

The inventory records provenance, date, official sources, redaction, route and
request settings. Literal bodies preserve cases like duplicate JSON keys that a
parsed object would erase. Hosted CI generates synthetic MP4 bytes and derives
the Files size and SHA-256 from that artifact. No account key, signed URL, customer
content, real receipt, invoice or project identifier belongs in this corpus.

## Evidence and scope

| Behavior | Real offline entry point and assertion |
| --- | --- |
| Admitted request, duration and stale capability | Request preparation and persisted request reader check the motion profile and fail closed on stale pins or unsupported options. |
| Submit, processing, completion, Files readiness and media delivery | Actual #85 WorkspaceWorker with versioned wire examples, an admitted reserve, verified asset hashes/metadata and timeline. Reopen on each tick; assert one POST, two Interaction GETs, two Files GETs and one media GET. |
| Cancellation and terminal states | The actual adapter consumes the documented cancellation shape and preserves the original receipt/reserve. Worker tests cover interrupted cancellation, local stop and bounded recovery without a second cancel. |
| Failures and unknown outcomes | Malformed/duplicate keys, missing/wrong receipt, unsupported fields/enums/result, empty asset, policy-like failure, 429/402, oversize and expiry use real adapter entry points and preserve authorization, not a second purchase. |
| Delayed success and out-of-order status | The adapter journals an older processing observation after completion as stale, then handles a delayed copy of the same completion without changing the receipt, locator or accepted observation. One validated file is retained and reused after reopen, with no extra POST, status GET or download. |
| Tenant, credential and process-exit recovery | Actual receipt reader rejects another workspace. Existing #85 tests cover exact credentials and real process exits before receipt commit, between receipt and ledger/graph update, between file ingest and graph completion, and during a cancel. |

Use the existing hosted backend Verify with the no-network guard; the added
tests also deny socket creation and use injected transport. Report the exact
hosted commit, not a source-only pass. A retained synthetic asset cannot change
actual eligibility, quality, reserved spend or production qualification.

## Refresh process

1. Compare dated official sources against exact model, endpoint and schema.
   Record changed duration/aspect/inputs, status/redaction, read/cancel/retention
   semantics and known versus unknown pricing. Do not silently migrate an
   admitted request or its quote.
2. Add a new version next to this frozen corpus. Preserve old fixtures and
   digests. Explain changes to user intent, consent, costs and how the adapter
   safely stops on unsupported new shapes.
3. Independently review provenance, redaction, actual wire/graph assertions
   and pricing implications. Require exact hosted no-network CI. Never copy
   private raw evidence or enable a provider probe just to get CI green.
4. Real project/model/region and credential eligibility, quota/concurrency,
   invoice rounding, risk and cost of reads/cancel/failures, live output
   retention and media quality remain with separately authorized
   [#113](https://github.com/ReelFurnace/cutline-studio/issues/113) and
   [#114](https://github.com/ReelFurnace/cutline-studio/issues/114) canaries.
   Existing synthetic reserves do not count as provider spend.
