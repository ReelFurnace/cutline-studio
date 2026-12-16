# #90: offline conditioning lineage and repair impact

`ContinuityRepairService` is a scoped service over the existing continuity
binding, asset history and execution store. It has no HTTP route, provider
transport, price authority, spending, admission, or deployment capability.
Its lineage and impact records have their own bounded reader and writer;
existing immutable binder source and schemas are unchanged.

1. To reference an earlier locally rendered shot, capture its exact decoded
   frame. The service requires the original completed same-scope producer
   attempt (not an imported asset attached to a different run). The new
   private PNG pins the source asset revision/hash, originating execution and
   request, attempt, frame index, and exact rational source timestamp. Hash
   the bytes copied into private scratch before passing them to a decoder.
   Extraction neither approves the image nor implies rights.
2. Create or refresh explicit human reference approvals through
   `ContinuityService`, then bind a new plan. Ordinary imported images have no
   shot parent. Use the authenticated service to register continuation from
   the exact earlier saved binding and its verified run to an exact target
   binding. A derived frame can form a same-edit conditioning edge only if
   it is selected, from that exact predecessor run/execution, and the
   consumer explicitly depends on that shot. Adjacency, matching shot
   names (even in a byte-identical manifest from another run), and bare
   non-conditioning dependencies do not create lineage.
3. Save impact between two exact saved bindings. Audit the ordered
   reference/approval pins and earlier-frame lineage per shot. A changed
   request, reference, or effective entity context marks the direct
   consumer and its transitive conditioned descendants for reassessment.
   Removed shots can stale the prior review/export but cannot be repurchased.
   Unchanged shots are only candidates: the existing paid-custody verifier
   still owns purchase reuse. A changed timeline or audio plan also stales the
   prior export. No past approval, asset, attempt, receipt or export is
   rewritten, released or deleted.
4. For a subsequent proposal, validate the stored digest and the current
   server-selected binding and lineage record under the same review lock; verify
   live review authority for the proposed binding before returning a report.
   Changed candidate, new rights decisions, missing source proofs and
   incompatible records cannot be treated as the same repair set. Historical
   context is not an active approval. Reports explicitly have no price
   ceiling or dispatch authority; #93 should consume this exact repair set
   together with appropriately qualified costing, paid custody and consent
   rather than building a different heuristic. Actual reference-conditioned
   generation and pricing are deferred per #113/#114.

## Hosted regression

`tests/test_v3_continuity_repair.py` exercises saved and replaced reference
bindings on a five-shot story, two transitive descendants (and two
unaffected shots), exact extraction via real offline FFmpeg workers,
historical export retrieval, concurrent lock/failed publication, unknown
and cross-workspace revisions, a cycle, and stale proposed-plan and approval
holds. The source export is synthetic. The proposed conditioning graph is
offline planning evidence, not proof that an installed provider kept
subject identity; #91 and #115 retain those separate assessments.
