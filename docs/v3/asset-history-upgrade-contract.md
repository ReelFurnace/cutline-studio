# Asset-history and reference-withdrawal correction

This correction protects ordinary application invariants identified in the
independent review of the entity/reference planning service:

1. A retained withdrawal cannot lose authority because records are enumerated in
   a different storage order.
2. An existing asset revision cannot be replaced through a routine insertion
   that collides with any of its identity keys.
3. Opening an artifact must reject nonregular inputs before attempting reads,
   and verification must remain within a fixed byte bound.

The earlier forensic evidence belongs to the independent review. This increment
uses application-invariant regressions and does not repeat those forensic
reproductions or operate on user data.

## Reference authority follows ancestry

Continuity policy is now `cutline.continuity.2`. Review authority comes from the
retained `previous_approval` chain, not rowids, timestamps, or query order. The
service loads checksum-verified review revisions for one exact media revision
and requires one genesis, present predecessors, at most one child per record,
one terminal head, and complete reachability. A fork, cycle, missing predecessor,
detached genesis, or media identity mismatch returns a history hold.

A withdrawal remains the terminal authority until an explicitly authorized new
review extends it. A later approval receives a new immutable revision; it cannot
make the old approval current again. The original approval and withdrawal remain
retained evidence. The current head must match the exact approval pin before a
binding can be reused.

The per-media history ceiling is 128 revisions. New nonwithdrawal decisions stop
one revision earlier so that a current positive review can still be withdrawn.
Reaching the final ceiling requires a reviewed capacity migration; history is
not truncated. Superseded image files need not exist to record a withdrawal,
but the retained authority records and their ancestry must be available.

Previously saved policy-1 bindings return `CONTINUITY_POLICY_CHANGED`. Their
bytes are retained. Rebinding explicitly produces a new plan under policy 2;
the service does not rewrite or silently approve an older plan. Existing bible
and reference-review record schemas remain readable when their chain is valid.

## Persistent asset collision guard

`cutline/v3/asset_history.py` defines the exact versioned trigger
`v3_assets_no_replace_v1`. Its `BEFORE INSERT` check refuses collisions on:

- the `revision_id` primary key;
- the unique `relative_path`;
- a non-null unique `producer_attempt_id`;
- the physical rowid, including its `rowid`, `_rowid_`, and `oid` spellings.

This check executes before replacement deletion. It does not depend on recursive
DELETE triggers and makes no global SQLite pragma change. Existing UPDATE and
DELETE guards remain in place. Normal insertion creates a new revision;
idempotent ingestion resolves its saved producer-attempt revision before any
insertion and continues to return that original record.

Every `V3Store` transaction checks the exact asset table/index/guard contract.
Writes check again before commit. A reopened complete graph validates its known
graph shape and scope without running constructor DDL. `AssetStore` construction,
lookup, and ingestion respect that boundary before artifact access. Removing or
altering a required guard produces a hold; it does not trigger repair.
`AssetStore` requires the trusted scoped `V3Store`; an unscoped base Store cannot
be supplied to skip these transaction checks.

Fresh stores with no graph may initialize the complete graph and guard in one
transaction. Legacy-only or spending-only workspaces may reach that path once
their existing base Store contract is satisfied. A partial existing graph is
held intact. Neither an absent table nor a missing trigger is interpreted as
permission to reset historical data.

This is an asset-row contract. It is not a claim that every other application
table has a collision guard or that a database administrator cannot change
schema. Public APIs do not expose arbitrary SQL. Server-owned approval records
still rely on authenticated trusted service callers, exact scope, media hashes,
and explicit review evidence.

## Bounded regular-file reads

`AssetStore.ingest` and `AssetStore.path` open with `O_NOFOLLOW`, `O_NONBLOCK`, and
`O_CLOEXEC`, then require a regular file before reading. Nonblocking opening is
necessary before type validation; checking the file type only after a potentially
blocking open is insufficient.

The existing 256 MiB asset ceiling remains. Stored-file verification also caps
reads at the recorded size plus one sentinel byte, detecting growth instead of
reading an indefinitely changing source. Exact length and digest must agree.
Continuity's stricter PNG and byte/pixel limits continue to apply separately.
No permission, owner, or access-control setting is changed by this correction.

## Explicit upgrade of a recognized predecessor

An existing graph without the collision guard is held during normal operation.
The separate `inspect_offline` and `upgrade_offline` functions are opt-in local
operator code paths. Constructors, requests, workers, and continuity binding do
not invoke them automatically.

Use an already trusted, current base `Store` and its exact authenticated
`TrustedScope`. Opening an unrelated older base database has its own separately
reviewed migration rules; this helper does not waive those rules.

```python
from cutline.v3.asset_history import inspect_offline, upgrade_offline

# legacy_store and scope are already established by trusted offline tooling.
inventory = inspect_offline(legacy_store, scope)
# Retain and review this exact inventory before the separate opt-in action.
result = upgrade_offline(
    legacy_store,
    scope,
    expected_inventory_sha256=inventory["inventory_sha256"],
)
```

The upgrade requires all of the following:

- The exact recognized predecessor graph tables, indexes, and triggers, or the
  exact already-upgraded shape for an idempotent retry. Unknown or partial
  shapes are held. Missing predecessor guards are never recreated.
- The expected workspace/account/version and consistent foreign keys.
- An idle legacy/V3 queue, no running or ambiguous operation, no uncompleted
  receipt, and no prepared or unsettled V3 spending reservation/provider action.
- Nonblocking exclusive access to any existing worker, provider, and continuity
  review locks. Workers must be stopped for operator maintenance. This helper
  does not create lock files or change their permissions.
- A matching inventory digest over the known graph schema, exact retained graph
  rows including physical identities, and verified artifact bytes. Artifacts
  must have canonical scoped paths, supported stored metadata, bounded regular
  files, exact length/hash, and unchanged file identity while being read.

Inventory is bounded to 4,096 assets, 8 GiB of artifact bytes, 50,000 rows per
graph table, and 2 MiB per encoded row. These are maintenance resource ceilings;
larger workspaces need a separately reviewed migration capacity plan.

The opt-in operation takes one write transaction, rechecks the supplied inventory
and idle state, adds only the new trigger, validates the resulting shape, and
verifies the same inventory again before commit. It never modifies asset rows,
other historical graph rows, or artifact bytes. A changed inventory, incompatible
schema, missing media, active work, or exception aborts the transaction. An exact
retry after a successful commit returns `replayed=true` without changing rows,
files, or the guard. Preflight/upgrade output grants no generation authority.

## Compatibility and rollout

Old code that reads the existing columns can continue reading them; the upgrade
does not alter table layouts. Routine old writers are constrained by the
persisted collision trigger even if they do not know this module. The normal
asset ingestion path's explicit idempotent retrieval remains compatible. An old
writer that attempted a colliding replacement now gets an integrity error.

The published older V3 constructor uses `CREATE ... IF NOT EXISTS` for its known
objects and `INSERT OR IGNORE` for workspace identity. It does not drop unknown
triggers, so reopening an upgraded database with those constructor statements
preserves `v3_assets_no_replace_v1`. A regression executes those unchanged older
statements and confirms exact rows/schema/files remain intact. Older code does
not gain the new regular-file-opening or ancestry checks merely by sharing this
database; persisted collision protection alone does not qualify an old image.
New code never invokes `upgrade_offline` from ordinary constructor behavior.

This does not authorize rollback to an unqualified image or database backup.
New code holds a database-only restore that loses the guard. A complete old
volume/image restore can lose both protections and must follow the release
rollback/restore gates. The deployment helper requires an explicit reviewed
allowance for this exact guard/version and its maintenance procedure; no helper
file is changed by this increment. Paid activation, production release, and
conditioning remain separately held.

## Verification map

| Invariant | Targeted evidence |
| --- | --- |
| Withdrawal survives every enumeration order | Continuity business-invariant chain test and normal binding refusal after withdrawal |
| No detached or ambiguous rights head | Missing parent, disconnected genesis, fork, cycle, wrong media, reserved withdrawal slot tests |
| No routine replacement of assets | Primary, path, producer-attempt, and all physical-rowid collision unit cases with unchanged history |
| Compatible ordinary behavior | Fresh/reopened store, regular file reads, new ingestion, producer-attempt idempotency |
| No implicit migration/reset | Missing/altered guard, retained AssetStore access, and partial graph constructor holds |
| Exact opt-in upgrade | Digest mismatch, changed inventory, wrong scope, additive-only success and idempotent retry |
| Maintenance remains held when unsafe | Busy queue/worker lock, changed media, unknown predecessor, interruption after trigger creation |

The targeted fixtures are disposable local workspaces. No real provider request,
paid purchase, production migration, or creative-quality review is performed.

The final non-media run passed **119 tests in 36.429 seconds** across asset
history/read policy, continuity, runtime, provider adapters, API, and route
suites. An earlier expanded run also passed **142 tests in 102.068 seconds**,
including actual local-media generation; that run preceded the final explicit
old-constructor/policy-binding regressions and unscoped-Store constructor check.
These overlapping counts are not additive. `git diff --check` passed.
