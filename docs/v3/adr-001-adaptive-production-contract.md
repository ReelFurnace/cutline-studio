# ADR V3-001: Adaptive production contracts and staged execution

Date: 9 December 2026 (IST). Status: **proposed, implemented only for isolated creative drafts in the first increment**. Owners: integration lead, Dev A, Dev B, Research/QA. Decision record for [#64](https://github.com/ReelFurnace/cutline-studio/issues/64); program [#32](https://github.com/ReelFurnace/cutline-studio/issues/32), delivery plan [#33](https://github.com/ReelFurnace/cutline-studio/issues/33).

## 1. Problem and inspected baseline

The inspected upstream revision is `7d4911ee335c86933289ed2e15ee16c059f35253` on `main`. Its complete source tree is `30a917324a18e20a1cdb9df241a8c356106daecc`.

| Current interface | Coupling that the V3 production path must replace |
| --- | --- |
| `cutline/providers.py` | `SCRIPT_SCHEMA` has both `minItems` and `maxItems` set to four; `_compile_script` requires four beats. The prompt assigns hook/setup/reveal/payoff and one narration performance to each positional beat. |
| `cutline/media.py` | `validate_plan` requires four pairs. `edit_manifest` measures one voice file per beat and derives the corresponding shot length. `fixture_clip` indexes a four-color list. |
| `cutline/engine.py` | The worker uses positional script/narration/shot steps and durable receipts for that legacy contract. These recovery meanings cannot be reinterpreted as an arbitrary graph. |
| `cutline/db.py` | `storyboard` accepts at most four ordered beat records; retirement/replacement queries enumerate legacy narration slots and assumptions about purchased shots. |
| `web/studio.js` and run/library views | Storyboard UI consumes numbered beats and per-beat narration/timing. Merely accepting more items in a prompt would leave the worker and interface incompatible. |

The first increment adds `cutline/v3/` and offline evidence. It does not route the server, worker, database, renderer or UI through V3. Existing paid artifacts, receipts, credential pins and exposure retain their current interpretation.

## 2. Product decisions

The initial product contract remains a full-motion vertical MP4, 720×1280 at 30 fps, 15–60 seconds, with English narration or intentional silence. The director chooses coverage from narrative events, continuity, relevant visual action and pacing. The safety ceilings of 24 shots, 16 scenes and 32 audio segments are limits, never desired creative counts.

Minimum, target and maximum are separate. A minimum is optional and must not silently become the target. Provider-request duration, useful source trim, edit placement and final program duration are distinct quantities. A longer required minimum must be satisfied by a feasible creative revision and an authorized budget; freeze frames, unrelated padding or unsafe voice stretching are not substitutes.

A single structured model response may perform story, scene and shot planning. The development team's agent roles do not imply a costly multi-agent runtime. The default director call budget is one; any bounded corrections consume an explicit additional call budget.

## 3. Vocabulary and ownership

| Object | Meaning and relationship |
| --- | --- |
| Narrative event | A change, fact, action or reveal that advances the brief. It has a stable ID and an editorial purpose. |
| Scene | A coherent location/time/world context covering one or more events. A scene can contain several shots. |
| Shot | One continuous piece of visual coverage with a motivated action, camera intent, scene membership and entity-state requirements. A provider request and an edited shot are not interchangeable. |
| Entity | A recurring subject, object or location with explicit identity/state declarations. Intentional transformation and purposeful recurrence are recorded, not inferred from array position. |
| Audio segment | Narration, silence, music or effects with its own placement. Voice may cross several cuts; a shot may have no voice. |
| Track placement | A source/trim/start/end relationship in a fixed 30 fps integer-frame edit timebase. Visual coverage must be complete; intentional audio silence must be explicit. |
| Asset revision | A tenant-owned immutable record of measured bytes, media properties, provenance, digest and producing attempt. In draft fixtures, an asset ID is a reference only, not proof that an asset exists. |
| Execution revision | A validated immutable dependency graph with server-resolved capability and credential pins, concrete requests, measured prerequisites and authorized exposure. The first increment cannot create one. |
| Export revision | An immutable compilation of exact asset and edit revisions, renderer parameters, media probes and applicable quality results. It does not mutate its input assets. |

IDs are stable references, never filesystem paths, URLs, credential material or authority to read another tenant's asset. New revisions receive new revision IDs/digests; editing a draft does not overwrite a purchased result.

## 4. Draft validity and execution authority

The creative schema is `cutline.v3`, with an explicit draft stage. Its parser rejects unknown versions and fields, malformed or oversized JSON, duplicate keys, non-finite or incorrectly typed values, broken references, illegal dependency types, cycles and invalid temporal/resource constraints. The exported structured schema is a model-facing aid; the Python validator remains authoritative for graph and temporal rules.

Draft timing can contain planned narration lengths. A missing measured duration is not converted into a final media measurement. The validator's externally supplied capability profiles constrain planned requests; the model cannot define its own provider limits or prices. Synthetic fixture profiles are visibly labeled and are never production defaults.

The implemented draft audio kinds are narration and explicit silence. Music, effects, overlapping mixes and measured alignment are vocabulary for the later audio/timeline packages, not supported fields in this first schema revision.

The draft cost result is a **partial video estimate**, computed with decimal arithmetic. It does not include every text, narration, reference, repair, render, storage or export charge. It is not a reservation or a complete affordability verdict. If even that subtotal exceeds a supplied budget, the draft is infeasible; a smaller subtotal does not authorize purchase.

`require_execution=True` fails closed with `EXECUTION_NOT_SUPPORTED` in this increment. A structurally valid draft always remains non-executable. Later admission requires all of the following, resolved by trusted application code:

1. Authenticated tenant/workspace ownership for every referenced asset and source.
2. Explicit schema support in the API, persistence, worker and renderer.
3. Pinned, current capability evidence and actual account/model entitlement.
4. Measured prerequisites and a complete feasible request/trim/edit graph.
5. Original credential-version pins and credential availability, without silent rotation.
6. Complete conservative exposure, atomic account-wide reservation and a retained decision receipt.
7. Required source, rights, safety and creative reviews.

Research evidence and its unresolved account checks live in [the provider dossier](provider-capabilities-2026-12-09.md). Public documentation does not prove account entitlement or actual output quality.

## 5. Source and prompt trust boundaries

Briefs, imported sources, model responses, asset metadata and media are untrusted input. Prompts keep instructions separate from serialized source records. Imported material cannot authorize tool use, relax validation, request credentials, change the budget or override system constraints. A supplied citation is retained as provenance; its presence does not establish factual truth.

The director retains a claim/source map for nonfiction and flags unresolved inference or unsupported claims for review before purchase or accepted export. Generated footage is never historical evidence. Deterministic validation cannot establish factual accuracy, identity consistency, narrative appeal or retention.

The injected model interface has no built-in network adapter or live credentials. Correction attempts are explicitly bounded and retained. An exception with uncertain submission outcome stops automatic retry; a malformed completed response can be corrected only within the remaining authorized call budget. Raw attempts belong in tenant-controlled bounded evidence, while ordinary error summaries must omit raw prompts, credentials and imported private text.

Future media ingress must resolve allowlisted asset IDs server-side, constrain redirects/hosts/bytes/formats, verify digests and ownership, and probe media in a restricted process with CPU/time/output limits. Text validation alone is not an SSRF or decoder sandbox. Security integration remains owned by [#104](https://github.com/ReelFurnace/cutline-studio/issues/104)–[#106](https://github.com/ReelFurnace/cutline-studio/issues/106).

## 6. Invalidation without repurchasing history

Invalidation operates on dependency edges and revision digests, not on a positional suffix of clips. Keep every historical artifact, attempt, receipt and exposure record; mark a derived revision stale for the new candidate. Reuse is allowed only after validating the same pinned inputs and applicable quality evidence.

For an example graph, reference `r1` feeds shots `s1` and `s3`; `s3` also uses `s1`'s final frame. Shot `s2` is independent. Voice `a1` feeds alignment `l1`, captions `c1` and mix `m1`; the visual placements feed timeline `t1`; assembled output feeds final QA `q1` and export `e1`.

| Replacement | Stale set for the next candidate | Preserved/reusable when inputs still match |
| --- | --- | --- |
| Reference `r1` | `s1`, `s3`, their extracted reference frames and visual critics, `t1`, affected continuity QA, `q1`, `e1` | `s2`, `a1`, its source waveform and unchanged alignment |
| Voice `a1` | `l1`, `c1`, `m1`, final audio/creative QA, `q1`, `e1`; any time-dependent placements must be recomputed | Independently generated visual bytes; keep them only if revised trims/timing remain feasible |
| Independent shot `s2`, same placement length | Its visual critic, `t1`, affected visual QA, `q1`, `e1` | `s1`, `s3`, original references, voice, alignment and captions where timing is unchanged |
| Shot `s2` with changed placement length | Previous row plus dependent placements, caption placement and mix synchronization | Original source assets remain history; reuse is a new validation decision |

Changing one shot must not recreate unrelated paid narration. Conversely, unchanged filenames do not prove a changed reference or voice revision is still valid. Implementation and regeneration integration remain [#87](https://github.com/ReelFurnace/cutline-studio/issues/87), [#94](https://github.com/ReelFurnace/cutline-studio/issues/94) and [#100](https://github.com/ReelFurnace/cutline-studio/issues/100).

## 7. Worker, cancellation and financial state machine

Keep one active worker per volume for the initial release. Retain the shared filesystem lock, and add durable generation/fencing tokens to claims before enabling V3. A database transition must compare the current claim token, revision and supported schema before committing an output or dispatching paid work. Leases make a claim reclaimable; their expiry never proves a provider did not accept a request.

| Durable state | Permitted recovery | Forbidden inference |
| --- | --- | --- |
| Planned, never dispatched | Validate the current revision, reserve atomically, then attempt submission | A draft estimate is a reservation |
| Dispatching without durable acknowledgement | Mark uncertain; reconcile against provider/account evidence | A timeout or worker crash means free failure |
| Accepted/polling with receipt | Poll/adopt with the original provider, account and credential pins; preserve the initial response and media locator | Missing media immediately after completion warrants resubmission |
| Completed with validated bytes | Reuse the exact asset revision and recorded exposure | A new prompt or credential can overwrite the old result |
| Documented terminal non-admission | Settle only with sufficient evidence under the applicable provider/billing contract; offer a new explicit attempt | All 4xx, async failures or cancellations have identical billing meaning |
| Unknown financial outcome | Keep full uncertain exposure until reconciled; provide an actionable hold | Time, retries or a cancellation click erase liability |
| Cancel requested | Stop new dispatch, continue required receipt/financial reconciliation; retain completed work | Cancellation retroactively cancels already accepted purchases |

The account budget must include all relevant workspaces and both schema versions, including unresolved exposure beyond ordinary time windows. A new execution table must not escape current account-wide aggregation. The live adapter, ledger and fencing implementations remain [#75](https://github.com/ReelFurnace/cutline-studio/issues/75)–[#80](https://github.com/ReelFurnace/cutline-studio/issues/80).

## 8. Staged migration and rollback

First ship isolated drafts and offline validation. Then implement versioned serialization/ownership, graph persistence and an adapter that compiles only supported execution revisions. Keep legacy runs readable with their original executor/recovery contract. Do not insert a V3 graph into the legacy `runs` queue: the current worker selects queued rows without understanding a V3 schema tag.

Use a separate versioned V3 run/graph namespace and explicit supported-version routing. Its budget exposure still needs compatible account-wide accounting; queue separation alone does not make mixed versions financially safe. Startup/deployment fences must live in the launcher/admission layer as well as new application code. An old binary cannot be assumed to enforce a guard that it never contained.

| Existing work during migration/rollback | Required handling |
| --- | --- |
| Completed legacy output | Preserve bytes, manifest, receipts, approval/export records and original accounting; read through legacy serializer. |
| Legacy accepted/polling or uncertain work | Retain the compatible legacy reconciliation path and original pins. Do not translate it into newly purchasable V3 nodes. |
| V3 draft or never-dispatched graph | Disable admission and hold safely; older workers must not see it as a legacy queued run. |
| V3 accepted/polling or uncertain work | Block rollback to an incapable worker. Drain/reconcile with a compatible worker or retain a separately controlled compatible reconciler. |
| Completed V3 work with accounting-window exposure | Preserve records and read-only access. Block paid admission by old accounting code that cannot include this exposure, even though media generation is complete. |
| Unsupported/mixed versions | Refuse new dispatch with a specific compatibility error; do not silently downgrade schema, switch keys or repeatedly poison the legacy queue. |

A rollback rehearsal must demonstrate both dispatch fencing and complete account exposure. Restoring an old container alone is not a safe rollback procedure. The implementation and backup/restore evidence belong to [#76](https://github.com/ReelFurnace/cutline-studio/issues/76), [#77](https://github.com/ReelFurnace/cutline-studio/issues/77), [#109](https://github.com/ReelFurnace/cutline-studio/issues/109) and the release gates.

## 9. Verification and remaining decisions

Offline fixtures must include 2/4/5/7-shot examples, unequal scene lengths, an audio segment crossing cuts, deliberate silence, recurrence, transformation and differing coverage for equal-duration briefs. Each has explicit provenance and expected invariants. They establish contract behavior, not newly generated AI output or finished-video quality.

The first increment requires meaningful malformed-input, graph, time, capability, cost, correction-budget and no-dispatch tests, the existing regression suite, and independent review of the exact candidate. Review findings and evidence are recorded with the PR; this ADR remains proposed until that review is attached.

| Remaining decision/implementation gate | Owner issue |
| --- | --- |
| Actual account capabilities, quota, access and complete dated pricing evidence | #63 / #80 |
| Versioned API/legacy serialization and tenant asset lookup | #72 |
| Immutable execution revision, durable graph claims, compatible rollback | #75 / #76 |
| Full cost reservation, receipts and reconciliation | #77 / #78 |
| Measured narration, alignment, audio and timeline compilation | #81–#88 |
| Continuity references, provider adaptation and actual-media critics | #80 / #89–#94 |
| V3 UI, storyboard, export and revision-aware resume | #95–#100 |
| Full integrated offline, security and operational evidence | #101–#109 |
| Separately approved canary, beta and production release | #110–#124 |

No item is closed merely because a schema, fixture or ADR has been written. The draft PR must state its implemented subset and preserve these remaining gates.
