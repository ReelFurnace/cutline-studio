# Independent review: corrected legacy acceptance recovery

Review date: 9 December 2026 (Asia/Kolkata).

**Reviewed source:** `f99e3bdad96f0afbe834771684ea55c96a24372a`.

**Verdict: no blocking finding in the corrected cooperative-polling scope.**
The initial-acceptance crash defect reported against `7a31f17` is fixed in this
tree. The new insertion guards also prevent SQLite replacement from deleting
and recreating recovery rows behind the existing update/delete guards. This
verdict supports development/staging integration of this increment; it is not
production qualification or approval for paid provider access.

The independent reviewer inspected `engine.py`, `legacy_polling.py`, relevant
production `Live` adapter paths, the integrated `Store.resume` hook, the new
acceptance regressions and the practical-limit documentation. The reviewer did
not modify implementation. The inherited money writer fence was originally
authored by this reviewer and needs another reviewer's approval; this report
does not independently approve that separate implementation.

## Original crash defect is closed

`RecoveryCursor.accept` now changes the step to accepted, writes the original
receipt/pin-bound cursor, and saves the initial provider observation in one
SQLite transaction. Interpretation happens after that transaction commits.
`Engine.stage` replays a pending saved observation before performing a provider
read. A known receipt therefore no longer commits separately from the only
copy of an initial file URI or inline result.

The independently authored probe interrupts the actual transaction immediately
after it commits `dispatching` to `accepted`. It exercises **unmodified
`Engine.run`**, including real original-key resolution, and restarts through
`Engine.serve`. Other saved stage outputs and media validation/rendering are
explicit offline fixtures; this is a recovery/control-flow test, not real media
quality evidence.

Two variants pass:

| Case | Independent observation |
| --- | --- |
| Initial-only file URI | The journal is consumed before network access. A later completed interaction omits the URI, yet the saved URI still leads to one Files check and one download. The real run reaches review without another submission. |
| Initial inline bytes | After the same post-commit crash, the journal restores the bytes and the real run reaches review with zero subsequent provider reads or downloads. |
| Current workspace key changes after acceptance | Both variants retain the original run key/model pins. The URI variant's reads use the original key even after a different current key is saved. |
| Spending and receipt retention | Each variant keeps one shot-1 receipt and one purchase record per previously seeded stage: nine total records and 146 cents of fixture exposure. There is no duplicate purchase or automatic release. |

The implementation's independent transaction-failure regression also verifies
the other side of the boundary: if acceptance journaling fails before commit,
the step remains dispatching with its original reservation. Restart holds the
uncertain outcome and does not submit again.

Malformed, unserializable and oversized initial observations retain the known
receipt and exposure, with a capture-error marker when necessary. They hold for
reconciliation. The journal is immutable, bounded to 45,000,000 ASCII JSON
bytes, SHA-256 checked, and omitted from public run output. These are
conservative recovery outcomes rather than evidence of a zero-cost rejection.

## SQLite replacement does not reset history

SQLite's default `recursive_triggers=0` can allow `REPLACE` to remove a
conflicting row without firing a delete trigger. The corrected helper adds
`BEFORE INSERT` collision guards for each table's declared identity and rowid.
Exact schema validation requires these guards.

The independent probe first creates an accepted operation and consumes a real
mocked read, so the cursor has nonzero counters. With recursive triggers still
disabled, it tries both `REPLACE` and `INSERT OR REPLACE` on all three tables
using each of `rowid`, `_rowid_` and `oid`. For the cursor and journal, attempted
replacement supplies a different receipt; for the cursor it also tries to
reset lifetime and window counters to zero. All 18 attempts abort. Full row
snapshots, receipt, counters and spending exposure remain unchanged.

The implementation's regressions separately cover conflicts on the declared
primary keys. A missing insertion guard is also rejected by strict schema
validation: the independent probe drops that guard only in disposable data,
calls the actual `Store.resume`, and confirms its queued-state update rolls
back. The run stays held and its previous recovery window remains intact.

This establishes the normal SQL-writer invariant. It does not claim to resist
an administrator intentionally rewriting database schema and data together.

## Read budgets, restart and scheduling

The independent limit probe drives real `Engine.tick` provider stages through
exactly 60 interaction reads, 12 Files reads and 3 download attempts. Each next
attempt holds before contacting the mocked provider. Calling the integrated
`Store.resume` reopens window 2 and clears only per-window counters; lifetime
counts of 60/12/3, the original receipt and 56-cent exposure remain.

The focused suite also includes actual `Supervisor.serve` scheduling coverage:
a pending accepted legacy operation does not prevent a healthy legacy
workspace and an actual V3 worker claim from progressing. Read-intent crashes,
backoff persistence, changed pins, interrupted inline publication, malformed
media locations and action eligibility remain covered by the frozen suite.

## Verification record

Independent focused suite on the exact source above:

```text
python -m unittest -v test_legacy_acceptance_capture test_legacy_cooperative_polling test_run_actions test_provider_failures test_budget_contract test_worker_supervisor
Ran 69 tests in 11.024s
OK
```

Additional independent probes:

```text
PYTHONPATH=tests:. python docs/v3/review_evidence/legacy_polling_correction_probe.py -v
Ran 5 tests in 1.541s
OK
```

The executable probe is retained at
[`review_evidence/legacy_polling_correction_probe.py`](review_evidence/legacy_polling_correction_probe.py).
Unlike the earlier forensic script, it asserts the corrected desired behavior,
not the presence of the original defect. All provider responses and media bytes
are synthetic fixtures; networking is mocked or explicitly forbidden. No real
provider was contacted and no deployment was performed.

## Release limits that remain open

- The real action/`Engine.run` path still requires the original key for an
  accepted step, even when matching inline bytes are already owned locally.
  This documented limitation remains; this review tests successful recovery
  with the original pinned key still available, including a changed current key.
- The socket timeout is not a strict killable wall-clock/DNS deadline. Script,
  narration, media decode and render can still occupy their own synchronous
  operation. These tests establish yielding between provider units, not a
  production latency guarantee.
- Earlier undeployed prototypes of the helper schema are rejected intact by
  exact-schema validation. No migration that silently resets their history is
  introduced. Retention/deletion and deployment compatibility need their own
  release checks.
- This changes legacy scheduling and recovery, not the fixed-format legacy
  creative plan. Dynamic generation, real provider qualification, human video
  review and the remaining production gates stay separate.
