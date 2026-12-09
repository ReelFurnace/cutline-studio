# Independent review: V3 supervisor and quality report contract

Date: 9 December 2026 (Asia/Kolkata).

## Verdict and exact scope

**No unresolved blocking code finding was confirmed in either of the two scoped development increments below.** This is an independent code and offline boundary review, not evidence of human creative acceptance, paid provider qualification, deployment readiness or complete issue closure.

1. **Supervisor integration:** local candidate `e9aaef5` in the detached `cutline-supervisor-review` worktree. Reviewed `worker_supervisor.py`, legacy dispatch guards in `engine.py`, V3 guard propagation in `worker.py`/`integration.py`, the server entry point, admission authority integration and the corresponding production-loop tests. This extends the execution and media/HTTP review reports already retained by the integrator.
2. **PR #127 quality contract:** published head `3065cb022383d807daa416521628adf8cbf6a314`; local review snapshot `3800168ca2b2b863a885af2cc4fec9beded754c2` in `quality-contract`. The integrator verified the three fetched file blob identities against the remote candidate. Reviewed all of `cutline/v3/quality_report.py`, `tests/test_v3_quality_report.py` and `docs/v3/quality-report-contract.md`. Local ancestry differs from GitHub; the reviewed scope is those exact file contents.

No product source was edited by this reviewer. No remote write, external model request or paid call was made.

## Supervisor assessment

The production server constructs `Supervisor` with the composite legacy/V3 factory. Each workspace worker forwards the global dispatch guard to both engines; a V3 guard failure propagates as `AuthorityUnavailable` and is not converted to a local processing hold. Legacy provider submissions check the guard immediately before durable dispatch. Workspace database/open/claim errors remain local, while lost global worker/admission authority stops the supervisor before another new dispatch.

The worker lock checks regular-file type and inode identity. The shared admission authority preserves queued, running and unresolved accepted/uncertain work, and rejects unsupported or untracked queues instead of inventing capacity. The supervisor checks capacity before work and synchronizes it afterward. Workspace errors persist bounded backoff and safe reason codes, remove the failing cached worker, and allow healthy workspaces to progress. Recovery of an accepted operation preserves its original receipt; it does not become permission to submit it again.

**Independent execution at `e9aaef5`: 10 focused tests passed in 3.715 seconds.** Nine exercise the actual `Supervisor.serve` loop: database open/read/claim injection, retained accepted-receipt recovery, persisted backoff across restart, bounded delay under a locked workspace, global authority loss, lock inode replacement, overlapping workers and untracked post-migration work. The tenth checks that the composite V3 worker propagates a global guard failure before its handler executes and retains active capacity.

One initial test command named the V3 test class incorrectly; the corrected command above ran all ten tests successfully. That invocation error was not a product failure.

### Remaining scheduling limitation

Legacy `Engine.tick` still executes a complete run and may poll one accepted provider operation for up to ten minutes before returning. Rotating workspace order therefore establishes fair **selection between ticks**, not a latency bound while a healthy but slow legacy tick is polling. This is pre-existing behavior rather than a regression introduced by the supervisor. It does not invalidate the verified isolation of database/open/claim failures. Keep this limitation explicit; provider-poll yielding and a fairness/latency regression belong in the next scheduling increment before claiming production-wide fairness.

V3 currently runs offline handlers. A future paid adapter must keep a guard at its actual external dispatch boundary, not assume that a check before a long handler is sufficient for all of that handler's future operations.

## Quality contract assessment

The validator separates trusted review authority from the untrusted report. Applicability, reviewer type, immutable artifact/manifest identity, measured duration, the source-claim map and authorized evidence come from `ReviewContext`. The JSON report cannot introduce a human identity, alter applicability, register evidence or supply a new release authority.

Input is bounded to 32 KiB and strict UTF-8. Duplicate keys, unexpected fields, nonfinite/float numbers, duplicate dimensions/evidence, invalid scores, boolean scores, missing reasons and unsupported/stale identities remain inconclusive. Every applicable dimension must pass at at least 4/5; aggregation never averages away a failure. Technical pass cannot make a creative failure acceptable. A purported automated pass remains inconclusive, while an automated failure can hold the export.

A human pass requires selected full-length playback evidence. Applicable audio and caption dimensions also require their corresponding full-length records. A single sparse temporal segment is insufficient. Quiet shots and intentional silence remain possible because the rule checks the requested intent and required review rather than imposing a minimum motion score. Source-review contradictions are taken from the full trusted registry even when the untrusted report omits their IDs. Positive factual support requires cited positive evidence for each material claim and an explicitly complete source map; another inconclusive source record prevents that claim's pass.

**Independent execution:** all 16 existing quality contract tests passed in 0.008 seconds. An additional ad hoc boundary probe performed 44 checks: 41 wrong-type/invalid dimension-field mutations, an omitted but trusted inconclusive source review, exact 4/5 acceptance and rejection of a lowered 3/5 pass. All behaved as specified. An initial probe incorrectly classified the permitted one-character reason `x` as invalid; this was corrected because the contract requires a nonempty bounded reason, not a semantic reason-length threshold.

## Integration obligations; not findings against this isolated contract

The code deliberately does not decode media, establish factual truth, persist a human viewing session or prove that someone watched the frames. `Evidence` contains the artifact digest but does not independently authenticate the tenant, manifest digest, rubric or reviewer/session. The trusted service must resolve and bind those immutable records before constructing `ReviewContext`, as the documentation requires. An API must never deserialize an untrusted request directly into this trusted context. Reusing a playback record across a changed plan or another reviewer without that service binding would invalidate the intended trust boundary.

The report's `quality_accepted` result is evidence for a later gate, not production release permission. Actual evidence navigation, review/session persistence, timestamps, real defect fixtures, suitable temporal sampling and calibration remain unimplemented here. The synthetic test evidence objects are not observations of actual footage. Issue #92 must remain open after this partial increment; #87/#91/#48/#94 integration and separately approved provider-quality evaluation remain required.

A malformed or absent report returns an overall inconclusive result even if the context already contains a known source contradiction. It still cannot be accepted. A future persisted review UI should retain and display that known contradictory source finding independently, so an assessor outage cannot hide useful existing evidence. This is a presentation/integration obligation, not a false-pass path in the current module.

## Recommended merge condition

The reviewed source can proceed as a development increment once the integrator confirms the current head still matches, the combined suite and required hosted CI pass, and no later edits bypass these boundaries. Supervisor source review does not certify the combined runtime suite. PR #127's contract can be integrated independently; it must not be described as a completed media-quality system or used to close #92.
