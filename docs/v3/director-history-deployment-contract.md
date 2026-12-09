# Read-only deployment recognition of the director journal

This increment supports #73's offline durable journal integration. It adds one
exact SQLite family to the standalone host preflight. It does not activate the
feature, deploy an image, install a helper, migrate data or authorize a provider
request. `CUTLINE_V3_DIRECTOR_JOURNAL` still defaults to `0`, and enabling it also
requires `CUTLINE_V3_OFFLINE=1`.

## Accepted storage contract

The host recognizes `cutline.director-journal.v1` only with complete spending and
execution families. Its fixed schema fingerprint is:

```text
57ee85bb4c15ae69892b9ffb1c19ab5df0dc903dad5986cddcd9b9f57c016d5c
```

The fingerprint covers all 37 persisted objects: seven tables, 21 insertion,
update and deletion guards, and nine automatic primary/unique indexes. Each
entry includes its name, type, attached table and whitespace-normalized SQL (or
null for an automatic index). Discovery includes every journal-prefixed object
and every object attached to a journal table, even if its name has another
prefix. Missing guards, altered constraints, extra indexes, unknown versions,
orphan prefixed views/triggers, and partial families hold rollout without
changing database bytes. The helper uses a reviewed literal fingerprint, never
application imports or application-provided DDL.

The schema metadata must be exactly singleton/version `(1, 1)`, the supported
contract and the canonical account/workspace identity of the existing execution
workspace. The identity must also fit the trusted scope's bounded ASCII format.
An unsupported or noncanonical metadata identity holds rollout.

Every retained context parent, job context, intent job, response intent,
assessment intent/response and result job must exist. Attempt ordinals must form
a contiguous sequence starting at one. A correction cannot follow an attempt
whose response or assessment is missing. A recorded terminal result requires
those records for every attempted callback. A request rejected before any
callback may correctly have a terminal result and zero attempts.

These are storage shape, identity and ownership checks. The helper does not
interpret source prose, validate claims, reconstruct prompt policy, authenticate
the author of a backup, or certify a saved creative verdict. The authenticated
service separately revalidates documents, hashes, pinned policy and durable
results before exposing current acceptance. A successful host check grants no
source-review, admission, spending or production authority.

## Interrupted offline work and existing holds

A final local callback intent may have no response after interruption. A
received response may be awaiting its assessment, and an explicit unknown local
outcome may be retained. These states may survive an image switch without being
discarded or repeated. This journal has no background worker, live model
transport or provider purchase permit. Its requests use the existing shared
admission fence; the helper still takes that fence before inspecting queues and
switching images. Allowing inert journal history does not allow an active HTTP
request to race the switch.

The legacy queue, execution graph, retained provider receipts, uncertain
purchases, spending schema, review history and asset history retain all prior
checks. The account-budget, budget-contract, asset-history and paid-activation
host markers retain their exact validation and persistence behavior. The image
labels, admission capability protocol, readiness checks, paid-off verification,
same-image retry and fallback logic are unchanged.

## Supported predecessor and the epoch decision

No new director epoch or image capability is introduced for this narrow
additive **offline** family. It does not change an existing reader's meaning of
shared assets, budget reservations, execution nodes or admitted runs. This is
different from the corrected asset-history reader, whose interpretation of
existing shared records required its own protected capability and epoch.

The tested predecessor is the exact pre-journal composition
`cf460ca6fecb66b89ab6065f825752e204fa2328`. Its API, worker bridge and V3Store are
retained as byte-for-byte test fixtures. The later timing integration extends
the current V3Store admission method; the tests retain and load the original
`store.py` with its original hash rather than treating new code as historical.
The remaining shared dependencies are unchanged and hash-checked against that
commit. Ordinary reopen and worker ticks leave every journal row and
schema object intact. The old API returns `NOT_FOUND` for director endpoints;
the old worker reads the separate admitted legacy/V3 queues and does not
dispatch or replay journal intents. The journal's immutability guards remain
present after those older constructors run.

The bounded historical-loader and additional measured-execution compatibility
evidence are described in the [timing host contract](timing-history-deployment-contract.md).

| Candidate or predecessor | Compatibility boundary |
| --- | --- |
| This exact journal family and the pinned predecessor Python readers | Supported storage preservation; director functionality is unavailable while using the predecessor |
| Old image missing an existing asset-history, budget or admission capability | Still refused by the existing host/image gates |
| Older host helper without this allowlist | Still refuses unknown journal tables; do not bypass it |
| Partial, altered or future journal family | Held for a separately reviewed compatible implementation or explicit repair |
| Future director implementation with paid transport or changed shared-writer interpretation | Not covered; reassess required image capabilities, host epoch, draining and rollback before activation |

The source/tests establish the stated Python behavior, not an executed container
rollback or compatibility with arbitrary historical/future builds. The helper
must still be independently reviewed and installed through the existing release
process. Merging this change does not change the installed helper or runtime
configuration.

## Backup and restore boundary

Restoring a partial journal or history with missing owners remains held. A
complete older backup that predates the whole journal family cannot be
distinguished from a workspace that never enabled it using schema inspection
alone. Its absence therefore is **not** evidence that no journal history was
lost. This change does not approve such a restore, and a director epoch would
not recover the absent audit records. Verified backup inventory and restore
rehearsal remain #109 requirements.

Existing protected budget/asset epochs live outside the database volume and
still prevent incompatible shared-state readers after a data-only restore. No
epoch is cleared and no history is repaired, pruned or recreated by this
preflight. The application still initializes a genuinely absent journal family
only through its explicitly enabled feature path; operator validation of a
restored inventory is a separate release duty.

## Validation

The new tests create actual application-owned schemas in temporary workspaces,
compare the runtime and fixed host fingerprints, verify unchanged database
bytes on success and refusal, exercise each ownership relationship, and retain
queue/receipt/asset/review holds. Exact predecessor source tests cover reopen,
missing director routes and worker non-consumption of an interrupted intent.
Sockets are denied for journal fixtures, and deployment operations are never
invoked. Full browser, host, container, restore and paid-provider qualification
are not claimed.

The focused gate passes **85 tests**, including 18 new director-history cases:

```sh
PYTHONPATH=tests python -m unittest \
  test_release_director_history test_release_deploy test_release_admission \
  test_release_budget_contract test_release_review_history \
  test_release_asset_history test_release_asset_epoch \
  test_release_asset_host_review -v
```

Independent review and exact-head CI remain necessary before promotion. The
local test environment also supplied the repository's installed dependencies
through its isolated dependency directory.
