# Independent review: durable quality-review service

Reviewed commit: `bcb57510e4585f46c6147953e2fa990c6354b297`.
Date: 9 December 2026 (Asia/Kolkata).

**Verdict: hold promotion for one P2 persistence-integrity defect.** The public
service boundary keeps authentication, scope, artifact identity and applicability
on the server, but its append-only database contract can be bypassed by ordinary
SQLite replacement inserts. The resulting stored decision can contradict its
submitted report and current source-context hold.

This review covers the new service, its API wiring, and interactions with the
existing asset, timeline and quality contracts. It does not independently approve
the reviewer's separately authored spending writer fence inherited by this tree.
No provider request, real human creative review, paid call or deployment occurred.

## P2: replacement INSERT bypasses all four immutable-history tables

`review_service.py` installs `BEFORE UPDATE` and `BEFORE DELETE` abort triggers
for its schema, sessions, evidence and decisions. The active Store connection
has `PRAGMA recursive_triggers=0`. Under that setting, `INSERT OR REPLACE` can
delete the conflicting row as part of insertion without firing those delete
triggers. None of the review tables has an insertion collision guard.

The independent probe used a normal fenced `Store.tx`; it did not drop triggers,
change schema, disable foreign keys or bypass the application writer contract.
After creating and submitting a scoped review, it successfully replaced rows in
all four tables. For the decision row it retained the original submitted report,
changed `creative_status` to `pass` and `quality_accepted` to true, and updated the
stored decision checksum. All immutable UPDATE/DELETE triggers remained present.

`ReviewService.session` then returned current quality acceptance even though the
server binding still required unknown factual context, and the stored holds
still included `SOURCE_CONTEXT_UNAVAILABLE` and `SYNTHETIC_MEDIA_ONLY`:

```json
{"probe":"sql_replace_history","recursive_triggers":0,"replaced":["v3_review_schema","v3_review_sessions","v3_review_evidence","v3_review_decisions"],"quality_accepted":true,"holds":["SOURCE_CONTEXT_UNAVAILABLE","PRODUCTION_PROMOTION_UNAVAILABLE","SYNTHETIC_MEDIA_ONLY"],"scope":"normal SQLite writer through Store.tx; not a public API bypass"}
```

**Threat-boundary qualification:** the review endpoints do not expose arbitrary
SQL. This is not a remote SQL-injection finding and does not imply a client can
perform this replacement through the POST body. It is a violated persistence
invariant: an ordinary writer, migration or repair using replacement inserts
can silently rewrite history that this service later treats as authoritative.

**Required correction:** reject inserts that collide with an existing immutable
row, covering both primary keys and the declared unique request/session keys,
or provide an equivalently durable tested guard. Preserve first insertion and
the service's explicit idempotent retrieval paths. A raw-SQL regression must
exercise replacement while all normal guards remain active. Persisted verdict
validation should also reject a decision that no longer agrees with its bound
submission/context instead of relying only on a recomputed JSON checksum.

## Positive findings

The actual service/WSGI tests and independent inspection support these narrower
conclusions:

- Authentication and workspace selection occur before service construction.
  The principal is derived from the authenticated account; requests cannot
  choose a reviewer identity, another scope, media hashes, technical status,
  factual applicability, source-map completeness, or production authority.
- Final artifacts are bound to the completed run/revision, with current bytes,
  timeline, verification and exact caption output checked before new evidence
  or a first decision. A new render identity requires a new session even when
  bytes happen to be equal.
- Foreign session/evidence identifiers cannot cross the existing workspace
  boundary. A report referencing another session's evidence is inconclusive.
- A session consumes its one submission atomically, including malformed or
  unavailable assessments. Concurrent identical retries retain one evidence
  record or decision; changed replay payloads conflict.
- Missing captions cannot acquire a comparison attestation. The additional
  narrated-media probe registered two partial caption ranges spanning the
  export; those records still could not mint a required full comparison.
- Unknown factual intent remains explicit. The source-map gate stays required
  and incomplete, source-review evidence cannot be supplied through these
  endpoints, and normal service submissions cannot produce overall acceptance.
- Submitted history survives expiry and staleness without being rewritten.
  Current applicability is distinct from the compact recorded-history summary.
  An expired evidence POST is refused while its existing record remains readable.

The last behavior is slightly narrower than an unrestricted promise that every
exact evidence POST retry succeeds: open-session evidence retries after expiry
return `REVIEW_SESSION_EXPIRED`; clients can retrieve the saved record by GET.
This preserves data and prevents a new write, and is not an acceptance bypass.

## Independent execution evidence

The run used the frozen service's real local-media fixtures, the original service
and rubric tests, and three additional probes. It completed **41 tests in
46.681 seconds**, all assertions passing. That includes the forensic assertion
that the P2 defect exists; it is not evidence that the desired append-only
invariant passed.

The three additional observations were:

| Probe | Result |
| --- | --- |
| SQLite replacement inserts | All four table families allowed replacement; modified decision was treated as accepted. |
| Partial caption comparison | Caption accuracy stayed inconclusive with `CAPTION_COMPARISON_REQUIRED`. |
| Expired evidence replay | POST returned `REVIEW_SESSION_EXPIRED`; GET retained the one original evidence record under a hold. |

The frozen forensic script is
[`review_evidence/quality_service_boundary_probe.py`](review_evidence/quality_service_boundary_probe.py).
Run it from this reviewed repository with `PYTHONPATH=tests:.`. It uses disposable
databases and generated local MP4s, with sockets denied by the fixture. Its
replacement assertion describes **bcb5751** and must be adapted for the corrected
candidate; it is not a production tool or a lasting test of desired behavior.

## Remaining scope limits

Authenticated self-attestation is not proof of a separately verified human or
proof that a media player was watched. Shared-owner identities are explicitly
identified. The tests use simulated attestations and do not claim creative
inspection. Reviewer UI, role/delegation/quorum, calibration, trusted factual
intent and source maps remain open under #92.

The current deployment helper deliberately rejects the new `v3_review_*`
family. That release hold remains until an explicit reviewed version/shape
allowance is implemented; this review grants no exception to the helper's
fail-closed schema checks.
