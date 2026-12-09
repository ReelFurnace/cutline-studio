# Read-only deployment recognition of measured timing history

This integration advances #84/#76 by allowing the standalone host preflight to
recognize the exact offline timing-proposal family. It composes the independently
reviewed timing service with the reviewed director host contract. It does not
install a helper, change runtime flags, deploy an image, grant spending authority
or complete either card.

## Exact accepted family

The host recognizes `cutline.timing-revision.v1` only alongside complete spending
and execution history. Its literal fingerprint is:

```text
9b4b9dec592efed9a6d285be93d89a0918e4c9da7ce703d3981fdea466120f37
```

It covers ten persisted objects: `v3_timing_schema`, `v3_timing_plans`, six
immutable-history guards and the two automatic primary/unique indexes on the
plans table. Each fingerprint entry contains the name, type, attached table and
whitespace-normalized SQL, with null SQL for automatic indexes. Discovery covers
both the timing prefix and every object attached to a timing table, including
objects with unrelated names. Namespace discovery includes case variants;
only the exact canonical object names match the accepted fingerprint. The
application fingerprint documented by the
[timing service](measured-editorial-timing.md) covers eight explicitly declared
objects; the host deliberately also pins SQLite's two automatic indexes.

Missing/changed guards, altered constraints, partial families, unexpected
attached indexes/triggers, orphan prefixed objects and unsupported metadata hold
rollout without changing database bytes. Metadata must be the sole singleton,
version 1, exact contract and canonical bounded account/workspace identity from
the existing graph. Every retained proposal must own an existing parent run
whose execution revision still exists. A partial restore with either owner
missing is retained and held.

The preflight reads inert SQLite metadata and ownership relationships. It never
imports application code, runs DDL, evaluates a proposal document, probes source
media, recomputes an edit, settles a receipt or changes history. Current source
bytes, proposal hashes, parent eligibility and exact edit interpretation remain
authenticated service checks. A stale or cancelled parent's saved proposal is
still historical evidence; passing preflight does not make it admissible.

## Existing boundaries remain in force

The director fingerprint remains the exact 37-object contract:

```text
57ee85bb4c15ae69892b9ffb1c19ab5df0dc903dad5986cddcd9b9f57c016d5c
```

Review and asset fingerprints, legacy/V3 queue checks, retained receipt and
uncertain-spend holds, admission locking, image labels/protocol, incoming and
fallback checks, same-image retry, readiness and durable paid-off activation
behavior are unchanged. A timing proposal is inert. Explicit admission creates
an ordinary V3 run; any queued/running or unresolved operation still holds the
image switch. Allowing proposal history does not bypass that queue.

`CUTLINE_V3_OFFLINE` and `CUTLINE_V3_DIRECTOR_JOURNAL` retain their default-off
behavior. No provider transport, paid route or production qualification is
enabled. An installed older helper that does not recognize timing tables still
refuses them. Installation of a reviewed helper remains a separate release
operation; a source merge alone does not update the host.

## Exact predecessor proof and epoch decision

The compatibility predecessor remains
`cf460ca6fecb66b89ab6065f825752e204fa2328`. Its API, worker bridge and V3Store are
retained as exact source fixtures. In particular, its `store.py` retains its
original SHA-256:

```text
32b10e83669c3851ee89cb61a26b715c1bc23fe09020c7c06aa0e8b6f1fdd847
```

The optional trusted admission precondition added by the timing service is not
relabeled as old code. The test loader binds the historical Store for the whole
old-reader operation and reloads unchanged modules that bind it during import.
Eighteen shared reader, compiler, renderer, measurement, asset, review and
spending dependencies are hash-checked against the original predecessor. All
module bindings are restored when that bounded test context ends.

The predecessor tests establish two separate facts using disposable stores:

1. The exact old API lacks timing routes. Opening a valid measured proposal and
   ticking the old worker preserves its rows, guards, parent run and source
   assets. It does not admit the proposal, repeat callbacks or create purchases.
2. A revision explicitly admitted by the current service has the existing V3
   execution contract. The exact old worker renders a 450-frame/15-second local
   silent calibration export using the already pinned original video revisions.
   It preserves the parent/proposal and supports the same admitted request
   replay. Video/audio generation handlers are forbidden. No dispatch or spend
   reservation is created. Preflight refuses the active queue and accepts the
   completed, unchanged history afterward.

No timing-specific epoch or image capability is added. This additive family
does not alter the interpretation of shared assets, spending records, queued
node kinds or execution revisions. The old reader proof covers those existing
semantics. It does not establish arbitrary-image compatibility or execute a
container rollback. A future change to the execution language, transport,
financial authority or old-reader meaning must reassess capabilities, drain
policy, rollback and the protected epoch.

Existing spending/asset epochs remain outside the data volume and unchanged.
A backup that predates the entire timing family is indistinguishable from a
workspace that never used timing proposals by schema inspection alone. Absence
is not proof that no proposal history was lost. Verified backup inventories,
post-backup operation reconciliation and complete restore rehearsals remain
#76/#109 requirements; this preflight neither repairs nor approves that loss.

## Test evidence and creative limits

The new host cases cover exact schema recognition, read-only success/refusal,
scope/version, missing owners, malformed/partial families, orphan discovery and
preserved queue/receipt/asset/review/director holds. The unchanged host suite
continues to exercise incoming/fallback/same-image/protected-epoch/paid-off
behavior. The predecessor's actual 15-second calibration render tests the
existing execution contract, not creative or speech quality.

```sh
PYTHONPATH=tests python -m unittest \
  test_release_timing_history test_release_director_history \
  test_release_deploy test_release_admission test_release_budget_contract \
  test_release_review_history test_release_asset_history \
  test_release_asset_epoch test_release_asset_host_review -v
```

The original timing implementation's exact 59-test gate and three representative
exports are retained in the [independent measured-timing evidence](evidence/measured-timing-independent-review-2026-12-09.json)
and [review report](measured-timing-independent-review-2026-12-09.md). Those
records keep the original source commit/tree and artifact/log hashes. They do
not relabel the media as generated at this later host-integration commit.

The 45-second-minimum fixture produces 1,597 frames/53.233 seconds, retaining all
755,600 original PCM samples at 16 kHz and six seconds of intentional silence.
**Its caption status is `inconclusive`.** The technical timing/render result is
not a complete caption-readability, human listening or creative-quality pass.
All three exports are calibration motion and local Flite speech, not provider
story outputs or the full twelve-film benchmark. Broad #84/#82/#74/#101 media
acceptance, paid/account qualification, actual browser review and production
release remain open.
