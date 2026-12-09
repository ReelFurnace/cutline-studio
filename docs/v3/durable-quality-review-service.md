# Durable authenticated review service — #92 increment

`cutline/v3/review_service.py` supplies the authenticated persistence boundary
around `quality_report.py`. It records explicit review attestations against an
actual completed V3 export. It does not generate media, call an assessor model,
purchase a retry, promote a run, or authorize production.

This is a service increment. Issue #92 remains open for actual creative
inspection, reviewer UI, calibration against defect fixtures, trusted factual
intent/source-map integration, and the broader production acceptance gates.

## Authority and the current identity limitation

The existing WSGI adapter authenticates the request, selects its permitted
workspace, and creates `TrustedScope`. `V3API` passes its `V3Store` to the service.
The service derives a stable opaque reviewer ID from that authenticated account;
neither request JSON nor a generated assessment can choose a reviewer, workspace,
human kind, technical status, source-map completeness, asset path, provider flag,
or production flag.

The current local deployment uses the shared `owner` account. Its records mean
“this authenticated owner account submitted this attestation,” not “this named
individual was independently identified.” Hosted account scopes remain isolated,
but distinct reviewer roles, reviewer delegation, and approval quorum are not
implemented. Responses explicitly expose `distinct_human_verified: false` and
identify shared-owner sessions. Changing a display name does not mint a reviewer.

Human viewing is an **explicit authenticated self-attestation**. Reading an export,
running FFmpeg, obtaining a high frame-variation score, opening a session, or
receiving a model response never creates playback evidence. The endpoint cannot
prove that a human actually watched a player; future reviewer UI and identity
controls must preserve that distinction. The automated tests use plainly labeled
simulated account attestations and do not constitute human creative inspection.

## What the service binds

A session can begin only when its scoped run is in `review`, has no cancellation
request, and all admitted nodes are complete. Within one database snapshot the
service validates the execution revision, node request digests, and final artifact
producers. Final render/timeline/caption/verification artifacts must come from the
same run and revision; a convenient asset from another run cannot be attached.

The immutable session contains:

- Account/workspace scope and run ID.
- Execution revision ID and digest, plus the manifest digest.
- Render, measured timeline, captions, and technical verification artifact
  revision IDs, SHA-256 hashes, sizes, and provenance.
- The timeline's immutable source revision/hash map.
- Measured frame count, technical status, applicable dimensions, rubric, and
  assessor-service version.

Before accepting evidence or a first submission, the service verifies current
artifact checksums, validates the compiled timeline, checks the report's render
hash/timeline digest/source identities/frame profile, and compares the caption
bytes with the timeline's exact WebVTT. It uses the server's previously measured
and verified files. It does not trust dimensions or measurements supplied by the
reviewer, and it does not re-run a media generation or rendering operation.

The immutable file contract remains essential: a checksum proves the bytes that
were checked. Media service tests exercise actual locally rendered MP4s; a fake
metadata document or synthetic frame score is not a human viewing record.

## Applicability and tri-state results

Narration and caption requirements come from the measured timeline. Speech
intelligibility and audio/visual fit are required for narrated exports. Captions
are required when narration or caption cues exist. Incomplete or empty required
captions cannot acquire a caption-comparison attestation. Object quality is conservatively
required; continuity is required when the edit contains multiple placements.
Sound intent remains required for deliberately silent exports. Silence and long
takes do not automatically become defects.

The executable manifest currently has **no persisted trusted factual intent or
claim/source map**. The service therefore keeps factual support applicable with
an incomplete source map and exposes `SOURCE_CONTEXT_UNAVAILABLE`. It never
guesses that a plausible script is fictional or uses that guess to mark factual
review not applicable. A supplied factual-pass rating becomes inconclusive.
The public binding labels factual intent `unknown`; the internal rubric's
`nonfiction` applicability switch is conservatively enabled to require this gate,
not to assert that the work has been classified as nonfiction.
Source-review evidence cannot be minted through these media-attestation routes.

The existing strict rubric remains authoritative:

- Every applicable dimension needs its own score of at least 4/5, with no critical
  defect. Scores are never averaged to hide a failure.
- A pass needs registered full playback of the exact export. Sound-related passes
  also need full audio playback; caption accuracy needs full caption comparison.
- A short temporal segment does not stand in for full playback or audio review.
- Explicit failure dominates inconclusive dimensions. Missing, malformed,
  contradictory, or unsupported ratings are retained as inconclusive.
- Unknown evidence IDs cannot create review evidence; a report referencing a
  different session's IDs is invalid and inconclusive.

The current service cannot emit overall quality acceptance because factual context
is still missing. Individual applicable dimensions can record pass/fail/inconclusive
without lifting that hold. Synthetic provenance is retained as `SYNTHETIC_MEDIA_ONLY`.
`production_qualified` and `provider_dispatch_authorized` are always false, and
`PRODUCTION_PROMOTION_UNAVAILABLE` remains explicit. No production-run state is
changed by submitting a review.

## Routes

All routes retain the existing authenticated V3 feature flag, workspace, origin,
JSON/content-type, body-size and request-intent guards. They are unavailable when
V3 is disabled. `api_version` is required on every POST.

| Route | Purpose | Request data beyond `api_version` |
| --- | --- | --- |
| `POST /api/v3/runs/{run}/review-sessions` | Create or replay a server-bound session | `request_id` |
| `GET /api/v3/runs/{run}/review-sessions/{session}` | Retrieve evidence, immutable verdict and current binding state | None |
| `POST /api/v3/runs/{run}/review-sessions/{session}/evidence` | Record one personal media-review attestation | `request_id`, `kind`, `start_frame`, `end_frame`, `attestation`, `note` |
| `POST /api/v3/runs/{run}/review-sessions/{session}/submit` | Consume the session with an immutable rubric submission | `request_id`, `dimensions`, `attestation` |
| `GET /api/v3/runs/{run}/reviews` | List retained review sessions and recorded verdict summaries | None |

New records return 201; exact idempotent POST replays return 200. The session
view exposes measured frames, applicability, artifact bindings and evidence IDs.
Only opaque scoped identifiers are used. Filesystem paths and credentials are
never returned.

Evidence kinds are `full_playback`, `temporal_segment`, `audio_playback`, and
`caption_comparison`. Intervals are integer frame ranges `[start_frame, end_frame)`
within the measured export. `full_playback` must span exactly the whole export;
partial audio or caption review is retained but cannot satisfy a full-review gate.
Evidence and rating attestations use the explicit statements published as
`PLAYBACK_ATTESTATION` and `RATING_ATTESTATION`; a boolean, implicit agreement, or
missing statement is rejected. A bounded note explains the evidence.

`dimensions` uses the existing [quality report contract](quality-report-contract.md).
The service supplies its trusted report schema, rubric and hashes itself. A `null`
dimension assessment records `ASSESSMENT_UNAVAILABLE`; it cannot pass. These
endpoints do not synthesize any declarations on behalf of the current user.

## Replay, staleness and cancellation

Each session belongs to one account, workspace and run. A first submission
consumes it, even if its result is inconclusive. New review work requires a new
session and retains earlier results.

Exact session/evidence/submission retries reuse the original record. Changed
payloads under an existing evidence request ID, or any changed second submission
for a consumed session, return `REVIEW_REPLAY_CONFLICT`. Session consumption and
the immutable decision insert occur in one `Store.tx` write transaction; concurrent
retries cannot produce multiple decisions. Additional evidence after submission
is rejected, except an exact replay of already recorded evidence.

An open session expires after one hour. A rubric change, execution revision change,
new render/caption/timeline/verification revision, altered source binding, missing
or changed file, or cancellation/review mismatch prevents new writes. A new render
revision needs a new session even when its bytes happen to match the old file.

Submitted decisions are never rewritten when a binding later becomes stale. An
exact lost-ack submission replay can retrieve the old decision, but returns a
current hold and `quality_accepted: false` when its binding no longer applies.
Expiry alone does not erase an already submitted review. The compact history list
labels its verdicts **recorded**, with `current_binding_checked: false`; the
detailed session view performs the current binding check. The history list is
not a current approval or release authorization.

## Durability and deployment gate

All reads and writes use `Store.tx`, preserving the existing money writer fence.
The helper owns only the following additive family:

| Table | Contract |
| --- | --- |
| `v3_review_schema` | Singleton version `1`, contract `cutline.review-service.v1`, exact workspace scope |
| `v3_review_sessions` | Immutable session and serialized binding/digest |
| `v3_review_evidence` | Immutable scoped evidence and request/document digests |
| `v3_review_decisions` | One immutable submission/verdict per session and content digest |

Each table has `BEFORE UPDATE` and `BEFORE DELETE` abort triggers, plus a
collision-rejecting `BEFORE INSERT` guard. The insert guards cover every primary
and composite unique key, including the decision's unique session ID and explicit
SQLite `rowid`, `_rowid_` or `oid` reuse. They reject both `REPLACE` and
`INSERT OR REPLACE` before an existing row can be deleted. This protection does
not depend on `recursive_triggers` and does not change any connection pragma.
Ordinary first inserts and exact service-level retries remain supported.

The service checks the exact table/trigger definitions and singleton contract on
every transaction. Partial tables, removed guards, unknown `v3_review_*` objects
or unsupported versions cause `REVIEW_SCHEMA_HOLD`; it does not repair those states
by recreating missing evidence structures. A database created by the earlier
unreleased candidate without replacement guards is held for explicit verified
history migration; its records are not silently trusted or deleted.

A checksum is not sufficient proof of a saved verdict. Retrieval validates the
original bounded request, its digest and attestation, rebuilds the trusted review
context from the immutable session and evidence, and recomputes the supported
rubric verdict. The stored decision must match that verdict exactly. A substituted
pass/acceptance flag, changed original assessment, altered holds, or mismatched
reviewer cannot become a valid result merely by updating a checksum. Inconsistent
history returns `REVIEW_HISTORY_HOLD`; history retrieval and identical submission
replay both fail closed. Source-context and synthetic-media holds cannot grant
quality acceptance, and production authorization remains unavailable.

Retention is bounded at 1,024 sessions per workspace, 64 per run, 128 evidence
records per session, 32 KiB per rating submission, 600 characters per note, and
256 KiB per technical JSON artifact. The already admitted execution document has
a separate 1 MiB read cap because compiled node requests repeat manifest data.
Reaching a retention limit stops new writes
without deleting history. A reviewed retention/archive migration is still needed
before changing these limits for a broader deployment.

**Deployment remains gated:** the root-owned deployment preflight now contains a
read-only allowance for this exact version, schema and all insertion/update/delete
guards. It checks the review workspace against the execution workspace and refuses
missing owner records. Existing queue, receipt, spending and activation holds still
apply. That helper change has a separate review gate and must be installed through
the approved host process before rollout; application-level compatibility with
`Store.tx` is not permission to bypass a host check. See
`review-history-deployment-contract.md` for the bounded compatibility scope.

## Validation and remaining scope

`tests/test_v3_review_service.py` builds silent and narrated exports through the
real local V3 worker with sockets denied. It exercises checksum/frame bindings,
authentic WSGI guards, private workspace isolation, malformed/forged inputs,
explicit simulated attestations, failure/inconclusive gates, concurrent replay,
restart, expiry, changed rubric/render bytes/revisions, cancellation mismatches,
immutable history and schema/resource holds. Existing quality-report, API and
route suites provide the adjacent regression gates.

Replacement regressions use ordinary `Store.tx` connections with
`recursive_triggers=0`, both replacement spellings on all four tables, alternate
unique-key collisions and every rowid alias. Separate corrupted-backup probes
restore the expected trigger definitions after tampering with a saved verdict or
its original report, then verify that recalculated checksums do not bypass verdict
re-derivation. These probes do not represent a public API SQL-injection path.

This work does not satisfy real provider entitlement/pricing #63, actual creative
video inspection, motion-defect fixture calibration, a trustworthy nonfiction
claim/source map, a playback/evidence-navigation UI, distinct human reviewer
authorization, independent assessor calibration, or production verification.
There are no provider clients, model callbacks, HTTP requests, paid repair paths,
worker dispatch hooks or production promotion actions in this service.
