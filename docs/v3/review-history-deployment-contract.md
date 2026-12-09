# Read-only deployment compatibility for retained reviews

This increment advances #76/#109 only for the new authenticated review-table
family. It does not perform a deployment, migrate user data or authorize paid
activation. The helper remains a root-owned installed artifact and never imports
or executes repository application code on the host.

## Accepted shape

The helper recognizes the four `cutline.review-service.v1` tables only as a
complete family, alongside complete execution and spending families. It compares
a fixed SHA-256 fingerprint of their sixteen table/trigger definitions with inert
SQLite metadata. The shape includes every primary/alternate-key/rowid insertion
guard and every update/delete guard. Whitespace normalization matches the
application contract; the host does not derive its expected fingerprint from
the potentially changed installed application.

The metadata must contain exactly singleton/version `(1, 1)`, the supported
contract name and the canonical account/workspace identity from `v3_workspace`.
A session without its run or evidence/decision without its session is refused.
Discovery includes every review-prefixed SQLite object, including a view, index
or trigger when none of the known review tables exists. Any such object requires
the complete supported family before the fingerprint check. An unknown table,
changed or missing guard, partial family, unsupported metadata
or missing history owner holds rollout without recreating any object or record.

The existing graph, legacy queue, accepted/uncertain provider and spending checks
still run. A supported review schema cannot make a queued run or unresolved
purchase idle. Open review sessions themselves make no provider purchase and do
not add a new worker queue.

## Upgrade and rollback boundary

An older helper that does not recognize these tables still refuses their unknown
family; it must not be bypassed. The revised helper must be independently reviewed
and installed through the existing approved host process. Merely merging this
source into development or staging does not change the host helper.

The unreleased review prototype without insertion guards remains unsupported.
This change contains no automatic schema repair or approval-history reset.
Restore or explicitly migrate verified history with a compatible implementation.
The existing protected paid-activation marker, spending-contract epoch and image
compatibility checks remain in force.

This preflight establishes supported storage shape and queue idleness. It does
not inspect or approve the creative verdict, authenticate a database backup, prove
all files are recoverable, reconcile a provider operation, or clear production
holds. The review service separately re-derives saved decisions against their
bound evidence. Complete backup inventory, restore rehearsal and operational
activation remain open release criteria.

## Evidence

Eight new tests initialize the actual application-owned schema in disposable
workspaces, verify the fixed host fingerprint and read-only behavior, retain queue
holds, and refuse partial/unknown/changed structures, wrong metadata and missing
history owners without resetting them. The added ordinary compatibility regression
also refuses each review-prefixed non-table object without any review tables and
verifies that preflight leaves the database bytes unchanged. Combined with deployment,
budget-contract and independently supplied release regressions, **45 tests pass**.
No Docker host, credentials, live service or provider was contacted.

Independent review of this helper allowance and exact-head CI are required before
promotion of the service integration.
