# Native managed-configuration refusal foundation (#76 / #146)

## Exact scope

Base is the local synthetic staging-preserving candidate
`76557444b5317072fd5c2ff0656997505eb10b81`, tree
`3fa8e1f2b2ab27ecf1c8c994c1870bf73d1606a8`. Its parents preserve staging
`05d7e2fad60735fbeaa889336b6d54552862b279` plus development
`da5daf2e9cab59117173eeb7daf9e979367faca8` and reviewed #164
`ba361371bf9efaab4768f27b0a358d82d8c1bcd6`; it is not a promoted remote ref.

Only ten refusal lines are added to actual `cutline.server.main`, plus the focused
test file and this document. No helper, admission algorithm, process manager,
Docker, Gunicorn, supervisor, paid path, schema or credential code changes.

## Refusal-only behavior

Before argument parsing, Store, SQLite/data creation, worker or listener startup:

- An explicitly present `CUTLINE_LIFECYCLE_MODE` must equal exactly `legacy`.
  `managed`, empty, wrong-case, whitespace and unknown values are rejected.
- Any other `CUTLINE_LIFECYCLE_*`, any `CUTLINE_MANAGED_*` or any
  `CUTLINE_READER_*` variable is rejected merely by presence, even if its value is
  blank or `0`. This includes incomplete, contradictory and apparently complete
  configurations. Unknown names in these reserved families also fail closed.
- Rejection is exit 2 through argparse with the fixed reason
  `MANAGED_LIFECYCLE_UNAVAILABLE`. No configured values are printed. The error
  explicitly warns not to remove controls on an activated host.
- Absent reserved controls, or exact `CUTLINE_LIFECYCLE_MODE=legacy` alone,
  preserves current unactivated legacy startup. Existing `CUTLINE_ADMISSION_LOCK`
  is not reserved by this check and keeps its existing behavior.

**No environment value grants managed authority.** There is no successful managed
mode, private-FD listener, host grant, policy read, managed Store open or fallback
implementation in this increment. Names reserve a refusal boundary, not a stable
positive managed protocol contract.

## Executed native subprocess evidence

`tests/test_native_lifecycle_refusal.py` invokes actual
`python -m cutline.server --data <disposable-path>` in separate processes. A
fixture `sitecustomize` observer is installed before module import, not patched
into main after import. It detects SQLite connection, data-directory creation,
socket creation, worker start and descendant dispatch. Refused configurations
produce no such events, create no absent data root, and leave existing fixture
files byte-identical. Poison control values are absent from stderr.

The preserved existing fixture uses actual `runs`, `steps` and `budget_records`
schemas: one held run, one accepted fictional operation with 24 units exposure,
and one uncertain fictional operation with 10 units reserved. Refusal leaves
all rows and receipts unchanged. These are synthetic rows, not real provider
operations, charges or production recovery qualification.

Legacy-positive probes allow the real Store/Studio construction and stop at the
first attempted socket creation with the intentional fixture exit code 77,
before any actual listener or worker. Absent mode and explicit legacy both
preserve the exact rows and current admission behavior.

An additional author baseline parity run uses clean exact baseline and candidate
checkouts against cloned fixtures while the same admission EX is held. Four
actual CLI processes (baseline/candidate × absent/legacy mode) produced identical
return code, event sequence, stdout, stderr and paid-row snapshots. Each observed
one existing-data mkdir attempt, seven SQLite entries and the stopped socket
boundary, with no worker or external dispatch. This deliberately preserves the
old unmanaged path; it is not evidence that unmanaged startup became protected.

Reproduction:

```sh
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p test_native_lifecycle_refusal.py -v
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p test_reader_startup_boundary.py -v
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p test_lifecycle_services.py -v
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p test_paired_readiness_fixture.py -v
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p test_worker_supervisor.py -v
```

Exact results, hashes and baseline parity command/script are preserved in the
sibling freeze manifest. No full-suite, hosted CI, image or ARM result is claimed.
The prior #167 test that deliberately supplies a reader hint and expects native
Store access is superseded for explicit managed controls; its no-configuration
native gap remains. Do not blindly repin old negative expectations to keep a
changed behavior green.

## Mandatory separate host launch/fallback floor

**Default absence is not a security boundary for an activated host.** Removing
these variables, selecting `legacy`, calling Studio/Store directly, using an
older image, or using another entrypoint can still take the unactivated path.
This small change cannot determine whether a host or restored volume has already
activated a managed reader policy. It does not claim otherwise.

Before any positive managed startup is enabled, a separate protected host floor
must persist activation outside the mutable/restored data volume, require a
qualified immutable candidate/entrypoint, reject missing/stripped policy controls,
and apply identically to incoming, same-image retry, compatible fallback and
restore paths. Host-owned identity/generation/digest and lock/mount provenance,
outer release exclusion, private candidate-bound control acknowledgement, explicit
START, SH-protected authority and Store/recovery, drained cleanup and abort/fallback
qualification remain required. A public HTTP health response must not substitute
for that authority.

The future positive adapter must replace this unconditional refusal only after
that paired contract and its tests exist. There is intentionally no toggle that
can bypass it now. Current staging/native managed activation and promotion remain
NO-GO. No remote write, merge, staging/production action, live host, externally
usable credentials or paid provider call was made.
