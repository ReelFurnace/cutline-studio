# V3 architecture acceptance: bounded offline execution

Date: 9 December 2026 (Asia/Kolkata). Decision owner: integration lead under the
user's delegated product and architecture authority. Implementation owners remain
the roles and task cards linked below. Status: **design accepted for offline
development; independent review of this acceptance record pending**.

This records the decision required by [#64](https://github.com/ReelFurnace/cutline-studio/issues/64)
and updates [ADR V3-001](adr-001-adaptive-production-contract.md). It accepts the
architecture that separates adaptive creative planning, execution authority,
measured media and review. It does not certify provider access, authorize a paid
call or declare the product production-ready. No further owner confirmation is
needed to accept this bounded design. Reviewed development/staging branch
promotion remains within the user's existing instructions; production promotion
still requires their verification and the concrete release gates below.

## 1. Source and decision scope

The current decision was reconciled against this development snapshot:

| Identity | Value |
| --- | --- |
| Merged development commit | [`f180de557d9eb28d7fe64a5864e04e4175a9474d`](https://github.com/ReelFurnace/cutline-studio/commit/f180de557d9eb28d7fe64a5864e04e4175a9474d) |
| Equivalent local integration commit | `d93404520b5e5aa27501628150e8449320b29911` |
| Source tree before this documentation increment | `57c94a07f97a38f65c780acf9031dd2a659cd0b2` |
| Earlier inspected snapshot | Development `d80972b26dad27568b7b0ba9012ab1845724e446`; local `5baa69556ae35e3872ee46d7c12bd9fb14ee45bd`; tree `857456c0e1f367c6d0bbd542ed13e0ca249b6588` |

The earlier snapshot included runtime/media/recovery, disabled provider libraries
and calibration accounting. The current snapshot also includes the legacy PR
disposition and the reviewed durable quality service with its read-only deployment
allowance. It is a source snapshot, not evidence that any environment is running
these changes. Subsequent merges must retain their own exact source and CI evidence.

The following separation is part of the decision:

| Boundary | Merged behavior in this snapshot | Limit retained by this decision |
| --- | --- | --- |
| Creative intent | Strict `cutline.v3` drafts; events, scenes, shots, entities, independent narration/silence; versioned director callback | A validated draft cannot authorize execution or purchase; the callback is not an integrated paid planner |
| Offline execution | `cutline.execution.v1`, `offline-compiler-1`, immutable canonical intent and named dependency nodes | Only server-owned offline capabilities are executable; reference conditioning is rejected |
| Application authority | Authenticated, scoped `/api/v3/*`, saved previews, exact idempotency, shared capacity and separate V3 queue | The adaptive Create/storyboard experience is incomplete; public request fields cannot grant scope, credentials, measurements or a live mode |
| Financial authority | Complete quote/ledger contracts, integer microdollars, shared legacy/V3 exposure, schema/writer fences | The public draft quote remains partial; a complete live tariff and joined dispatch authority are not qualified |
| Media | Local moving calibration patterns, Flite speech, measured independent tracks, bounded rendering, full decode and technical report | Synthetic source material, hard cuts and utterance-level captions; no AI quality, natural provider voice or word alignment claim |
| Provider recovery | Fixture-only adapter journal; legacy cooperative polling with atomic receipt/initial-response capture | Original pins and uncertain exposure remain binding; no live V3 worker integration or automatic resubmission |
| HTTPS transport | Default-disabled library with exact permits, route restrictions, TLS verification and bounded response handling | No built-in live permit issuer or worker path; strict killable DNS/header/overall time limit remains unqualified |
| Quality history | Rubric plus authenticated immutable sessions/evidence/decisions; stale binding checks and recomputed retained verdicts | Self-attestation is not proof of human viewing; factual context is unknown, overall acceptance remains held and production flags stay false |
| Calibration | Accounting over a predeclared attempt inventory, pinned identities and explicit uncertainty/exclusions | Caller-trusted reviewer inputs do not identify distinct humans or establish actual critic quality |

Relevant source: [manifest](../../cutline/v3/manifest.py),
[director](../../cutline/v3/director.py), [compiler](../../cutline/v3/execution.py),
[API](../../cutline/v3/api.py), [registry](../../cutline/v3/registry.py),
[costing](../../cutline/v3/costing.py), [worker](../../cutline/v3/worker.py),
[review service](../../cutline/v3/review_service.py) and
[calibration](../../cutline/v3/calibration.py).

Entity/reference planning and its corrected asset-history reader/guard are separate
candidates (`48955ae` followed by `12990be7`), as is the asset-aware host protocol
candidate `811772c`. Their existence is evidence of ongoing work, not merged
behavior in this snapshot. The candidate adaptive UI is also unmerged. None is
treated here as deployed, production-qualified or independently approved by this
document's author.

## 2. Accepted architecture and invariants

### A. Coverage follows the story; audio has its own timeline

Accept the ADR's vocabulary and stable scoped identifiers. Keep narrative events,
scene context, shot coverage, entity state, source assets and edit placements as
different objects. An entity may return after unrelated shots; an intentional
transformation is explicit state, not a continuity failure by definition.

The initial product envelope is English, portrait 720×1280 at 30 fps, 15–60 seconds,
with narration or deliberate silence. Optional minimum, preferred target and hard
maximum are separate. The 24-shot, 16-scene and 32-audio ceilings bound resources;
they do not choose a story's shot count. A 30-second story can use two, four, five
or seven shots. A longer cut may need longer motivated coverage rather than more
scenes. The four-slot legacy executor remains a separate compatibility path.

Narration is a natural utterance that may cross cuts. Preserve the raw waveform,
measure its actual sample window, then compile feasible trims and placements.
If the speech does not fit, the plan needs a reviewed revision or a clear hold;
the renderer must not silently cut words, stretch voice, freeze video or add
unrelated padding. Explicit silence remains intentional even when source video
contains audio. Future music, effects, overlapping speech and native audio need
their own supported contracts and rights evidence before admission.

This is a data-model and execution decision, not a claim that the current
hand-authored corpus demonstrates good storytelling or provider continuity.
Implementation/quality owners: [#71](https://github.com/ReelFurnace/cutline-studio/issues/71),
[#73](https://github.com/ReelFurnace/cutline-studio/issues/73),
[#74](https://github.com/ReelFurnace/cutline-studio/issues/74),
[#81–#84](https://github.com/ReelFurnace/cutline-studio/issues/81),
[#89–#94](https://github.com/ReelFurnace/cutline-studio/issues/89).

### B. Separate proposed content from executable and financial authority

Accept three distinct checks: creative validity, trusted execution compilation
and authorization of an exact purchase. `require_execution=True` at the draft
validator still returns `EXECUTION_NOT_SUPPORTED`. The separate compiler accepts
explicit offline mode and emits a graph whose `provider_dispatch_authorized` and
`production_qualified` values are always false. A caller cannot turn those flags
on by including them in JSON or by presenting a draft digest.

The compiled revision binds trusted account/workspace, schema, compiler, limits,
capability revisions, canonical manifest and dependency requests. The worker
materializes completed ancestor asset revisions/hashes into an attempt request;
it does not mutate the admitted intent to insert measurements later. Resolved
asset IDs remain opaque client references. Owned bytes are measured by trusted
handlers and rechecked before reuse.

A future paid attempt must additionally bind the actual provider/model/mode and
request parameters, account entitlement, original credential version, current
priced capability evidence, all measured prerequisites, an exact complete quote
and its durable reservation/approval. A quote, reservation, API session or review
verdict alone cannot mint a provider-dispatch permit. Until this composition is
implemented and qualified, V3 live requests remain unsupported.

Preview, admission and retry identity must remain exact: replay the saved outcome
for the same scope/request digest; reject a changed request under the same ID.
A missing lookup or temporarily unavailable authority cannot be interpreted as a
terminal non-admission receipt. These rules cover paid operations as well as
zero-cost fixtures. Owners: [#72](https://github.com/ReelFurnace/cutline-studio/issues/72),
[#75](https://github.com/ReelFurnace/cutline-studio/issues/75),
[#77–#80](https://github.com/ReelFurnace/cutline-studio/issues/77).

### C. Revisions and actual dependency edges determine reuse

Accept append-only historical assets, receipts, approvals and revisions. Editing
a draft creates a new candidate; it never changes what an earlier purchase meant.
Invalidate only dependent derived revisions, then revalidate reusable sources
against the new exact inputs. The explicit reference, voice and independent-shot
invalidation sets are in [ADR §6](adr-001-adaptive-production-contract.md#6-invalidation-without-repurchasing-history).

The current compiler conservatively binds captions to the whole measured
timeline. Therefore even a same-length independent shot change invalidates the
old caption *binding*, although the resulting caption bytes may be identical and
reused after revalidation. Do not claim a narrower invalidation set than the
graph actually implements. A stale local derivative never implies permission to
repurchase unrelated voice or video.

Reference-conditioned generation, dependency-aware repair and revision-aware
UI recovery remain [#90](https://github.com/ReelFurnace/cutline-studio/issues/90),
[#93](https://github.com/ReelFurnace/cutline-studio/issues/93) and
[#100](https://github.com/ReelFurnace/cutline-studio/issues/100). Asset-history
collision guards, nonblocking bounded file reads and ancestry-based withdrawal
resolution remain unmerged corrections; ordinary API-only immutability is not
sufficient proof of the complete persistence contract.

### D. One worker fence, durable claims and conservative uncertainty

Accept one active supervisor per volume, with the root lock/identity and durable
admission authority checked before dispatch. Each V3 workspace has a local worker
lock and durable claim generation. Completion must match the current claim,
revision and supported contract. A stale claim cannot commit a new result. This
decision does not introduce a distributed worker pool or rely on lease expiry to
prove that a remote operation was never accepted.

Separate capacity from money. Retain occupied capacity for known unavailable
workspaces; hold new admission when the authority itself is unknown. Keep shared
account exposure across legacy and V3 runs, including accepted or uncertain
charges beyond ordinary reporting windows. Missing/corrupt/unsupported financial
history is a hold, not a reason to initialize a fresh empty ledger.

Preserve accepted receipts and initial responses before interpreting their media
fields. Cooperative legacy ticks perform one provider unit and yield; persisted
read counts, due time, deadlines, original pins and sticky holds survive restart.
Explicit Resume may reopen a bounded read window while retaining lifetime counts.
It cannot issue a replacement purchase. Local interrupted work can retry only
within its bounded local policy; a dispatching remote attempt becomes uncertain
and accepted work continues by its original receipt. Cancellation prevents new
dispatch and preserves completed bytes and obligations.

Remaining limits are explicit: synchronous legacy text/speech/render operations
still occupy their individual call; network libraries do not prove a hard
killable DNS deadline; the full legacy accepted-inline run path may still require
its original key. These are [#76](https://github.com/ReelFurnace/cutline-studio/issues/76),
[#78](https://github.com/ReelFurnace/cutline-studio/issues/78),
[#85](https://github.com/ReelFurnace/cutline-studio/issues/85),
[#88](https://github.com/ReelFurnace/cutline-studio/issues/88) and
[#102](https://github.com/ReelFurnace/cutline-studio/issues/102) gates, not a reason
to infer a safe resubmission. See [recovery contract](legacy-cooperative-provider-recovery.md),
[budget writer contract](budget-writer-contract.md) and
[HTTP limitations](provider-http-library-contract.md).

### E. Technical evidence, creative review and release approval stay distinct

Accept actual measured sources and full decoding as technical evidence. Current
FFmpeg subprocess limits cover arguments, elapsed/CPU time, memory, descriptors,
file output and captured output; they are not a complete hostile-decoder sandbox.
Frame variation does not prove natural motion, identity, factual truth or appeal.
Captions use measured utterance windows; word-level alignment and provider speech
are separate unqualified capabilities. See the [media contract](media-execution-contract.md).

Accept per-dimension pass/fail/inconclusive review, with explicit applicability,
at least 4/5 on every applicable dimension and no critical defect. Averaging must
not hide a failure. The merged service binds an authenticated account's explicit
self-attestation to an exact run, execution, manifest, render, timeline, captions,
technical report and source map. It cannot prove that the person watched the file,
identify distinct humans behind the shared owner account, or authorize production.

Saved decisions are re-derived from immutable requests and evidence; changing a
checksum cannot convert an inconsistent saved decision into approval. Current
binding checks prevent an earlier review from authorizing a new render. Unknown
factual intent and the missing trusted claim/source map keep factual support
applicable and inconclusive. Synthetic provenance remains visible. Those holds
mean the current service cannot produce overall quality acceptance even when
individual dimensions pass.

Calibration must keep all predeclared attempts, including missing, failed,
excluded and inconclusive cases, with exact assessor/rubric/artifact identities.
Independent human votes and actual playback require their own evidence. Owners:
[#87](https://github.com/ReelFurnace/cutline-studio/issues/87),
[#91–#94](https://github.com/ReelFurnace/cutline-studio/issues/91),
[#100](https://github.com/ReelFurnace/cutline-studio/issues/100). See
[review-service limits](durable-quality-review-service.md) and
[calibration accounting](calibration-accounting.md).

## 3. Initial threat model and privileged actions

These are architecture requirements, with current defenses and remaining checks
made explicit. [#104–#106](https://github.com/ReelFurnace/cutline-studio/issues/104)
own integrated security/rights verification.

| Boundary and failure to prevent | Required authority or validation | Current limit and destination |
| --- | --- | --- |
| Public client chooses another workspace or supplies a secret, path, price, capability or measurement | Existing authenticated session/catalog constructs `TrustedScope`; V3 requires exact workspace intent and origin rules; server resolves owned IDs | Integrated tenant, role and browser testing remains #104/#97; a trusted Python object is not a public credential |
| Imported source/model text overrides instructions or induces a purchase | Serialize untrusted source data separately; strict bounded parse/graph validation; trusted capability registry and exact financial decision | Source citations are provenance, not fact verification; durable factual intent/claim map remains #73/#92 |
| Retry reuses an ID for different work, or a lookup miss claims no purchase | Persist scope, digest and original terminal decision; same request replays, changed request conflicts; unknown authority holds | Complete joined live-admission/permit reconciliation remains #77/#78/#85 |
| Media/path/redirect escapes a workspace or exhausts resources | Opaque owned asset revisions, canonical private paths, digest/size verification, allowed network destinations and bounded decoders | No arbitrary URL/path upload route; asset nonblocking-reader correction is unmerged; killable transport and full ingestion hardening remain #88/#105 |
| Model/reviewer claims human approval or reuses another export's evidence | Server-created reviewer and artifact bindings, immutable attestations, exact rubric and current-hash checks | Shared-account identity is not independent human identity; playback UI, quorum/source evidence remain #92/#94/#100 |
| Legacy or mixed-version writer drops exposure, replaces history or resumes incompatible work | Purchase-boundary writer contract, stable compatible sibling snapshots, strict family/version checks; never auto-reset unknown data | Asset guard upgrade and host epoch are unmerged; complete migration/restore evidence remains #76/#109 |
| Operator deploys an incapable image or restores old data over a compatibility transition | Installed helper, incoming/fallback image capability, protected host epoch, queue/receipt/exposure holds and exact candidate audit | An arbitrary old helper cannot be retroactively fenced by new application code; host installation and rehearsal remain #107/#109 |
| An issue, test, model output or review verdict activates paid generation/production | Separate exact request/cost approval and exact release authority; default-disabled V3 live path | #113–#121 provide concrete approvals; development tests, budget ceilings and source merges provide none |

The database and filesystem are privileged server boundaries, not public SQL or
shell interfaces. Nevertheless, append-only claims must withstand ordinary
compatible writers and restored-history validation; relying only on a caller
being well behaved is insufficient. This decision does not claim tamper-proof
history against an administrator able to replace the application and every
artifact. Unknown schema or altered critical guards must hold without repair.

## 4. #63 dependency disposition and open decisions

The earlier “proposed” ADR left current provider facts unresolved. The architecture
decision is now explicit: **no live mode, account entitlement or complete tariff
is accepted by this ADR**. The executable registry is offline-only. Documented
planning profiles and the [public-source dossier](provider-capabilities-2026-12-09.md)
remain evidence proposals; they cannot activate provider dispatch. The following
unknowns have a responsible destination and a fail-closed behavior.

| Unresolved fact or capability | Responsible issue/role | Behavior until evidenced |
| --- | --- | --- |
| Exact model/endpoint lifecycle, account entitlement, region, quota and usable concurrency | [#63](https://github.com/ReelFurnace/cutline-studio/issues/63), Research/QA with redacted account evidence; [#80](https://github.com/ReelFurnace/cutline-studio/issues/80), provider owner | Exclude from executable live registry; no inference from configuration names or general documentation |
| Request durations, aspect ratios, reference semantics, first/last frame, extension/edit, seeds or native audio for the selected model/account | #63/#80 and [#88](https://github.com/ReelFurnace/cutline-studio/issues/88) | Unsupported or unknown mode errors; no joining unrelated products' feature lists into one adapter |
| Planning, speech, video, references and critics: price units, minimums, rounding, discounts and asynchronous failure/cancellation charges | #63, [#77](https://github.com/ReelFurnace/cutline-studio/issues/77), [#78](https://github.com/ReelFurnace/cutline-studio/issues/78), #80 | Missing complete tariff/units prevents paid admission; uncertain outcomes retain full reserved exposure until authoritative reconciliation |
| Chosen voice availability, natural delivery, exact audio timing and useful captions | #63 and [#81–#83](https://github.com/ReelFurnace/cutline-studio/issues/81) | Local synthetic voice only; no claim of provider speech quality or forced alignment |
| Exact durable permit issuance/consumption, original-key resolution, bounded process/network lifecycle and joined provider worker | [#80](https://github.com/ReelFurnace/cutline-studio/issues/80), [#85](https://github.com/ReelFurnace/cutline-studio/issues/85), #88, #104/#105 | Disabled transport library remains disconnected; no environment switch alone grants purchase authority |
| Reference rights, selective conditioning, transformation/withdrawal and reliable actual continuity | [#89](https://github.com/ReelFurnace/cutline-studio/issues/89), [#90](https://github.com/ReelFurnace/cutline-studio/issues/90), [#91](https://github.com/ReelFurnace/cutline-studio/issues/91), [#106](https://github.com/ReelFurnace/cutline-studio/issues/106) | Offline conditioning remains rejected; a planning binding is not generation or continuity acceptance |
| Factual-source intent, reviewer identity/navigation, actual-media critic calibration and repair consent | [#92](https://github.com/ReelFurnace/cutline-studio/issues/92), [#93](https://github.com/ReelFurnace/cutline-studio/issues/93), [#94](https://github.com/ReelFurnace/cutline-studio/issues/94), [#100](https://github.com/ReelFurnace/cutline-studio/issues/100) | Inconclusive review and no production promotion; no critic-driven automatic paid retry |
| Dynamic creation/revision/export UI and migration/operational readiness | [#95–#109](https://github.com/ReelFurnace/cutline-studio/issues/95), application/release owners | Retain legacy route, expose explicit unsupported/held states and use exact reviewed offline candidates only |

#63 remains open/blocked on its account and billing evidence. Its prerequisite
relationship to #64 is satisfied only as an architectural disposition of those
unknowns, not as completion of the research task. Public facts need fresh primary
sources when the live registry is built; no external claim was newly verified in
this documentation increment. No account login or key is needed for this decision.

## 5. Migration, compatibility and release gates

Accept separate legacy and V3 queues/executors with shared financial/capacity
authority. Never reinterpret a purchased legacy beat as a newly purchasable V3
node. [ADR §8](adr-001-adaptive-production-contract.md#8-staged-migration-and-rollback)
records completed, partial, accepted/polling, uncertain, never-dispatched and
unsupported-version behavior. Original bytes, receipts, keys' version pins and
liabilities survive migration, cancellation and rollback.

The merged budget fence and read-only review-history allowance are individual
compatibility defenses. They do not complete the asset-history transition or a
backup/restore rehearsal. A new application guard alone cannot constrain an old
installed host helper or a previously launched binary. The asset-host candidate
proposes an explicit helper protocol, image capability and host epoch that survives
data restore; it requires independent review and deliberate installation. Existing
asset graphs require an explicit inventory-pinned upgrade, never an automatic
unknown-schema rewrite. Owners: [#76](https://github.com/ReelFurnace/cutline-studio/issues/76),
[#107](https://github.com/ReelFurnace/cutline-studio/issues/107),
[#109](https://github.com/ReelFurnace/cutline-studio/issues/109).

The [release plan #33](https://github.com/ReelFurnace/cutline-studio/issues/33)
requires the following ordered evidence. A later gate cannot be inferred from
passing an earlier gate.

| Gate | Evidence needed before advancing | Destination and authority |
| --- | --- | --- |
| Architecture acceptance | Exact source/decision/example record, all unknowns explicitly owned and held, independent review/sign-off | #64; delegated architecture decision, no paid probe required |
| Reviewed offline candidate | Dynamic creation/recovery path, actual local export and immutable evidence, integrated security/fault/resource/migration checks, exact source CI and image prerequisites; unresolved criteria remain visible | #71–#109; reviewed increments may reach development/staging branches under existing user instructions |
| Live readiness before any paid request | Verified account/mode and complete tariff, original-pin reservation/permit path, receipt/reconciliation and transport limits, supported host/image/restore path, rights/source gates and observability | #63/#77/#78/#80/#85/#88/#104–#112; unsupported or missing evidence prevents activation |
| Smoke canary | Exact request matrix, at most three approved videos, full conservative exposure including prerequisite/critic/retry requests, expected receipts, abort conditions and retained failures | [#113](https://github.com/ReelFurnace/cutline-studio/issues/113) explicit owner decision, [#114](https://github.com/ReelFurnace/cutline-studio/issues/114) execution, [#115](https://github.com/ReelFurnace/cutline-studio/issues/115) independent full-evidence review |
| Beta | Approved cohort and predeclared cases, all attempts in the denominator, technical and creative results with uncertainty and defect resolution | [#116](https://github.com/ReelFurnace/cutline-studio/issues/116) authorization, [#117](https://github.com/ReelFurnace/cutline-studio/issues/117) evidence; planned targets are not measured outcomes |
| Production decision and rollout | Stabilized exact candidate, completed dossier, restore/rollback/stop conditions, user verification and explicit production decision, controlled rollout checkpoints | [#118](https://github.com/ReelFurnace/cutline-studio/issues/118), [#119](https://github.com/ReelFurnace/cutline-studio/issues/119), [#120](https://github.com/ReelFurnace/cutline-studio/issues/120), [#121](https://github.com/ReelFurnace/cutline-studio/issues/121) |
| Observation and handoff | Metrics, support/incident ownership, preservation of paid work, hypercare exit evidence and operating documentation | [#122](https://github.com/ReelFurnace/cutline-studio/issues/122), [#123](https://github.com/ReelFurnace/cutline-studio/issues/123), [#124](https://github.com/ReelFurnace/cutline-studio/issues/124) |

## 6. Concrete examples and observed contract evidence

The [twelve-case corpus](../../tests/fixtures/v3_director/corpus.json) contains
hand-authored stories and synthetic capability profiles. The examples below are
valid creative plans and compile to the real offline graph. Their labels do not
assert that generated imagery depicts their prompts; local execution produces
calibration footage. All listed timings are planned integer frames at 30 fps.

| Case | Shape | Architectural requirement it demonstrates |
| --- | --- | --- |
| `suspense_door_30` | 1 scene, 2 shots, 900 frames | A complete 30-second plan does not require four clips |
| `recurring_courier_30` | 3 scenes, 5 shots, 900 frames | Recurring subject across contexts, unequal coverage and an explicit parcel handoff |
| `recurring_glass_30` | 1 scene, 7 shots, 900 frames | More than five shots and an explicit entity transformation; the following shot inherits the new state |
| `science_prism_30` | 1 scene, 4 shots, 900 frames | One narration placement crosses cuts at frames 180, 420 and 630; explicit silence occupies frames 720–900 |
| `silent_window_15` / `silent_window_30` | 1 scene and 2 shots each, 450 / 900 frames | A duration change can alter pacing without increasing shot/scene count; no narration purchase is implied |

The corpus also contains seven-shot multi-scene, product and other documentary
examples. Independent source review and actual creative evaluation remain
required; structural validity cannot verify the nonfiction source material.

The [machine-readable record](evidence/architecture-contracts-2026-12-09.json)
retains fixture bytes' hash, exact baseline, capability/compiler versions,
per-case counts, changed entity states, narration/cut relationships, execution
digests and check summaries. Compilation, serialization roundtrip and explicit
live/draft-authority rejection were checked for all twelve cases with socket
creation forbidden. The corpus's director digest uses its own synthetic
`fixture-1` quote context; the executable check uses `offline-motion-1`. These
different validation contexts intentionally have different draft digests.

The architecture regression group exercises the real manifest/director,
execution/store/claim, costing, authenticated API, admission/recovery,
acceptance-journal and cooperative-polling modules. The refreshed group also
includes the merged review service, rubric, independent correction regressions
and read-only release allowance. Its exact summary is retained in the JSON
record. Review-service fixtures create and decode actual local media; their
playback declarations are simulated test attestations, not human viewing.
No provider/account request or paid generation occurred.

```sh
PYTHONPATH=tests python -m unittest \
  test_v3_manifest test_v3_director test_v3_runtime test_v3_costing \
  test_v3_api test_admission_recovery test_legacy_acceptance_capture \
  test_legacy_cooperative_polling test_v3_review_service \
  test_v3_quality_report test_v3_review_service_correction_review \
  test_release_review_history
```

Use repository requirements plus the documented FFmpeg/Flite prerequisites. This
targeted architecture check does not replace complete candidate CI, container
evidence or the other release tests. Earlier actual-media and fault review
records remain linked in [execution validation](execution-validation-2026-12-09.md),
[candidate evidence](candidate-evidence.md),
[legacy polling review](legacy-polling-correction-independent-review.md),
[quality-history correction review](durable-quality-service-correction-review.md)
and [review-host review](review-history-host-independent-review.md).

## 7. #64 acceptance and closure judgment

| #64 requirement | Evidence and disposition |
| --- | --- |
| Confirm all reviewed fixed-four interfaces against the branch | ADR §1 identifies current provider, media, engine, database and browser assumptions; the separate V3 graph does not reuse them |
| Freeze vocabulary, IDs and ownership | ADR §3 and this record §2A–B; trusted scope and canonical execution identities, separate source/edit/export revisions |
| Initial threat and privileged-action model | This record §3; current defenses and remaining #104–#106 integrated verification are explicit |
| Draft versus immutable execution/provider/credential/exposure boundary | ADR §4 and this record §2B; existing offline graph is accepted, future paid request pins and qualification remain mandatory |
| Exact reference/voice/independent-shot invalidation sets | ADR §6 and this record §2C; caption binding conservatively follows the actual timeline graph; historical purchases remain unchanged |
| Claims, fencing, cancellation, uncertainty and reconciliation | ADR §7 and this record §2D; single-worker policy, stale-claim refusal, durable receipts and conservative financial outcomes |
| Staged migration and rollback table | ADR §8 and this record §5; old executors, unsupported versions, accepted/uncertain and completed exposure all retain distinct handling |
| Valid 2/5/>5-shot plans, cross-cut narration, silence, multi-scene narrative and transformation | Corpus and this record §6; all twelve compile offline, serialize and reject live authority; no provider quality claim |
| Resolve architecture dependence on #63 without inventing capabilities | This record §4; all live capabilities/tariffs explicitly unsupported until their owned evidence is complete; #63 remains open |
| Link every open design/implementation decision and record reviewer sign-off | Ownership tables in ADR §9 and this record §4–5; **independent sign-off on the final document revision remains the sole pending architecture acceptance step** |

The proposed disposition is to close #64 after an independent reviewer accepts
the final documentation revision and the implementation/documentation PR plus
exact evidence and residual gates are linked on the issue/release tracker. This
does not require account access, paid canary generation or completion of the
linked implementation cards. It does require that any blocking architectural
review finding be resolved first. No issue or board state is changed by this
file, and an author's decision is not presented as independent review.

The independent review record must identify its exact reviewed revision, reviewer,
scope, evidence and findings, explicitly accepting or declining this bounded
decision. This file deliberately contains no fabricated reviewer sign-off.
