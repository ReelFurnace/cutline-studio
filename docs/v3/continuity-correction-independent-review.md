# Independent review: continuity authority and asset-history correction

Review date: 9 December 2026 (Asia/Kolkata).

**Reviewed implementation:**
`12990be7cda905cad8b704f10d95f6fbfad4ba81`, parent
`48955ae22cd6d0443586a8499374c3bbe41015a0`.

**Verdict:** no unresolved blocking code finding for this offline planning
service and explicit local migration increment. The two previously reported
boundaries now have direct corrective code and passing business-invariant
evidence. This verdict does not authorize a production migration, an older
application image, live provider conditioning, or creative-quality acceptance.

The reviewer used a separate checkout, inspected all changed production files
and their callers, and left the candidate implementation unchanged. Five new
independent invariant tests and this report are the only review additions. No
earlier forensic script was run. All test data are disposable local fixtures;
no user data, cloud account, provider transport, or paid operation was accessed.

## Reference authority and withdrawal

The current reference head is derived from a complete predecessor chain, not
physical row order or a timestamp. `_latest` loads the bounded, checksum-verified
review records for the exact media revision. `_history_head` requires one
genesis, present predecessors, at most one child per predecessor, no cycle,
complete reachability and identical retained media identity throughout the
chain. A detached genesis, fork, missing parent, wrong media identity or cycle
holds. The terminal withdrawal remains authoritative for every enumeration
order tested.

The 128-record ceiling reserves its last slot for a withdrawal. The supplied
business test reaches a reduced fixture ceiling through normal service calls:
another positive decision is refused while the final withdrawal remains
recordable. Historical records are retained rather than pruned.

The additional independent test performs an ordinary approval → withdrawal →
explicit reapproval sequence. The new approval names the withdrawal as its
predecessor and receives a new immutable revision. The original binding remains
stale; only an explicitly rebound plan using the new approval passes. The old
approval and withdrawal documents are unchanged. Repeating a withdrawal against
the superseded approval returns `APPROVAL_CHANGED` and adds or changes no
record. This is the service's compare-and-swap behavior, not a claim that a
public lost-acknowledgement workflow has been implemented.

The existing suite also verifies withdrawal when the original media file has
disappeared, rights-evidence holds, tenant scope, policy-1 binding retention and
required policy-2 rebinding. Human rights statements remain authenticated caller
attestations; these tests do not prove legal rights or visual identity.

## Persistent asset identity

The exact `v3_assets_no_replace_v1` trigger rejects insertion collisions before
SQLite replacement deletion. It covers `revision_id`, unique `relative_path`,
non-null unique `producer_attempt_id`, and physical rowid. The ordinary SQL
invariant tests exercise both insertion-replacement spellings and all three
physical-rowid aliases, and compare retained rows, schema and bytes afterward.
They do not depend on recursive DELETE triggers or a changed SQLite pragma.

Ordinary new ingestion still succeeds. Producer-attempt replay returns its
original verified asset rather than inserting over it. The existing UPDATE and
DELETE guards remain in place. This correction protects the asset-row contract;
it does not claim that every unrelated table now has an insertion-collision
guard, or that schema administrators are unable to modify a database.

`V3Store` validates the exact asset table/index/guard contract on transactions
and again before a write commits. A retained `AssetStore` also reaches this
boundary before source ingestion or registered-asset lookup. It requires the
trusted scoped `V3Store`; an unscoped base Store cannot bypass that validation.

For an existing complete graph, constructor validation precedes constructor
DDL. Missing or altered asset guards, partial graph state, a foreign scope, and
unknown known-graph shape hold without rebuilding history. The independent
review additionally removes a required nonasset graph receipt guard in a
disposable fixture and proves reopening leaves the unsupported schema and all
records unchanged. Fresh initialization is distinct: the independent test
starts with a legacy-only workspace containing an accepted receipt and budget
reservation, initializes the new graph and guard, and compares every legacy
run, step, budget and event row unchanged.

## Bounded file access

Both source ingestion and registered-asset path verification now open with
`O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC`, then inspect the opened descriptor and
require a regular file before reading. The ordering corrects the earlier
potential wait before the type check. The tests verify the flags at both entry
points and ordinary rejection of nonregular, changed-size and changed-hash
fixture files. No prior forensic special-file reproduction was rerun.

Verified reads are capped at the recorded size plus one sentinel byte, within
the existing maximum asset policy. An added independent test grows a normal
registered file after its initial size check but before its first read. The
operation reads exactly the recorded length plus one byte, rejects the changed
file and preserves the asset row. It cannot keep following an expanding file.

The offline inventory reader separately checks canonical scoped paths, bounded
regular files, exact size/hash and unchanged descriptor identity/size/times
during each read. These are bounded-input checks, not a hard wall-time
qualification for an unavailable or stalled regular filesystem.

## Explicit upgrade and compatibility

The migration is not called by normal constructors, requests, workers or
continuity binding. Its recognized predecessor is the exact published graph
shape without the additional collision guard. A supplied inventory digest
binds the known graph schema, scope, retained graph rows including physical
identities, and verified artifact bytes. Resource ceilings are explicit.

The preflight and opt-in upgrade require idle legacy/V3 state and no ambiguous
or unsettled provider/spending action. They take nonblocking exclusive locks on
existing worker, provider and review lock files. The supplied worker-lock test
and the independent provider/review-lock checks all refuse maintenance while
the respective lock is held; normal inspection succeeds after release.

Within one write transaction the upgrade rechecks the exact inventory, adds
only its trigger, validates the result, and verifies the unchanged inventory
again. Tests establish wrong digest/scope refusal, changed inventory/media
refusal, unknown predecessor refusal, additive-only success, exact idempotent
retry and rollback after interruption immediately after trigger creation.
Historical rows and artifact bytes are not rewritten.

The unchanged predecessor constructor statements were inspected against the
parent source. Their `CREATE ... IF NOT EXISTS` and workspace-identity insertion
preserve the new unknown-to-old-code trigger. The corresponding compatibility
test compares exact rows, schema and files before and afterward. Existing
column layouts remain readable, and the persisted insertion guard also
constrains an ordinary older writer. This does not give older application code
the new ancestry or regular-file checks, and it does not qualify a rollback to
an old image or a database backup missing the guard.

## Independent verification record

The first run used the exact candidate's existing tests:

```sh
PYTHONPATH=/workspace/scratch/29c524217619/cutline-test-deps:tests \
  python -m unittest test_v3_continuity test_v3_asset_history \
  test_v3_asset_read_policy test_v3_runtime test_v3_provider_adapters \
  test_v3_api -v
```

**111 tests passed in 11.576 seconds.**

The second run added the independent ordinary invariants and actual route
coverage, still without changing candidate implementation:

```sh
PYTHONPATH=/workspace/scratch/29c524217619/cutline-test-deps:tests \
  python -m unittest test_v3_continuity_correction_review test_v3_routes -v
```

**13 tests passed in 21.707 seconds:** five additional review tests and eight
V3 route tests. These two runs cover **124 distinct tests**. The route suite
includes the authenticated local synthetic request through a measured MP4 and
scoped range download, shared capacity, replay, cancellation/resume, scope and
global release/dispatch fences. That media case is software integration
evidence, not provider-generated creative-quality evidence. `git diff --check`
also passed.

## Integration and release disposition

The correction can advance to combined-source review/CI. The deployment helper
still needs an explicit reviewed allowance for this exact persistent guard and
maintenance procedure before rollout. Existing histories require the opt-in
inventory-pinned upgrade; ordinary opening intentionally holds them intact.

Keep the larger #89/#51 acceptance gates explicit: public authenticated
reference-review integration, graph dependency/invalidation work under #90,
actual conditioned-output assessment under #91, account/pricing qualification
under #63, and owner production verification are not completed by this review.
The service continues to reject conditioned provider preparation with
`CONDITIONING_ADAPTER_UNIMPLEMENTED`; no dispatch or spending authority is added.
