# Independent review: Cutline V3 draft foundation

Date: 9 December 2026 (Asia/Calcutta). Reviewer role: independent senior code/security review.

## Verdict and exact scope

**Approve publication as a draft PR for the isolated offline foundation. No unresolved blocking findings remain within that scope.** This review does not approve merging, deployment, provider spending, or a production-quality video claim. The integration lead reports 229 tests passing on this exact candidate with Python 3.12.16 and pinned cryptography 51.0.1, six recovery checks passing, and syntax/diff checks passing. Hosted CI remains pending publication; Docker is unavailable locally.

Reviewed local candidate: `ff4c3454dcca0c1401ab13f3d5a8269065174696`.

Reviewed tree: `cb0569a8efeadea3f46ff78178e9ae3d554befbe`.

Actual upstream baseline: `7d4911ee335c86933289ed2e15ee16c059f35253`, source tree `30a917324a18e20a1cdb9df241a8c356106daecc`. Local worktree ancestry uses the documented source-snapshot commit `63545c123f22f7ad47e55e05da8444129053caa5`; it is not the upstream commit.

The candidate has 16 added files and no modifications to existing files relative to that snapshot. The working tree was clean at review. The new director, tests, corpus and preview bytes match the independently reviewed developer files. The manifest differs from the reviewed developer commit only by the reviewed recurrence fix and expanded unpriced-cost categories. The provider dossier matches the reviewed research files.

## Findings found and resolved

| Finding | Original failure and practical effect | Resolution verified on the exact candidate |
| --- | --- | --- |
| R1 — Decimal subtotal inherited caller context | In `manifest._estimate`, two 15-second clips at `Decimal('0.09')` should subtotal `2.700000`. A caller context with precision 2 and `ROUND_DOWN` returned `2.6`, incorrectly allowing a `2.65` draft ceiling. | Per-shot arithmetic and summation use an explicit Decimal context. The exact candidate rejects the ceiling with `2.700000` under both ordinary and altered contexts, including trapped `Inexact` and `Rounded`; returned results are identical. |
| R2 — Invalid Unicode broke bounded correction | `director._response` retained a lone-surrogate Python string, then the next `_request` raised an uncaught `UnicodeEncodeError` while constructing its correction prompt. | The original bounded response is retained privately, but invalid UTF-8 is omitted from the correction prompt with an explicit reason. Both a lone-surrogate string and invalid bytes now complete a second valid attempt without a crash or silent repair of the original. |
| R3 — Explicit required mode could be dropped | `plan_draft` checked whether required modes were available, but an all-text-to-video candidate was accepted even when the brief required reference-to-video and the supplied profile supported both. | Candidate validation now requires every explicitly requested mode to appear in motivated coverage. The original repro is rejected with `BRIEF_MODE_CHANGED`. |
| R4 — Declared recurrence depended on array order | QA found that reversing the shots or events array in the valid pendulum fixture, without changing IDs, references or timeline, incorrectly rejected the original as undeclared repetition. | `_validate_repeats` tracks undeclared originals separately from explicit repeat references. The exact candidate accepts all four shot/event order combinations and still rejects the same content when repetition declarations are removed. Target/reason and cycle validation remain intact. |

Additional corrections inspected: unhashable provenance values now produce `invalid_request` before a callback; arbitrary local CLI input is labeled `caller_supplied`; a test that reused an already-mutated brief now asserts the actual duration-policy error; and machine-readable missing-cost categories now name video inputs, provider text output, rendering, storage and export without asserting that each necessarily incurs a charge.

## Review and verification evidence

Reviewed the strict parser, schema, graph/reference semantics, duration and trim validation, capability boundary, partial Decimal estimate, director request/response and claims handling, bounded correction policy, public summaries, preview CLI, ADR and evidence documents.

Independently ran 32 focused manifest tests on the developer's fixed manifest and 26 focused director tests on the final developer files; both passed. After integration, reran the concrete R1–R4 reproductions against the exact candidate above, plus the closed execution boundary. All passed. No broad suite was redundantly rerun by this reviewer.

The manifest rejects malformed or oversized input, duplicate JSON keys, non-finite values, incorrect types, unsupported versions, invalid identifiers, wrong-kind or dangling references, cycles and invalid primary-track coverage. It preserves separate minimum/target/maximum semantics and independent audio placement. These are deterministic structural guarantees; they do not establish creative or media quality.

The director has no built-in provider adapter, credential lookup or network default. Calls occur only through an explicit caller-owned callback with bounded attempts. An uncertain callback exception stops correction. Imported source text remains data; ordinary director summaries omit raw prompts, source excerpts, claim statements and responses. Nonfiction remains held for source review.

There are no new imports or call-site changes in the legacy server, engine, provider adapters, database, renderer, web application or workflows. `require_execution=True` fails closed, and every director outcome retains `dispatch_authorized=False`. The partial quote cannot reserve money or authorize a purchase.

The research JSON's canonical digest and three baseline file inventory hashes were independently verified. Source-label and scope consistency were reviewed; this reviewer did not independently retrieve the public provider documentation again. The dossier explicitly leaves account entitlement, several billing details and paid validation unresolved.

## Remaining production gates

This is partial delivery for #64/#71/#73/#74, with related research and architecture disposition. Broad issue closure is not justified. Trusted execution revisions, tenant-owned asset resolution, measured media, credential pins, complete exposure/reservation, durable graph execution, migrations and rollback fencing, live adapters, rendering and product UI remain downstream work.

The corpus is visibly hand-authored offline evidence. Its 12 cases cover two examples in each requested group and include 2/4/5/7-shot structures, independent narration, deliberate silence, recurrence and transformation. It does not prove that a live model follows the prompt, that source claims are true, or that rendered videos have convincing motion, identity, voice, captions or pacing. QA's independent fixture review should accompany this report.

The integration lead must attach the full regression suite and recovery evidence separately; the figures above are attributed to that run rather than a duplicate independent full-suite run. Local Docker unavailability is not a passing Docker result. Provider/account checks, separately authorized live validation, actual-media review and production-release gates remain open.

No provider call, GitHub mutation, deployment or production change was performed by this reviewer.

## Publication note

This is the review-time snapshot of the code candidate. The final publication adds review documents and a navigation correction only; it does not alter the reviewed code, tests or corpus. The [verification record](verification-2026-12-09.md) is the consolidated evidence index. Permanent regression commands are documented in the [V3 overview](README.md).
