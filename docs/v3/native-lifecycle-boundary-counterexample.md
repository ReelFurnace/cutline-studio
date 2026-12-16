# Native lifecycle boundary counterexample (#76 / #146)

## Status and exact sources

This is **negative evidence**, not a managed startup implementation or acceptance.
The five passing tests demonstrate that native startup is still unqualified.
Only this document and `tests/test_native_lifecycle_boundary.py` are new.

- Development commit: `da5daf2e9cab59117173eeb7daf9e979367faca8`.
- Development tree: `448c14c422ad54f748a93a9bdcf07886447968ac`.
- Actual `cutline/server.py` SHA256:
  `e70e000b0d4a3ab3c7d07454f0bd6519cd207250901116de202649677c62e7a0`.
- Actual `deploy/node404/deploy-cutline` SHA256:
  `8c9bc3b8f116ffa02d4ddb7d7066a32948790c549fd7355d4bdda58ccdafdd9d`.

The harness deliberately refuses different source bytes. Do not loosen these pins
just to obtain green tests; a changed native implementation needs a new review of
which negative expectations should be retired/replaced by positive acceptance.

The separately documented stack is #158 `7ca55e513bc3b13724626b8260c91d7e37d9b92e`,
#161 `de94311621ddffebf8654536f731013f42ce7204`, and #164
`5968acb6cbbb0ecc172c5e46d9ff98fc4dba398a`. None is overlaid here. This exact
development checkout does not inherit their checker/seam, and those PRs' green CI
is not native production qualification. In particular, #164 deliberately refuses
managed construction and adds no default entry-point wiring.

## Reproduction and executed results

```sh
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p test_native_lifecycle_boundary.py -v
# 5 tests passed in 2.197s
```

Each subprocess is bounded by a 12-second timeout, uses a fresh disposable root
and marker, and receives a cleared environment with paid/public features disabled.
The parent clears inherited settings as well. A child audit hook rejects socket
operations and descendant processes; parent socket creation is denied. The actual
tracked helper is loaded only to execute `exclusive_admission` against the
synthetic lock. Its command/write helpers are trapped. No Docker/deploy/switch,
real host mount, credential, network listener, provider or live account is used.

### 1. Native main mutates before compatibility/admission readiness

The parent holds the actual helper's exclusive lock on a disposable file while a
separate Python process calls the actual `server.main` and real Store/Studio
constructors. Transparent instrumentation counts real SQLite connections and
executed CREATE/INSERT/UPDATE statements; no Store/Studio result is substituted.
The real application admission context returns `False`, but native main ignores
that result and continues to `make_server`, which is trapped **before** a listener
is created. Worker thread starts are also trapped.

Two cases reproduce the gap:

- Missing authority, initially absent data: a real SQLite Store is created while
  the parent still holds EX.
- A data-only restored disposable copy with an unsupported `cutline.execution.v2`
  authority document: native startup opens it, executes mutating SQL and reaches
  the same listener boundary without reading the authority file. A synthetic
  retained-row sentinel survives. This is not a real provider receipt, proof of
  paid recovery, or restore acceptance.

`CUTLINE_READER_AUTHORITY` is intentionally an unsupported hint, not a claimed
native configuration interface. The second case does not imply an execution-V2
schema exists or is safe: it demonstrates no native authority consumption at all.

Exact source boundary: `cutline/server.py:731` (`main`), the Store constructor
before the startup admission context, and the context's unused result. The AST
check confirms this ordering against the pinned source. A missing pre-Store
refusal is a release blocker for managed reader-policy enforcement, not a claim
that current explicit paid-request admission is absent everywhere.

### 2. A naive strict shared pre-Store gate conflicts with rollout health

Separate real child processes use the actual `server.admission_lock`: they report
`False` while the helper holds EX and `True` after it releases. No Store is opened
by this control. It is kernel flock interoperability evidence on an ordinary
fixture file, not container mount or process-manager qualification.

The exact helper AST establishes that its different-image `deploy` branch invokes
`switch` inside `exclusive_admission` (`deploy/node404/deploy-cutline:607`).
`switch` invokes `verify` for incoming and compatible fallback paths
(lines 500 and 517), before returning to release that context. Neither switch
path explicitly drops the lock. **Same-image verification is different:** its
read-only idle check uses EX but its later `verify` calls are outside that inner
context. The test preserves this distinction rather than claiming every health
probe is under EX.

This source boundary plus real lock control demonstrates why simply placing a
strict SH gate before Store would prevent data readiness while different-image
host verification retains EX. We do not execute full deploy/switch, wait through
the real health deadline, or claim a demonstrated production deadlock. The actual
native main currently proceeds because it ignores the denied SH result.

## Next coordinated acceptance slice

A positive managed path requires a paired change, not an environment flag:

1. Keep the outer host release mutex; drain/stop the old lifecycle owner and keep
   all queue, spending, receipt, asset and paid-off guards intact.
2. Validate/persist the qualified image and protected monotonic reader policy
   outside the restored data volume before any candidate opens Store.
3. Start a single candidate-bound control-only owner while host EX remains held;
   its control acknowledgement must not depend on Store, workers or DB health.
4. Release the inner admission EX only after that acknowledgement, keeping the
   outer release mutex. Candidate obtains its SH lease, validates policy, and
   constructs Store/recovery/services under the lease.
5. Verify data/worker readiness afterward. Specify abort, timeout, same-image,
   compatible fallback and no-compatible-fallback paths; never reopen an old
   reader merely because its health endpoint responds.
6. Add actual process/managed-mount acceptance for concurrent owners, stale
   generations, restore-before-open, killed startup, bounded drain and original
   receipt/reservation preservation before activation.

This increment changes no active helper, entrypoint, runtime, worker, CI or
configuration. It does not qualify immutable image identity, out-of-volume policy,
mount replacement races, old readers, full receipts, Gunicorn, staging or
production. No merge/push/deployment or paid call was made. #76/#146 remain gated.
