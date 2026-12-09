# Independent review: offline provider adapter and durable recovery

Date: 9 December 2026 (Asia/Kolkata).

## Exact scope and verdict

**No unresolved blocking code finding remains in the explicitly offline adapter increment at `0dc41b1993de4eb50a15e7d69c848159e01801fd`.** The initial implementation is `15812f2079930f9f709a38d38ba3637c222dd03c`; the follow-up addresses the two findings below. This verdict covers the three new provider source/test/documentation files, not a provider-enabled production runtime.

To verify compatibility with the current runtime, the reviewer created an isolated detached worktree at root candidate `1a23a8f`, applied those two provider commits and tested the resulting local combination `7a79ab9`. The provider files in that combination are byte-identical to `0dc41b1`. The shared V3 asset, store, costing and media-probe dependencies are also unchanged between the provider branch's base and the current runtime. The newer runtime's legacy database changes were present during the combined tests.

The reviewer made no product-source edits, remote mutations or provider calls. All transport operations were injected in-process fixtures. Test video was generated locally.

## Findings and resolution

### Finding 1 — Aggregate inline-media retention had no bound

**Location:** `OmniAdapter._consume` and its `_results` dictionary. **Severity:** P2 resource defect in this increment.

At `15812f2`, each individual response had a byte ceiling, but one adapter could retain a completed inline result for every attempt until each was downloaded. Reusing an adapter across many attempts therefore had no aggregate memory ceiling. The developer independently identified the same issue during final review.

**Independent reproduction:** prepare and submit three distinct fixture attempts through one adapter without downloading. The original implementation retained three entries in `_results`.

**Fix in `0dc41b1`:** retain at most one inline result. Eviction leaves the request, receipt, original locator, media digest and financial reservation in durable storage; recovery may use a permitted read against the original receipt, never a new creation.

**Independent verification on the combined runtime:** the same three-attempt probe retained one entry; all three receipts and 10-cent fixture reservations remained present. The committed regression completes two real-MP4 attempts, evicts the first, then recovers it with request methods exactly `POST, POST, GET`.

### Finding 2 — Already-owned local media was incorrectly gated by the original credential

**Location:** `OmniAdapter.download`. **Severity:** P2 saved-work recovery defect.

At `15812f2`, `download` checked `_pins` before resolving an already saved immutable asset. Removing the original credential therefore turned a successful local replay into a hold even though no provider request was needed. The same unnecessary restriction affected locally received inline bytes and crash recovery after asset registration.

**Independent reproduction:** submit and save a real local MP4, reopen the adapter with `credential_version=None`, and replay download. The original result became `hold / ORIGINAL_CREDENTIAL_UNAVAILABLE` with zero transport calls, despite retaining the valid asset revision.

**Fix in `0dc41b1`:** validate owned local results before the credential check; enforce original credential/account pins at actual provider-read paths. Persisted request/scope and asset provenance/hash checks remain mandatory.

**Independent verification on the combined runtime:** the saved asset remained `downloaded`, kept the same revision ID and required zero transport calls after credential removal. Committed regressions also cover saving received inline bytes and adopting an asset after a crash without the original key. The missing/wrong-key provider-read tests still prevent external I/O.

## Reviewed boundaries

### Request and financial identity

The canonical request digest includes the account/workspace, run, execution revision, node/attempt, original credential version, provider account, model, API/capability/adapter revisions and request body. The journal verifies the corresponding shared reservation. It does not introduce a second money ledger.

The shared ledger's one-time dispatch transition precedes the journal dispatch intent and transport call. Crashes between those steps are conservative: the attempt cannot obtain a second creation permission. Accepted and uncertain outcomes retain their financial exposure. Neither a timeout, HTTP rejection, asynchronous failure, cancellation nor missing media is treated as evidence of a zero charge. The actual reconciliation authority remains separate and audited.

### Receipts and observations

A valid original receipt is stored before stricter response normalization. Invalid fields or contract drift can hold the result while retaining that receipt. Recovery after journal acknowledgement but before financial acknowledgement polls the same operation. Database triggers protect request and receipt identity and keep transport evidence append-only.

Stale observations cannot roll a terminal operation back into an in-progress state. Conflicting terminal status, model/receipt mismatch or changed media identity requires contract review. The hold is durable; repeated download calls or a later clean response cannot clear it. Unsupported continuation states never trigger an automatic follow-on creation.

### Transport and resource scope

The implementation has no HTTP client, credential lookup, route or worker registration. Requiring `offline_fixture=True` is a trusted test-code contract; it is not a security sandbox for arbitrary executable plugins.

Constructed requests use the pinned Google endpoint. Files identifiers are canonicalized to the allowlisted origin and path; arbitrary hosts, credentials, query parameters, fragments and redirects are rejected. Response bytes, media bytes, response-header count/length, poll/file/download counts, backoff and operation lifetime are bounded. Inline retention is now bounded across attempts as well as per response.

Actual network integration must enforce streaming byte limits, transport deadlines, egress/redirect policy and process resource constraints before returning a response object. The current injected transport interface cannot prove those behaviors for an HTTP implementation that does not exist yet.

### Media and immutable output

Completed interaction status does not by itself establish file readiness. The Files path requires `ACTIVE` before media retrieval. The adapter checks available file size/hash evidence, then uses the bounded local media probe for actual frame/dimension/rate/duration measurements. Media must match the supported 720×1280, constant 24 fps, requested-duration profile. Output remains explicitly synthetic offline evidence with inconclusive creative quality.

Asset completion checks workspace ownership, video kind, immutable bytes, request/attempt/model/adapter metadata and producer identity. A crash after asset registration can adopt the original revision; saved-file corruption cannot silently become a new purchase. An unrelated asset with copied metadata is rejected.

## Independent validation

| Candidate | Activity | Outcome |
| --- | --- | --- |
| `15812f2` on runtime `1a23a8f` | Three-attempt inline retention probe | Unbounded aggregate-retention behavior reproduced |
| `15812f2` on runtime `1a23a8f` | Missing-key replay of a saved real MP4 | Unnecessary local-recovery hold reproduced |
| `0dc41b1` on runtime `1a23a8f`, local combination `7a79ab9` | Complete provider and shared-cost suites | **55 tests passed in 2.999 seconds**: 39 provider tests and 16 costing tests |
| Same final combination | Repeated independent retention and local-replay probes | Both findings fixed; retained receipts/exposure and zero-I/O asset replay verified |

The tests exercise real workspace databases, the shared ledger, actual locally encoded MP4s, parser/URI failures, crashes before and after intent/acknowledgement/asset commit, durable read budgets, cancellation ambiguity, stale/conflicting observations and corrupted or unrelated media. They are not captures of live provider behavior.

## Documentation cross-check

On 9 December 2026, the reviewer opened the official [Omni guide](https://aistudio.google.com/docs/omni), [Interactions create reference](https://aistudio.google.com/api-reference/interactions-api/create-interaction) and [Files reference](https://aistudio.google.com/api-reference/files). The guide distinguishes the SDK convenience field from raw REST `steps[].content[]`. The API reference lists the supported model and continuation status, and the Files reference distinguishes processing from active files and documents the identifier constraints used here.

The strict normalizer intentionally implements a supported subset. Actual account-specific response captures and entitlement checks remain required before calling the adapter production compatible. Public documentation alone is not evidence of access, complete billing behavior or generated-media quality.

## Remaining release obligations

This increment can be integrated after the exact candidate and required CI are confirmed. It does not close the whole provider work packages. Remaining work includes graph-claim and supervisor dispatch-guard wiring, actual credential and account qualification, complete expiring cost authority, a reviewed network transport, supported reference/conditioning modes, redacted live captures and separately approved quality evaluation.

No offline success authorizes a paid request or production promotion. Issue #63 remains an account-evidence gate. The role of this implementation is to make future provider integration reviewable and to preserve paid-work invariants before that authorization exists.

## Separate legacy fixture review

Reviewed test-only commit `5e6b96a0619f77a1c513984697c56ad019cae37c` (integrated by root as `1a23a8f`). No blocking finding. Explicit catalog columns preserve the unavailable-ledger scenario; the storyboard fixture supplies the authoritative action/reason shape; the billing retry fixture pins its original test credential and obtains a server-generated quote. Its existing authentication, exact confirmation, cap, one-retry and retained-exposure assertions remain intact. The integrator supplied the 51-test result for that fixture change; this reviewer did not present it as an independently repeated full suite.
