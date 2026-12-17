# Synthetic SQLite repair selection drill (#90)

This additive rehearsal uses the pure #90 selection event contract against a
dedicated throwaway database. It is not imported by the product. The module
accepts only an exclusive, externally opened autocommit SQLite connection,
checks an exact fixture marker, layout and immutable scope row, and never opens
a database path, provisions a table or attempts to repair a schema. It checks the complete SQLite
object manifest, including the constraint autoindex; temp or additional objects
and unsafe connection settings hold. Typed, byte-bounded SQL projections
avoid loading oversized corrupt metadata or documents into application memory. The hosted
fixture alone explicitly creates an ephemeral database. Do not pass a workspace
database or integrate this adapter into startup, worker, routes or settings.

One scope, review principal and opaque edit key are pinned at fixture setup.
Each load scans a bounded, immutable event chain, verifies canonical payloads and
predecessors, and checks a separately pinned head. Each append repeats those
checks under BEGIN IMMEDIATE, increments the exact predecessor generation and
digest, and co-commits event and head with a conditional head update. A losing
writer or stale replay changes neither. Clear retains a tombstone and history.
No automatic retry, overwrite, pruning, orphan adoption or schema repair.

The tests use separate connections to the same synthetic fixture database for
the writer race, reopened connections, a stale replay after clear and reselect,
cross-owner, principal, and edit holds, damaged history and a fault injected between
writing event and advancing the head. Those check this adapter, not live workspace
write integration or distributed workers. The entire file can still be restored
to an earlier self-consistent image; an externally known exact version can detect
that mismatch, but this drill is not a rollback-resistant custody system.
The history bound fails closed rather than compacting or resetting authority.

The synthetic identity row, repair pins and compare-and-append fence establish no
authenticated active-edit relationship, reviewer consent, rights, export bytes,
price authority or execution permission. A later writer must derive those exact
authorized IDs and the active edit from trusted scoped state, and revalidate
the review/export and current rights independently. Paid repair/consent stays
separate under #93. No live calls, credentials, budgets or deployments.
