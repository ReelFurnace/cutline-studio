# Independent review of durable quality-history correction

Reviewed implementation: `176f5e4dc246ef566d9ff241f869aaab3f1e21d1`.
Previous implementation: `bcb57510e4585f46c6147953e2fa990c6354b297`.
Original independent findings/probe: `46a8e998`,
`docs/v3/durable-quality-service-independent-review.md` and
`docs/v3/review_evidence/quality_service_boundary_probe.py`.
Date: 9 December 2026 (Asia/Kolkata).

**Verdict: the reported persistence-integrity blocker is corrected.** No new
promotion blocker was found within this correction's scope. This approves the
review-history correction for integration and hosted CI, not production release,
creative acceptance, or completion of #92.

The reviewer did not implement this service or its correction. Review work used
a separate checkout at the exact implementation revision. Only this report and
independent regression tests were added; implementation files were not changed.

## What was checked independently

The original probe used ordinary `Store.tx` writes with SQLite's
`recursive_triggers=0`; replacement insertion silently bypassed UPDATE/DELETE
guards in all four review tables. A forged verdict and matching checksum could
then return acceptance despite missing source context and synthetic media.

The corrected service adds `BEFORE INSERT` collision guards. These cover the
logical primary key, each alternate UNIQUE key, and the physical rowid. They
abort before SQLite can perform REPLACE's implicit deletion, independent of
whether recursive DELETE triggers run. The exact reviewed schema is checked on
every service transaction; missing guards cause a hold, not recreation.

The new independent suite performs **35 refused replacement statements** while
ordinary guards remain installed. It catches errors inside transactions and
then commits those transactions, checking statement atomicity rather than
relying on an enclosing transaction rollback to hide damage.

| Probe | Observed result |
| --- | --- |
| Original four-table attack, using both `REPLACE` and `INSERT OR REPLACE` | All eight attempts refused; exact rows and schema unchanged; forged acceptance never returned |
| One insert colliding with one row's primary key and another row's UNIQUE key | Both replacement spellings refused for sessions, evidence, and decisions; neither victim removed |
| Fresh logical IDs with colliding `rowid`, `_rowid_`, or `oid` | All 18 combinations refused; hidden physical keys do not bypass logical guards |
| Multi-row insert whose first row is new and second row collides | Entire statement aborted; first row absent; enclosing connection remains usable and history unchanged |
| Normal creation and exact session/evidence/submission retries after attacks | New append succeeds; retries return the same retained records without duplicate writes |

These probes concern the application's persistence contract. Review endpoints
do not expose arbitrary SQL, so the original finding was not a remote SQL
injection or proof that a request body could alter history.

## Saved decisions must agree with their evidence

Saved verdict retrieval now reconstructs the assessment from the original
bounded submission, exact saved binding, and scoped evidence. It checks the
submission digest and request identifier, then compares the complete derived
decision with the retained decision. A changed decision plus a freshly computed
checksum is insufficient.

Independent damaged-backup probes temporarily removed one UPDATE trigger,
changed disposable rows, and restored its exact SQL before reading. These are
deliberately stronger corruption probes, separate from the ordinary-writer
replacement tests; they do not claim a public endpoint can remove guards.

- A forged passing/accepted/production-qualified decision with a recomputed
  digest returned `REVIEW_HISTORY_HOLD` from session retrieval, history retrieval,
  and exact submission replay.
- Coordinating that forgery with a changed binding and a new binding digest
  still returned `REVIEW_HISTORY_HOLD`. Changing unknown factual intent to
  fiction, asserting a complete source map, and removing holds cannot remove
  the service's required source-context constraints.
- Changing complete-playback evidence to a one-frame temporal segment, with
  recomputed evidence and request digests, could not retain an older passing
  motion assessment. The service re-derived the affected gates and held the
  inconsistent saved decision.
- A populated database in the previous shape, with all four new insertion
  guards absent, returned `REVIEW_SCHEMA_HOLD` on construction and reads/writes.
  Exact rows and schema remained unchanged; no silent schema reset or history
  deletion occurred.

The binding requires unknown factual intent, required nonfiction assessment,
an incomplete source map, and the source-context/promotion holds. Evaluation
also explicitly denies overall acceptance when source-context or synthetic
media holds apply. Consistent synthetic test self-attestations therefore remain
inconclusive and cannot become production approval.

This is not a signature scheme against an administrator who can rewrite every
input, output, database, and application file. It verifies the application's
append-only contract and rejects the demonstrated inconsistent restored history.
Current-artifact revalidation and explicit source-context holds remain additional
boundaries on acceptance.

## Earlier boundary observations remain intact

The original report's two other independent probes were repeated on corrected
source:

- Two partial caption-comparison records spanning the export do not create a
  required full comparison. Caption accuracy remains inconclusive with
  `CAPTION_COMPARISON_REQUIRED`.
- An exact evidence POST after open-session expiry returns
  `REVIEW_SESSION_EXPIRED`. GET preserves the original evidence under a hold;
  expiry does not erase history or authorize a new write.

## Execution evidence and limits

Independent test command:

```sh
PYTHONPATH=/workspace/scratch/29c524217619/cutline-test-deps:tests \
python -m unittest test_v3_review_service_correction_review -v
```

**All nine independent tests passed in 28.073 seconds; exit 0.** The run used the
exact corrected implementation and final regression assertions above. It uses
actual local MP4/timeline/caption artifacts
from the repository fixture utilities with socket creation denied. Playback and
rating attestations are synthetic test declarations; no human viewing or real
creative assessment is asserted.

The implementation author's frozen-head service/rubric run separately reports
44 passing tests in 46.008 seconds. That is supporting author evidence, not
counted as the nine independent tests above.

No provider requests, network calls, paid purchases, external messages,
deployments, or production qualification occurred. The service retains its
authenticated-account self-attestation limit: a shared owner account does not
prove a distinct human reviewer or that playback was watched. Reviewer UI,
calibration, trusted factual context/source maps, and later role/quorum work
remain outside this correction.

The deployment helper still requires a separately reviewed version/shape
allowance for the `v3_review_*` family. This review does not override that hold or
authorize old-history recreation. Do not close #92 or the production-release
gate from these persistence tests.
