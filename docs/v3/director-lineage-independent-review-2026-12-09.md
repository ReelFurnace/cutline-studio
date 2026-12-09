# Independent review: source-bound local director execution

Date: 9 December 2026 (Asia/Kolkata). Reviewer: integration lead, separate
from the implementation author. Scope: original `005718eeb1176792ae5461710401155e30d20f64`
and correction `10fbae4beb22854c929631237b3984b808a3bc3b`.
The corrected source tree is `43504f11403527906b99a4f9859d4f0f0410005c`.

## Decision

The corrected increment is suitable for integration into the default-disabled
offline development path, subject to full candidate CI. No remaining blocker
was found in this bounded review. This is not host installation, browser
acceptance, live model acceptance, factual approval or production qualification.
Keep the broader #73/#95/#71 cards open.

## Finding and correction

**P2, fixed before integration:** the original lineage object-discovery query
used case-sensitive `GLOB` prefix matching. A disposable fresh V3 workspace with
`CREATE TABLE V3_PLAN_LINEAGE_FUTURE (evidence TEXT)` was accepted as having no
lineage family, and the constructor created the supported lowercase tables.
That violated the unsupported-family hold because SQLite object identifiers
share a case-insensitive namespace.

Correction `10fbae4` case-folds only prefix discovery for both `name` and
`tbl_name`. It retains original names, table identities and SQL for exact
comparison. The existing 22-object fingerprint is unchanged:
`b3b4447bc5ea3b2d4622cb10024fc965ff1f8952e64c4e0410da3e1a78c3ad4c`.
The author adds fresh/populated uppercase and mixed-case table/view/index cases.
The reviewer independently reproduces the original failure and verifies the
correction preserves the unknown record and does not bootstrap the family.

## Boundaries inspected

- Authenticated routing derives scope from the server, keeps explicit write
  intent and release admission locks, and rejects extra public authority fields.
- A saved decision binds the immutable job, context, claims, full journal
  snapshot, policy, capabilities and execution. Generic run admission cannot
  retrospectively acquire director lineage.
- The deferred request foreign key and final graph precondition keep source
  association and run insertion in one transaction. Exact retries return the
  original committed run, including after a lost acknowledgement.
- The optional measured-edit hook is private Python composition. Existing
  timing callers do not receive a new public permission or altered replay rule.
- The typed non-admission response requires the shared authority lock, the
  scoped terminal rejected slot, an absent run and no committed lineage record.
  A conflict after a committed run never becomes permission to start a new run.
- UI mutations retain the complete pending request before transport. Reload
  reads saved state, explicit retry keeps identity, storage failures stop writes,
  and account/workspace changes hide private state and unload media. The new
  imported-response page remains a technical preview of calibration footage.

## Reviewer execution

`tests/test_v3_director_lineage_review.py` adds three independent cases:

1. An uppercase orphan history family remains held and its data is preserved.
2. A real committed admission followed by a `Conflict` during acknowledgement
   cannot expose `ADMISSION_NOT_COMMITTED` or `safe_to_start_new`; an exact retry
   returns the original single run and association.
3. A decision expiring between the initial check and final graph transaction
   commits neither a run nor a source link.

The corrected focused gate ran these cases, the author's service boundary cases
and the real-WSGI DOM scenarios: **30 tests passed in 17.808 seconds**.
Command: `PYTHONPATH=tests python -m unittest test_v3_director_lineage_review test_v3_director_execution.DirectorExecutionTests test_v3_director_ui -v`.
The author separately ran 97 tests in 75.464s on original `005718e`, and a
26-test correction gate in 7.005s. Counts overlap and must not be added together.

The retained actual media belongs to original `005718e`, not the correction.
The reviewer rehashed all 12 indexed artifacts and all 262 recorded Git source
blobs, checked the source tree, independently counted the preview's 559 frames
at 30 fps, and decoded its video and audio. Index SHA256:
`ea0223ef33744164c93ac4d4d99f59c18a99e81ab62d8d99106e5c4bc91f8df7`.
The original source records identify two shots and reused video/audio revisions.
No new provider generation, factual support or creative-quality conclusion is
inferred from synthetic moving media and local speech.

## Remaining release limits

The new `v3_plan_lineage_*` family is deliberately not yet accepted by the
standalone deployment helper. Its populated restore fixture and independently
reviewed host/image allowance remain #76 release work. Existing old-family
fingerprints must not be rewritten to make this new family appear supported.

Actual browser layout, keyboard/assistive-technology behavior and media playback
remain unqualified; a repository DOM harness does not establish those results.
Complete pricing, provider entitlement, live director integration, representative
creative evaluation and owner production verification remain open.
