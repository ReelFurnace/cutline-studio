# Durable authenticated director journal — #73

## What this increment establishes

The director's original bounded planning helper retained attempts only in memory. `DirectorJournal` adds an authenticated, immutable record of the source context, original brief and response inputs, prompt/capability/validation policy, each attempt intent, original response, assessment, and final result. A process restart or exact request replay cannot silently replace those records or invoke an unresolved attempt again.

This is an **explicit offline import path**. The fixed local `OfflineImportedResponses` source supplies text that the authenticated caller imported in advance. Neither the API nor the service can label that text as newly generated, verified model output or a recorded provider response. Its provenance is always `caller_supplied`, its source is `offline_import`, and provider requests remain zero. No model network adapter, credential lookup, purchase permit, worker admission or production-release action is added.

The increment addresses the durable-service gap in [#73](https://github.com/ReelFurnace/cutline-studio/issues/73) and connects its accepted draft to the existing offline compiler used by [#71](https://github.com/ReelFurnace/cutline-studio/issues/71). It does **not** complete either issue: actual model quality, trusted source-review authority, measured timing revision integration, complete paid feasibility, live ledger/transport integration and the broader review evidence remain separate requirements.

## Activation and API

Both `CUTLINE_V3_OFFLINE=1` and **`CUTLINE_V3_DIRECTOR_JOURNAL=1`** are required. The new flag defaults to `0` in Compose. A disabled journal returns `DIRECTOR_DISABLED` without initializing its schema family. Disabling it preserves existing history. Ordinary V3 preview/admission behavior remains unchanged.

The routes use the existing authenticated V3 server boundary: server-selected account/workspace, required JSON intent and workspace pin on writes, Origin checks, strict JSON/body limits, no-store responses, and the release admission fence. Callers cannot choose another scope, principal, model, capability snapshot, provenance label or provider-dispatch grant.

| Route | Behavior |
| --- | --- |
| `POST /api/v3/director/contexts` | Save an immutable source-context revision; body contains API version, request ID, sources and optional parent revision ID |
| `GET /api/v3/director/contexts/{revision}` | Read that exact authenticated context, including supplied source excerpts |
| `POST /api/v3/director/jobs` | Save the immutable planning request and execute its bounded offline imported-response sequence |
| `GET /api/v3/director/jobs` | Read the bounded request inventory |
| `GET /api/v3/director/jobs/{job}` | Read attempts, result and current policy/uncertainty state |
| `GET /api/v3/director/jobs/{job}/evidence` | Read the same record with private original input, prompt messages, responses and source context |
| `POST /api/v3/director/jobs/{job}/resume` | Explicitly finish recoverable local validation using the same saved request; unmatched intents are held |

All API results carry `cutline.api.v3`; journal documents carry `cutline.director-journal.v1`. A new creation returns 201 and a matching idempotent replay returns 200. Reusing an identifier with changed input returns `DIRECTOR_REPLAY_CONFLICT`.

A job body supplies `mode: "offline_import"`, an immutable `source_context_revision_id`, the brief without inline sources, one to three response texts in their intended correction order, and an optional positive integer `quote_ceiling_cents`. The ceiling is an advisory draft quote constraint, not a reservation, price qualification or authorization to spend. Conversion to the director's Decimal constraint is exact even when a caller thread has altered its decimal precision.

Response texts are separate from the brief/source-context record. They may be invalid JSON or invalid candidates: those original rejections are retained. Invalid framing, oversized inputs, unsupported API fields or forged authority fields are rejected before a planning attempt is created. A structurally bounded brief rejected by the director is instead retained as an `invalid_request` result with zero callback intents.

## Source context and provenance

Each context has its own revision ID, document hash, authenticated supplying account, workspace and `cutline.director-source-context.v1` contract. Parent revision links are optional, bounded and checked against exact retained parent hashes. The service never chooses an implicit “latest” revision. Publishing another context revision does not change a job already bound to an older one.

Sources are caller-supplied excerpts with stable IDs, titles and supplied HTTPS URLs or null. URLs are never fetched. Supplied facts, supported-claim declarations and inferences remain model/caller statements until separately reviewed. Every context says `supplied_unverified`; every result says its source support is unverified. Authentication records who supplied the material; it does not prove truth, legal ownership or a distinct human's identity. The shared owner account retains its existing identity limitation.

The original source context and creative intent enter the director's versioned prompt as untrusted data. Candidate claims must reference actual supplied source IDs and narrative event IDs. A fabricated source ID is rejected. Valid structural links alone do not establish factual support, and no source-review approval endpoint is introduced here.

## Persisted identity and failure boundaries

The service owns seven additive tables:

| Table | Immutable content |
| --- | --- |
| `v3_director_schema` | Exact family version, contract and authenticated workspace identity |
| `v3_director_contexts` | Original source inputs, parent context/hash and supplying principal |
| `v3_director_jobs` | Original planning request, source-context hash and server-owned policy pins |
| `v3_director_intents` | Job/ordinal identity and exact `ModelRequest`, committed before calling the local source |
| `v3_director_responses` | Exact original response text/hash/size, or an explicit unknown-outcome record with no exception details |
| `v3_director_assessments` | Response-bound validation/rejection, committed before the next correction can begin |
| `v3_director_results` | Final director result and its source/claims/execution-compilation binding |

Each table rejects UPDATE and DELETE. Its INSERT collision guard also rejects replacement through every primary/unique identity and SQLite row identity. Normal first writes and explicit idempotent lookup remain supported. The service does not change global SQLite pragmas. It uses the existing workspace transaction/ownership and spending-contract checks without creating reservations or changing receipts.

The policy pins include prompt/response/compiler/registry versions, the complete server-selected offline capability data, resource limits and hashes of the director, manifest, execution and journal implementation files. This assumes the deployed package is an immutable application build. A changed policy produces `policy_hold`; previous records remain available as historical evidence, but they are not silently reinterpreted as a current validated result.

The optional internal `attempt_observer` hook in `plan_draft` exists to persist assessments before correction. Existing callers that omit it retain their previous behavior. Persistence failure stops the loop; it cannot cause the next correction callback to run without its predecessor's retained assessment.

| Failure point | Restart/retry behavior |
| --- | --- |
| Before intent commit | No callback has started; the same saved job can proceed |
| After intent commit, before a recorded response | State is `uncertain`; the original intent is retained and the callback cannot be invoked again |
| Callback raises an exception | A redacted unknown-outcome response is retained; no automatic correction or replacement callback follows |
| After response commit, before assessment | Explicit resume revalidates that exact received text without invoking its callback again |
| After assessment commit, before a correction | Original rejection remains available; the original bounded request may proceed to its next supplied response |
| After final assessment, before result commit | Resume reconstructs the same result from recorded evidence without repeating completed callbacks |
| After result commit, before acknowledgement | Exact replay reads and verifies the same result; no new callback or row is created |
| Another request observes an active unmatched intent | It receives uncertainty without cancelling the original in-flight callback; that original caller may still record its response |

There is no time-based expiration that makes an uncertain callback safe to repeat. There is no public endpoint for supplying a forged response receipt to clear uncertainty. A separately authorized new job is a new planning request; it does not rewrite the old one's outcome.

Read paths validate recorded hashes, identity relationships, response bindings and the completed assessment prefix. Publishing or returning a current terminal result re-runs deterministic validation exclusively against durable inputs and receipts and compares the complete result. A stored verdict or checksum by itself is insufficient. An incomplete prefix remains a prefix; reads never create an attempt, assessment or result.

## Execution binding and the #71 boundary

A valid draft is compiled with the same authenticated scope and server-owned offline profiles as the ordinary V3 preview route. The retained result binds the context revision/hash, factual intent, claim map/hash, exact execution document and compilation digest. A regression verifies that passing the saved manifest to the ordinary authenticated preview produces the same execution revision ID and digest.

That relationship is an evidence binding, not admission. The journal creates no run and consumes no worker-capacity or spending reservation. Its result explicitly states:

- `admitted: false`;
- `source_reviewed: false`;
- `complete_paid_feasibility: false`;
- `timing: "measured_media_resolution_required"`;
- zero provider requests and no production qualification.

The existing compiler checks offline graph structure. It does not establish measured speech fit, a complete paid quote or reviewed factual support. The measured-timing service in #84 and later trusted source review must create explicit, bound follow-on revisions; they must not infer approval from matching model-owned source IDs. This increment does not wire a source-context grant into ReviewService or silently remove its source-context holds.

## Resource and retention contract

The workspace retains at most 128 source contexts and 64 planning jobs. A context lineage is at most 32 revisions. Each job has at most three attempts; each callback corresponds to one supplied response in the original request. Contexts retain at most eight bounded excerpts with at most 65,536 combined text bytes. The whole input must fit the existing 262,144-byte request envelope; nesting is bounded. The existing 393,216-byte prompt and 262,144-byte response limits remain in force. An individual retained result must fit two MiB.

These are storage/resource ceilings, not creative targets. They do not imply a fixed number of scenes or shots. Reaching a retention ceiling preserves old history and returns an actionable refusal; an exact existing replay still works. No automatic history deletion, schema reset, pruning of unsuccessful attempts, local-storage billing claim or disk-quota policy is added.

## Threat and compatibility boundaries

| Boundary | Enforced behavior |
| --- | --- |
| Another account/workspace | Server authentication selects the store; context/job IDs from another scope are unavailable, including evidence reads and attempted context reuse |
| Untrusted brief, source or imported candidate | Strict bounded input, untrusted-data prompt placement, unchanged structural validator, no fetched URL, no callable/model selection |
| Claimed provider provenance | Rejected as an unsupported field; public source/provenance remain fixed offline/caller-supplied values |
| Lost acknowledgement or concurrent replay | Stable request digest and immutable intents/receipts; no new callback for known or uncertain prior intent |
| Routine SQL writers | Exact replacement guards plus UPDATE/DELETE guards retain audit identity; state derives from explicit ordinals, never mutable row ordering |
| Partial/altered schema | Fail closed before journal initialization/operations; no missing guard or partial family is silently recreated |
| Changed runtime policy | Historical evidence retained with a policy hold; no automatic new-policy execution or verdict reinterpretation |
| Fully compromised application/operator | This is not an operating-system sandbox or proof against an attacker who can replace the trusted application and database together; source review and paid authority remain separate anyway |

There is no automatic migration. Fresh journal initialization is allowed only when the whole journal family is absent; its seven tables and guards are created in one existing database transaction. Runtime validation includes all 37 persisted objects: seven tables, 21 immutability guards and nine automatic primary/unique indexes. Discovery includes both the journal name prefix and objects attached to a journal table, so an additional index or trigger with an unrelated name also holds access. The expected metadata comes from the fixed trusted DDL in an isolated in-memory database; it is never learned from the workspace being inspected. A partial, altered or unknown family is held without changing rows or schema. No user database was upgraded in this work.

**Host rollout compatibility is a separate reviewed release step.** The [standalone director-history allowance](director-history-deployment-contract.md) adds exact read-only recognition of this family and documents the pinned predecessor-reader tests. Older helpers still refuse the unknown family; merging application source does not install the revised helper or authorize rollback to an incompatible writer. The allowance establishes storage compatibility within its documented scope, not a complete container rollback or backup/restore rehearsal. Keep the new flag off in deployed configuration until the release gates have been reviewed for the candidate.

## Acceptance evidence and remaining work

The targeted tests use real temporary SQLite stores and authenticated WSGI calls. Sockets are denied. Disposable child processes exit at four ordinary journal commit boundaries, and reopened services verify persisted behavior. Concurrency tests prove that a second request does not call the same source or cancel the original. Existing director/API/route tests remain part of the focused gate.

The twelve existing hand-authored corpus cases also pass through this durable journal unchanged, retaining their distinct 2/4/5/7-shot structures, sources and corrections. This proves persistence and structural behavior; it does not transform those fixtures into model-generated evidence or replace the #74 actual-media benchmark.

```sh
PYTHONPATH=tests python -m unittest test_v3_director_journal test_v3_director test_v3_api test_v3_routes -v
```

Project dependencies are required. No new network dependency or external service is installed.

| #73 / #71 criterion | Credit from this increment | Still outstanding |
| --- | --- | --- |
| Durable authenticated request/source/attempt history | Exact immutable records, real route tests, idempotent replay | Product-facing director flow and complete operational retention/deletion policy |
| Bounded correction and original rejections | Assessments committed before correction; all original imported responses retained | Actual authorized model-response evidence and creative adherence review |
| Restart and uncertainty | Process-boundary and concurrent replay tests; no implicit retry | Live receipt/ledger/transport integration under separate authorization |
| Versioned source context and claims | Explicit supplying principal, fixed revisions/hashes, structural claim links | Verified source-review records, rights policy and factual acceptance authority |
| Trusted execution connection | Exact offline compiler revision/digest binding, matched against authenticated preview | Measured timing/edit lineage, full paid feasibility, exact quote and worker/ledger/adapter admission connection |
| Production readiness | Honest holds, default-off feature, separate host preflight requirement | Independent review, exact candidate CI, staging/operator evidence and owner production verification |

Keep the broad cards open. Source merge, an imported draft passing validation, or this offline test suite alone cannot establish production-grade generated video.


### Fresh offline-import executable corrections (#73)

Policy `offline-import-journal-2` applies the same whole-plan work and local
speech-input limits as local preview before accepting each imported candidate.
The service never rewrites the submitted plan. A correction is just the next
already-supplied offline response (maximum three total). Its prompt carries
the previous finding, exact path, corrective action, and bounded original.
The authenticated evidence view preserves the complete attempt sequence.
Without a feasible candidate the job stays rejected; no preview or spending
operation is created. Intentional edits the local renderer cannot express,
including unsorted placements or starting partway through narration, remain drafts with an
explicit preview hold. They are not rewritten to satisfy the synthetic adapter.

There is no database migration. A changed policy prevents new attempts or new
preview decisions for an old job. Saved outcomes, original inputs, response
and assessment records remain readable under their historical pins without
re-evaluation or redispatch. Already-admitted identities are not reinterpreted.
No imported response establishes paid feasibility, factual or creative approval,
new model generation, or authorization to run a provider.
