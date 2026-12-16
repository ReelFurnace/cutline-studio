# Offline worker receipt evidence (#85)

This is an explicitly injected one-shot **synthetic fixture**. It is not a
new mechanism for public requests, real Gemini credentials, network access,
provider pricing, charging users, or settling spend. The production path stays
disabled. No creative-quality or live-API compatibility claim follows.

## Cancel and read policy

- Local cancel stops new descendants. By default it does not call Gemini,
  retry the original request, or download output even if the operation
  ultimately completes. Original receipt evidence and the estimated reservation
  remain. An already-owned verified asset can still be retained without a
  provider read; cancellation is not reversed. If a read was already opened,
  keep its bounded evidence: a completed Files readiness probe must not
  trigger a fresh media download if local cancellation or worker authority
  loss became visible meanwhile.
- The harness can explicitly enable a **fake** cancellation against its verified
  original interaction. The worker checks the saved receipt and request,
  original credential and scope, active graph cancellation, original deadline
  and retained reserve. It fences one cancel intent before transport, releases
  all account/SQLite locks before I/O, and does not reopen the generation
  intent. Settlement cannot lower the retained reserve during that local
  invocation. The normal shared V3 worker authority is required before
  cancellation recovery can write, and at each transport hop; loss of the
  fence propagates to the shared supervisor. The local graph stop check is
  serialized with each journal read intent. A process exit leaves one durable
  cancel intent; reopening fences the old invocation, not the provider's
  financial outcome.
- The optional fake cancellation lane may make bounded same-receipt
  **status** reads after a lost cancellation response, while the original
  reservation remains held. It cannot download an unused result, send a
  second cancel, buy a replacement or credit the reserve automatically.
- Provider terminal status, rate limit, billing-like transport rejection,
  Files PROCESSING, Files expiry and download expiry mean different things
  to the worker. A 402 in the synthetic fixture is not a captured provider
  invoice and even a definitive transport rejection does not settle billing.

The [Google background-execution guide](https://aistudio.google.com/docs/background-execution#cancellation-and-deletion)
documents a targeted cancel and subsequent state changes. The [Omni delivery guide](https://aistudio.google.com/docs/omni#retrieving-videos-with-an-uri)
and [Files API](https://aistudio.google.com/api-reference/files) document
separate status/readiness/download operations and expiring file metadata.
These sources do not establish that any status/File GET, cancel, partial
generation, safety refusal or lost response is free or refundable for the
target account. No ID, original key, invoice or real request was opened for
this fixture. Do not turn a synthetic read count into a live quote.

## Operator evidence and boundary with #78/#88

The current graph's safe hold reason and aggregate exposure are not an
operator settlement. The fixture keeps the immutable original request,
quote/credential binding, one opening, response digest, receipt proof,
cancel intent and received-asset hash in the private journal. Do not display
the internal audit DTO: it can include provider references and evidence IDs.

A follow-on read-only walkthrough should bind a verified current account
and workspace before looking up an attempt; reject mismatched scope without
revealing existence. Return only normalized transport/verified delivery
state, receipt-retained yes/no, reserved amount as an estimate, actual-known
yes/no, and a safe next action. Compare the same authorized read twice and
after reopen; ensure unauthenticated and sibling-scope requests cannot learn
receipts, prompts, secrets, paths, signed links or operator details, and that
reads do not mutate any state. #78 owns any separately approved, evidence-
backed settlement. Timeout, absence, or acknowledgement never auto-release
funds; a new invoice action is intentionally not wired for this namespace.

#88 owns the versioned raw provider-response corpus. Worker fixtures exercise
end-to-end state, hop counts, held exposure and recovery rather than certify
raw responses for provider access. Real eligibility, read/cancel costs and
account-specific charge reconciliation remain gated behind explicit #113/#114
authorization. An expired locator is a typed held result, not permission to
refresh unverified URLs, replace a receipt or generate again.
