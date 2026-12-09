# Additive lineage host preflight candidate (#76)

Base: development c78acb668b79900b7265b76ea5d6f11102cf6a4e.
Status: clean-room, isolated, offline candidate; NOT merge/deploy approval.
The prior unpublished #76 work could not be recovered. This bounded candidate
does not replace or claim to reconstruct its outside-volume execution protocol.

## Scope
Only deploy/node404/deploy-cutline changes application behavior. Its independent
read-only schema gate recognizes the exact inert 22-object lineage family when
complete spend, graph, director and timing prerequisites are present.
It validates exact workspace metadata and relational director/job/result,
admission/run/revision, timing/parent/root ownership; rejects conflicting origins,
cycles, missing roots and ancestry deeper than eight measured edits.

No JSON payload is deserialized by the host. Service-level document hashes,
canonical execution scope, policy eligibility, source truth and source artifact
verification remain application checks. Host acceptance is neither permission
to admit a stale plan nor semantic approval of its contents. The relational
depth fixture intentionally uses non-authoritative placeholder documents, while
separate actual application/media fixtures establish normal real admission.

The existing queue, provider receipt, budget-contract, asset-history, paid-off,
image validation, same-image and fallback switch code is unchanged.
AST regression pins deploy/switch/assert_gate_image/write_override to the exact
predecessor fixture. Prior schema fingerprints remain unchanged.

## Exact schema encoding
Host row-list SHA-256:
8a010fa7c189d7c179c7e0fb294b8d4973f75a4dcf4670d53cc9dc7632b46ba6
This is sorted [name,type,tbl_name,normalized SQL] compact JSON.
The published review's sorted-mapping encoding for identical schema objects is
b3b4447bc5ea3b2d4622cb10024fc965ff1f8952e64c4e0410da3e1a78c3ad4c.
Both are asserted explicitly; the literals are not interchangeable.

Original host fixture SHA-256:
8c9bc3b8f116ffa02d4ddb7d7066a32948790c549fd7355d4bdda58ccdafdd9d.
It is the exact published source, not reconstructed by deleting new code.

## Executed verification (9 December 2026)
Run from the isolated source snapshot with PYTHONPATH=.:tests and
PYTHONDONTWRITEBYTECODE=1.

1. Broad gate: 89 tests PASS in 87.304s:
   python -m unittest test_release_lineage_history
     test_release_lineage_76_reproduction test_release_deploy
     test_release_asset_history test_release_review_history
     test_release_director_history test_release_timing_history
     test_release_timing_history_review -v
   Log: lineage-validation.log. This includes four imported existing lineage
   media tests, not 89 distinct newly authored tests.
2. Final focused gate: 19 tests PASS in 31.777s:
   python -m unittest test_release_lineage_history.LineageHostTests
     test_release_lineage_history.LineageHostMediaTests
     test_release_lineage_76_reproduction -v
   Log: lineage-focused-final.log. After the broad gate, only test assertions
   were strengthened to pin predecessor bytes and use a valid wrong root.
3. Existing stale-policy/expiry admission regression: 1 test PASS in 0.400s:
   python -m unittest
     test_v3_director_execution.DirectorExecutionTests.test_expiry_and_policy_hold_block_new_admission_but_not_historical_identity -v

Covered: empty/unadmitted/stale histories; admitted queue still held; cancelled
root readable; actual populated source root and measured timing child exported
using local FFmpeg; copied restored store accepted with unchanged DB bytes;
original helper refuses lineage; missing/altered guards, extra index/view/column,
uppercase orphan objects, incomplete family/prerequisites, wrong version/scope,
large metadata, missing owner/revision, valid wrong root, parent mismatch, cycle,
eight-vs-nine depth; original legacy unknown operation and V3 receipt retained
and held. Application-import and host-action traps protect host assertions.
All fixtures are disposable. No providers, production data, actual Docker/host
launch, database migration, remote write, push, merge or deployment occurred.

The first candidate test run had fixture defects (unclosed SQLite writer
connections produced delayed WAL checkpoints; one nonexistent fixture import).
Those test-only defects were corrected before the passing gates.

## Remaining release blockers / deliberately unproven
- Full repository suite and exact CI/image gates were not run.
- Independent review of this candidate remains required.
- No new execution-V2 capability, epoch, admission handshake or protocol was
  implemented. This patch must not qualify the unpublished #84 V2 renderer.
- No proof that incompatible incoming/fallback/same-image readers refuse before
  opening V2 state; no protected outside-volume execution epoch.
- Copied inert history restoration is tested, but restore to a snapshot before
  external provider acceptance with independently retained receipt authority is
  NOT established by this work.
- Existing image switch behavior is regression tested, not a proof that every
  historical image safely understands newly populated lineage history.
- No actual deployment rollback/host rehearsal or production test.
- Current metadata-only host policy deliberately does not verify all JSON
  contents; each service must still fail closed on invalid/stale saved content.

Keep #76 and the overall staging/release gate open. This candidate can be
reviewed as lineage schema-readiness only. Do not promote based solely on the
passing tests documented here.
