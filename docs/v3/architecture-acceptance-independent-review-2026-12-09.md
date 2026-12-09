# Independent acceptance review: V3 architecture

Date: 9 December 2026 (Asia/Kolkata). Reviewer: independent `provider_developer`
agent, separate from the documentation author. This is an architecture acceptance
review under the user's delegated design authority, not a human media review or
production approval.

## Decision

**Accept the bounded offline architecture decision for #64. No blocking finding
remains in the reviewed documentation increment.** The ADR, examples, initial
threat model, execution/financial boundaries, invalidation sets and migration
tables satisfy that card's design acceptance criteria. Closure may follow once
the exact deliverable and this independent sign-off are linked on the issue and
release tracker. No additional owner design approval or paid demonstration is
required by the current issue or existing authorization.

This acceptance does not complete #63, #80, an implementation card, browser
acceptance, actual creative quality, migration/restore qualification or a release
gate. The live registry and composed paid-dispatch path remain unsupported until
their separately owned evidence is complete. Production still requires the
user's verification and release decision.

## Exact reviewed source

| Item | Verified identity |
| --- | --- |
| Documentation candidate | `94ec10b419258ba90a40dbf51464fcb0c4d8a12c` |
| Documentation candidate tree | `8841d094a2b0849257762324a165af7e66d8bacc` |
| Parent application/documentation snapshot | `d93404520b5e5aa27501628150e8449320b29911` |
| Equivalent merged development commit | [`f180de557d9eb28d7fe64a5864e04e4175a9474d`](https://github.com/ReelFurnace/cutline-studio/commit/f180de557d9eb28d7fe64a5864e04e4175a9474d) |
| Parent and merged-development tree | `57c94a07f97a38f65c780acf9031dd2a659cd0b2` |

The reviewer fetched the live [#64 issue](https://github.com/ReelFurnace/cutline-studio/issues/64)
and comments through the read-only GitHub connection. Its current text explicitly
allows ADR and reviewed fixture evidence instead of a paid demonstration and
dispositions account facts as separate #63/#80 holds. GitHub's Git commit resource
independently confirmed the remote development tree above; the local parent has
the same tree. The candidate changes exactly six documentation/evidence files and
no executable source.

Review took place in a separate worktree. Neither the candidate source nor GitHub
issues/board were mutated. This commit adds only this review report.

## Acceptance mapping

| Live #64 criterion | Independent finding |
| --- | --- |
| Map reviewed fixed-four interfaces in provider, engine, media, database and browser | ADR §1 accurately identifies the legacy four-beat script/prompt, positional narration/shot recovery, four-entry serializer and per-beat storyboard. The new graph does not reinterpret that legacy purchased history. |
| Define narrative event, scene, shot, entity, audio segment, track, asset/execution/export revision and ownership | ADR §3 separates creative intent, source media and edit placement. Trusted account/workspace and opaque IDs match the actual compiler/API boundary. |
| Initial threat, tenant/credential, untrusted-media and privileged-action design | Acceptance record §3 identifies each authority and its current limitations. It explicitly retains security integration, hostile-media hardening and host compatibility work. |
| Draft versus immutable execution revision, capability, credential and authorized exposure | Actual draft validation rejects execution authority. `compile_execution` separately emits an immutable offline revision; the server uses its own offline registry. A future paid attempt must compose original provider/account/credential pins, measured prerequisites, complete pricing and reservation/permit authority. None of those live qualifications is invented. |
| Exact downstream invalidation while preserving history | ADR §6 gives reference, voice and independent-shot sets. The actual graph binds captions to the entire timeline, so even a same-length shot replacement invalidates the old caption binding; unchanged bytes may be reused only after revalidation. No stale derivative authorizes another source purchase. |
| Claims, fencing, cancellation, unknown outcomes, non-admission and manual reconciliation | ADR §7 and acceptance §2D preserve one supervisor per volume, current claim/revision checks, original receipts, bounded local recovery and conservative uncertain exposure. Lease expiry, timeout or cancellation cannot establish non-acceptance. |
| Staged migration and safe rollback | ADR §8 distinguishes completed, partial, accepted/polling, uncertain, never-dispatched and unsupported work, including completed media with accounting-window exposure. Incapable old workers/launchers must hold; no silent schema downgrade, credential change or financial reset is accepted. Full rehearsal remains separately owned. |
| Valid 2, 5 and more-than-5-shot examples | Exact fixture recomputation confirms 2/4/5/7-shot cases under the explicitly synthetic capability profile and real offline compiler. Resource ceilings do not become desired creative counts. |
| Cross-cut narration, silence, multi-scene narrative and identity transformation | Fixture rows and source agree: narration crosses named cut frames; silence is explicit; courier and other cases span scenes; the glass transformation is declared and retained into its following state. These are authored plans, not generated imagery or creative-quality evidence. |
| Open-decision owners and independent sign-off | ADR §9 and acceptance §§4–5 assign live account/pricing, provider, audio, continuity, UI, quality, security, operations and release decisions to existing cards. This report supplies independent acceptance of the exact candidate. |
| Closure evidence and tracker | Exact revision, evidence and remaining limits are available. The integration lead must link the deliverable/report and update the issue/release tracker; this reviewer made no remote change. |

## Source checks

The review read the actual manifest schema/validator, director fixture contract,
execution compiler, service-owned registry, API admission, worker/store claim and
materialized-request logic, account-wide exposure reader, legacy fixed-four
interfaces and reviewed quality service boundaries. The documentation correctly
distinguishes design requirements from implemented and qualified behavior.

In particular:

- The initial 720×1280/30 fps, 15–60 second envelope and 24-shot/16-scene/32-audio
  ceilings agree with the current contract. Optional minimum, preferred target
  and maximum are separate; a partial video subtotal cannot authorize purchase.
- `cutline.v3` remains creative intent. `cutline.execution.v1` and
  `offline-compiler-1` bind canonical intent, trusted scope, capability versions
  and node dependencies. Resolved ancestor revisions/hashes are bound in a
  separate concrete attempt request. Serialized offline flags cannot grant paid
  dispatch or production qualification.
- Shared capacity and shared financial exposure are different authorities.
  The account reader validates a compatible snapshot and retains reserved
  exposure beyond ordinary reporting windows. Missing authority is a hold.
- The current technical/quality pipeline does not prove factual truth or human
  viewing. Unknown source context, synthetic provenance and unavailable
  production promotion remain explicit holds.
- Unmerged entity/asset-history/host and UI candidates are identified as separate
  work, not claimed as behavior in tree `57c94a0`. Older checkpoints are clearly
  marked historical rather than silently rewritten as current evidence.

No new provider specification, entitlement, price or output-quality fact was
verified or accepted in this review. Those claims require their own current
primary/account evidence before live integration.

## Independent evidence consistency checks

The reviewer did not rerun the author's 203-test group. For this documentation-only
increment, the necessary additional checks were direct fixture/compiler
recomputation, source/authority inspection, test inventory, log integrity and
link resolution.

| Check independently performed | Result |
| --- | --- |
| Corpus bytes against recorded SHA-256 | Exact match: `2872fc4551e06734839894f4efb740ee4d5761256b3194e7a01e7e6b7e0df488` |
| All recorded per-case fields | All 12 match, including counts, both draft digests, execution digests, node kinds, narration/cut crossings, silence and declared state changes |
| Execution serialization roundtrip | 12/12 exact |
| Live-mode rejection | 12/12 rejected with `LIVE_EXECUTION_DISABLED` |
| Draft execution-authority rejection | 12/12 rejected with `EXECUTION_NOT_SUPPORTED` |
| Provider/network activity during those checks | Socket creation denied; zero attempts |
| Actual dependency closure | Video/audio source changes reach timeline, render, captions and verification as documented |
| Declared test-module inventory | Loads 203 test cases, matching the recorded count |
| Saved author's test log | SHA-256 `644f79d226e29cd34763e10b0478719a60cd7a37e67e383529598c630de7a9e1` matches; retained summary is 203 passed in 86.250 seconds |
| Relative documentation/source/evidence links | All 45 resolve |
| Relative section anchors | Both resolve |
| Parent tree versus GitHub merged tree | Exact match |

The saved log was read from
`/workspace/scratch/29c524217619/architecture-current-acceptance-tests.log`; the
repository evidence records its digest and the complete repeatable unittest
command. The result remains the author's retained run, independently checked for
consistency, not a second test execution by this reviewer.

For fixture recomputation, the reviewer used each corpus candidate with the
existing synthetic director profile and the server's `offline_profiles()` under
`TrustedScope("architecture_fixture", "default")`, compared every JSON case
record, roundtripped `ExecutionRevision`, and explicitly tried both forbidden
authority paths with socket creation denied. The two different draft digests are
expected because the director fixture and offline compiler have different
capability/quote contexts.

These graph checks use planned durations. They do not show that all twelve cases
render with measured narration, that an AI provider depicts the written events,
or that a human finds the output production quality. Speech fitting, measured
timing, natural voice, alignment and creative calibration retain their own
acceptance work.

## Closure wording and preserved limits

An accurate closure record can state:

> Accepted the bounded offline V3 architecture in documentation candidate
> `94ec10b419258ba90a40dbf51464fcb0c4d8a12c`, independently reviewed in the linked
> acceptance report. The reviewed ADR defines variable story coverage,
> independent audio, trusted immutable execution and financial boundaries,
> downstream invalidation, uncertainty recovery and staged migration/rollback.
> All twelve authored examples recompute under the offline contract, including
> 2/5/>5 shots, narration across cuts, silence, multiple scenes and transformation.
> Account entitlement, complete tariffs and live modes remain unaccepted under
> #63/#80. No implementation, browser, media-quality, restore or production-release
> acceptance is closed by this design decision.

Keep #63 blocked on its actual account/billing evidence and all relevant
implementation/quality/release cards open according to their own acceptance.
Closing #64 requires publication/linking of this concrete sign-off and a tracker
update, not another permission request for an already delegated design decision.
