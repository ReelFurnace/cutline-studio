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

## Scoped inspection and closure evidence

The existing authenticated `GET /api/v3/spending` supplies the original
run's scoped ledger attempts (including disposition, ceiling and accounting
version). The existing scoped `GET /api/v3/runs/{run_id}` supplies the safe
hold reason and action availability. Neither endpoint needs a new selector,
authority, export, or writer for this walkthrough. The rounded-cost
projection's optional `fixture_holds` is intentionally not a compatible
simulator for the distinct `omni-worker:v1` cohort: unavailable is not empty
and must not become a zero estimate. `OfflineSettlement` still rejects this
namespace. In particular, an internal synthetic race against its ledger is
not an operator's evidence-authorized release.

The private evidence chain is scoped before resolving the attempt:

| Evidence to check privately | Redacted workshop meaning |
| --- | --- |
| Original graph claim + materialized request, plan approval fingerprint, quote, exact prepared wire digest, original credential version | Exact fixture attempt matched; no other run, revision, workspace or credential used. |
| Graph opening, ledger dispatch and one-use send fence, first immutable receipt proof and response hash | The original operation was observed, or it was not; no raw receipt, opening token or response exposed. |
| Journal read intents and normalized statuses with durable counts and deadlines; optional targeted cancel intent | Bounded reads/cancel were requested, not proof of successful delivery or charge. |
| Owned producer attempt, media digests and immutable asset revision linked through graph and journal | The retained output was verified and safely reused, or delivery is still unavailable; no file paths/URLs. |
| Ledger disposition, dates and versions, original authorized maximum, audited settlement evidence if one exists | Reserved is an estimate. No receipt, timeout, rejected response, cancellation acknowledgement and a corrupt/missing asset are not verified zero-cost outcomes. |

A reader should never create a journal or recover a claim during an
inspection. An unsupported or inconsistent record remains unavailable with
its original ledger exposure retained. A public message or redacted report
must not include audit actors, evidence references, request bodies, secret or
signed URLs, key references, actual provider receipt IDs, or another account's
records. Preserve those fields privately for authorized investigation.

### Layer distinctions

- #233's worker fixtures cover one opening, receipt-first and no-receipt
  crashes, credential pinning, processing and two 429 backoff periods, one
  validated delivery, failure, fake billing rejection, file/download expiry,
  local/fake cancellation, interrupted cancellation and revoked authority.
  Exact hosted completion is necessary for any claim about the final tree.
- The follow-on tests exercise a real worker process exiting immediately
  after immutable video ingest but before linking it to the original journal
  and graph, and a corrupt-bytes hold that is visible through current
  authenticated #78 reads to only the correct tenant. These do not define new
  provider response formats or a settlement operator.
- Standalone adapter and HTTP fixtures cover malformed/duplicate-key data,
  constraint violations, file hash/size failures, private detail and redirect
  handling, stale observations, repeated/contradictory terminal results and
  foreign scope/pins. These are valuable layer checks, not evidence that
  every raw shape was re-run end-to-end through the graph.
- The [Interactions API status reference](https://aistudio.google.com/api-reference/interactions-api/create-interaction)
  documents statuses such as `failed`, `incomplete` and `requires_action`,
  not a general guarantee of a separate universal safety-refusal or
  billable/no-charge status for Omni. #88 must catalog any supported refusal,
  real billing-rejection shape, stale/mismatched response, missing/oversized
  asset and delayed duplicate success with their actual provenance. A mock
  HTTP 402 is a labeled fault case, not a demonstrated Gemini billing rule.
  No live fixture is implicitly required or approved.
