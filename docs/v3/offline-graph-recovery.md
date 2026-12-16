# S1 #75: offline worker recovery

Scope: one worker per workspace volume, synthetic transport only. This does not
qualify a live provider, change the supported compiler/reader, or enable
reference-conditioned requests. No schema, asset, tariff or migration change.

| Starting evidence | Allowed transition | Preserved boundary |
|---|---|---|
| Valid revision, pending node, all dependencies done | Claim running; persist materialized inputs, attempt, revision, token | Worker checks hashes before handler I/O. A stale claim cannot commit. |
| Running, no dispatch intent, process exits | Retire interrupted attempt, return to pending unless cancelled | Three local attempts maximum. Reuse registered bytes with matching producer and digest. |
| Approved reserved fixture | In a single locked transaction check authorization, original pin, plan and budget; commit intent and dispatching state before callback | One dispatch per financial attempt. The ordinary worker cannot claim this plan. |
| Dispatching, unknown result or no delivery evidence | Hold as uncertain regardless of time | No refund, automatic replacement or second submission. |
| Exact plan has an asynchronous operation ID | Restore accepted on the original attempt, including after a crash between ledger and graph commits | Neither invoice state nor callback success alone implies delivery. Only the plan-bound worker can recover a reserved receipt. |
| Synchronous fixture bookkeeping marker | If a registered output matches the original attempt, claim only its local verification. Otherwise stay uncertain. | The marker is never an operation ID. A file without a registered row is not an asset. |
| Accepted with matching saved output | Verify the original bytes rather than poll again | Local recovery is capped separately at three attempts. |
| Accepted without delivery | Poll on a fresh token; failure or pending retains the same operation | Persistent poll-claim events bound reads to eight, with minimum gaps 0/1/2/4/8/16/30/30 seconds. On exhaustion hold for review. A restarted worker revokes interrupted poll tokens even during backoff. |
| Cancel requested | Cancel pending work, allow known-operation recovery; finish cancelled when outstanding work resolves | No inference of provider cancellation. Preserve completed bytes, receipts, reservations and the original re-quote barrier. |
| Verified completion | Commit exact immutable asset revision and attempt together | Do not clear a re-quote, unresolved sibling or failed node. |
| Specific replacement requested | `PlanAdmission.replacement_impact` returns the dependency closure for one purchased node and its pinned output, unrelated verified purchases, pending evidence and retained exposure | Read-only offline service, not an HTTP purchase route or replacement authorization. A changed plan still requires reconciliation, fresh approval and budget checks. |

Poll scheduling uses the **end** of the recorded UTC second, including for
older rows. This conservatively adds up to one second rather than permitting
an immediate poll across a second boundary. On upgrade, matched accepted
attempts with older bare UUIDs are fenced once under the worker lock. Parked
tokens are not callback authority. Their receipt and exposure do not change.

After a cold restart, use `PlanAdmission.saved_offer(run_id)` with the original
trusted schedule and scope. It rebuilds and checks the entire reserved plan
against its immutable approval. It does not use a fresh preview, renew expiry,
change pins or relieve the re-quote barrier.

The reserved synthetic callback accepts opaque operation IDs matching
`[A-Za-z0-9][A-Za-z0-9_-]{0,199}`. Paths and bookkeeping references are not
operation IDs; malformed acknowledgements retain the full uncertain exposure.

Unscoped ticks serve runs in least-recently-serviced order using durable event
IDs. Single-run ticks target only that run. During a receipt wait a compatible
worker may execute independent **local silence**, but not purchase a sibling.
The supervisor can continue ticking after a pending poll yields. Unknown
revisions remain protected. Existing tenant-level backoff and the global
authority fence remain separate from synthetic operation backoff.

## Reproduce offline

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=tests python -m unittest -v \
  test_v3_scheduler test_v3_runtime test_v3_plan_admission \
  test_v3_affordability_atomic test_v3_graph_spend_cancellation \
  test_worker_supervisor test_v3_media
```

The scheduler matrix uses disposable workspaces, real SQLite commits and child
process exits at 14 boundaries. Its synthetic bytes test scheduling and
accounting, not media quality. The independent media suite uses real FFmpeg
fixtures (2/4/7 unequal shots, speech crossing cuts, explicit silence). Shared
references here are immutable input edges between graph nodes, **not** a claim
of image conditioning or creative acceptance. Real tariffs, real billing and
provider qualification remain outside this offline boundary.
