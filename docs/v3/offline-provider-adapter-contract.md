# Offline Omni adapter and durable provider evidence

Date: 9 December 2026 (Asia/Kolkata). Related work: [#80](https://github.com/ReelFurnace/cutline-studio/issues/80), [#85](https://github.com/ReelFurnace/cutline-studio/issues/85), [#88](https://github.com/ReelFurnace/cutline-studio/issues/88), and the account evidence gate [#63](https://github.com/ReelFurnace/cutline-studio/issues/63).

## Scope and integration boundary

`cutline/v3/provider_adapters.py` implements a versioned request builder, strict response parser, durable receipt/evidence journal, and an explicitly injected offline transport adapter. It contains no HTTP implementation, credential lookup, API route, worker handler registration, or production enable switch. The constructor requires a transport marked `offline_fixture=True`; this is a trusted test-code boundary, not a sandbox for arbitrary executable transport plugins.

This increment exercises actual workspace databases, the existing shared spending ledger, immutable asset storage and bounded MP4 decoding. The tests use generated local calibration video. They establish software behavior against documented provider contracts; they do not establish that a Google project accepts the request or that generated video is creatively acceptable.

The module interfaces are:

| Interface | Responsibility |
| --- | --- |
| `ProviderIdentity` | Binds trusted account/workspace, run, execution revision, graph node, attempt, original credential version, provider account, model and adapter/API/capability revisions |
| `prepare_omni_request(spec, identity=...)` | Builds and hashes an immutable exact REST request after mode, size, duration, prompt and revision validation |
| `ProviderJournal(v3_store, shared_budget_ledger)` | Stores request, receipt, read intentions, observations, errors, artifact identity and append-only evidence in that workspace database |
| `OmniAdapter(journal, transport=fixture, credential_version=..., provider_account_id=...)` | Executes explicit `prepare`, `submit`, `poll`, `download` and `cancel` operations against the injected fixture |
| `capability_report()` | Separates documented modes, implemented offline coverage, unknown account access and missing production qualification |
| `pricing_inputs(request)` | Records the documented output-only calculation and unresolved charge inputs; always incomplete and never authorizes dispatch |

The main V3 worker and authenticated routes remain unchanged. Future integration must bind provider attempts to claimed graph attempts, enforce the supervisor's dispatch/capacity guard, bind actual account entitlement and credentials, construct complete expiring quotes and add a separately reviewed network transport. An offline ledger fixture is not permission to send its request to Google.

## Supported request profile

The initial adapter supports text-to-video only: `gemini-omni-1.2-flash`, portrait 720p, whole-second durations from 3 through 15, background execution, stored interactions, URI delivery and `Api-Revision: 2026-05-20`. Prompt length is bounded locally. Arbitrary seed parameters, reference conditioning, first/last frames, editing and extension fail before transport. Their public-documentation support does not imply that this implementation supports them.

All request settings and identities participate in the digest. Restoring a persisted request verifies both its shape and digest. A reservation must match that request's exact scope, run, execution revision, model and original credential version. Changing keys or provider accounts cannot silently continue an existing provider request. Verifying already-owned local assets or saving an already-received inline result needs no provider credential; the original pins are checked before each actual transport operation.

## Financial and recovery behavior

The adapter uses `BudgetLedger` in the same workspace database. It does not create another money ledger or infer charges from missing media, asynchronous failure, cancellation, a timeout or a 4xx response. Every accepted or uncertain attempt retains its reservation until the separate audited reconciliation operation receives applicable evidence.

Submission obtains the ledger's single dispatch transition before writing the transport intent. A crash between those records is conservatively uncertain: reopening does not submit again. Once a transport intent exists, subsequent submit calls return the saved attempt. A lost acknowledgement cannot trigger a second create.

A syntactically valid original receipt is persisted before stricter field, enum, media and usage validation. Contract drift therefore retains the accepted receipt even when the response is held. The original canonical media locator is retained independently of later poll responses. A crash after receipt storage but before ledger acknowledgement can recover by polling that same receipt. Receipt values cannot be overwritten in the database.

Cancellation is a distinct, at-most-once provider request. A lost cancellation acknowledgement is reconciled by polling. The cancellation flag prevents another create and never releases money by itself. Cancellation before dispatch leaves a conservative reservation for explicit reconciliation.

Polling, file-readiness lookups and downloads have durable counters, bounded exponential backoff and a ten-minute operation deadline. A rate-limit header can delay a permitted read only within the configured policy. There is no automatic continuation request when the provider returns `requires_action` or `requires_continuation`.

Known identity contradictions set a persistent contract-review flag. A later clean response or repeated download cannot clear it. There is deliberately no public override for this flag in this increment; a future audited reconciliation design must establish how an operator can resolve it without changing historical evidence.

## Wire and media handling

The parser reads raw `steps[].content[]` with `type=model_output`; `output_video` is not accepted as a REST shortcut. Strict bounded JSON rejects duplicate keys, nonfinite numbers, invalid Unicode, excessive nesting and unrecognized contract fields. Responses preserve safe classifications and digests instead of provider error text or user prompts in public state.

The accepted media forms are bounded inline base64 and an allowlisted Files URI. Each adapter retains at most one inline result in memory; evicted attempts retain their durable receipt/hash and can recover through a permitted poll without another create. The documented `https://generativelanguage.googleapis.com/v1beta/files/{id}:download?alt=media` form is normalized to a canonical Files resource for readiness lookup. Arbitrary hosts, credentials, query parameters, fragments and redirects are rejected. The adapter constructs the exact media download route itself.

A completed interaction and an `ACTIVE` file are separate states. `PROCESSING` never triggers a media download. Expiry retains the accepted receipt and reservation instead of generating a replacement. File size/hash evidence, when present, is checked against downloaded bytes.

An accepted MP4 must decode as one H.264 video track with optional AAC audio, 720×1280, constant 24 fps and the requested duration within one source frame. Local resource limits bound subprocess time, memory, output and storage. Persisted output is hashed and records request/attempt/model/adapter provenance. Only a matching video asset produced by that provider attempt can complete the journal. A crash after asset registration recovers the same immutable revision without a second download. A modified saved file is held; it is never silently repurchased.

The source's native audio remains measured metadata. This module makes no audio mixing, speech intelligibility, narrative, factual, continuity or creative-quality determination. All fixtures remain labeled `synthetic_offline`, creative quality stays `inconclusive`, and production qualification remains false.

## Validation and remaining work

`tests/test_v3_provider_adapters.py` covers request and account pins, exact ledger reservation, no duplicate create across crash windows, receipt durability, response drift, bounded polling, cancellation ambiguity, file readiness/expiry, URI rejection, immutable hash/identity conflicts, corruption and real local MP4 persistence/recovery. It uses no provider credentials and makes no external request.

Run the focused suite with `python -m unittest discover -s tests -p 'test_v3_provider_adapters.py' -v` in the repository's normal test environment. It requires FFmpeg/FFprobe/prlimit, as does the runtime's existing real-media suite. The local generated MP4 is a moving calibration pattern, never an AI quality benchmark.

Remaining before provider-enabled runtime: account/project/model evidence (#63), complete applicable pricing and bounded quotes, controlled credential access, reviewed network egress/streaming limits, supervisor/graph integration, actual redacted provider contract captures, supported reference modes, live audio/video quality evaluation, and explicit paid-run authorization. This increment cannot close the full provider, continuity or production-release work packages.

## Primary documentation checked

- [Omni guide](https://aistudio.google.com/docs/omni), re-opened 9 December 2026: raw REST output, URI delivery, inline recovery, file readiness, supported modes and durations.
- [Create interaction API reference](https://aistudio.google.com/api-reference/interactions-api/create-interaction), re-opened 9 December 2026: request and response shapes, model enum and continuation status. This page was available during this increment, although a previous research pass recorded a retrieval failure.
- [Background execution](https://aistudio.google.com/docs/background-execution), re-opened 9 December 2026: API revision example, stored background requests, asynchronous failures, cancellation and polling.
- [Existing pricing/account evidence dossier](provider-capabilities-2026-12-09.md): output-only price derivation and unresolved input, polling, failure, cancellation and invoice behavior. The adapter intentionally exposes no complete price or dispatch authorization.
