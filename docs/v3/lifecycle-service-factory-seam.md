# Unactivated real-service lifecycle factory seam (#146 / #76)

## Exact composition and status

Base: published development `6eda05f4247bee7dd5a20584d6119269194edc4b`.
The local evaluation additionally uses these **unchanged prerequisite overlays**:

- #161 `570a24709d24978681726f30abca4d9110dffc30`:
  `cutline/reader_authority.py`, SHA256
  `ee8df5e865e5ddb6ee09141467358246b8d08d1f2347f78d5d658c125d5994fc`.
- Independently reviewed synthetic handshake:
  `tools/v3_lifecycle_handshake_fixture.py`, SHA256
  `8e2673930cae34dead04dbea91bff241bf4544bb3d75704c2b8282cfd35c82c5`.

These are dependencies, NOT modifications or copies included in this patch.
This is a source-only candidate, **not independently publishable/testable against
bare development**: its tests import both dependencies. Compose the exact reviewed
#161 and handshake source (or verify byte-identical dependencies on the intended
stacked base), then apply only the three-file candidate and rerun verification.
Do not silently include, overwrite or replace dependency content from another lane.
A clean three-file patch alone does not establish a qualified combined tree.
The new files are `cutline/lifecycle_services.py`,
`tests/test_lifecycle_services.py` and this document.

**Managed activation is deliberately unavailable.**
`create_managed_lifecycle` always raises
`PAIRED_HOST_LIFECYCLE_CONTRACT_UNIMPLEMENTED`; no environment switch, marker or
injected dictionary enables it. The module is not imported by server.main,
Docker, CI or a process-manager entry point. No existing tracked source changed.

## Substantive service composition

The explicitly isolated fixture builder composes the actual application
services rather than a second synthetic Store callback:

1. Acquire the reviewed binding's lifetime owner for control readiness.
2. While host release EX is held, report waiting and do not construct services.
3. Under a shared startup lease: construct the real existing Store, Studio and
   Supervisor, acquire the Supervisor's original worker fence, then bootstrap
   its existing admission index.
4. Retain that original worker fence for the service lifetime.
5. Invoke the existing Supervisor.cycle and account-maintenance method under
   separate short release leases. Nonblocking per-method locks skip overlapping
   cycle/maintenance calls; no scheduling threads are created. This is defensive
   single-flight, not multi-thread/process-manager qualification. No parallel
   generation implementation exists.
6. Wrap all WSGI methods, including GET and workspace resolution, in a lease
   spanning dispatch, lazy response iteration and iterable.close().
7. Drain active leases, then close the original worker fence **before** the
   lifetime owner can be released. A failed finalizer retains the owner.

The fixture binds the lease driver to the same exact isolated root and release
gate. Paid/public features must explicitly be off, data must already exist at
a nonsymlinked fixture path, and the root must carry the disposable marker.
The existing-data check is repeated inside the startup lease before Store imports
or construction, catching replacement between factory creation and service poll.
This is not protection against a hostile actor changing paths without respecting
the release protocol; stable mount/path provenance remains a managed-host gate.

No listener, background thread, scheduling loop or process configuration is
created by the seam. Readiness explicitly reports that services may be
constructed while listener_started, worker_loop_started and managed_activated
remain false. A real /healthz response proves only that delegated request,
not continuous generation-worker readiness.

## LeaseBinding integration interface

The future trusted managed binding must implement:

- `begin()` and `status()`: exclusive process/lifecycle ownership and truthful
  control-ready vs mutation-ready state.
- `poll_startup(callback)`: callback runs only under the release lease and
  validated authority; busy host EX returns waiting without Store.
- `mutate(callback)`: retain release lease and pinned authority through callback.
- `operation()`: context manager retaining that lease through full streaming
  request consumption and close.
- `drain(finalizer, timeout)`: reject new work, wait for active leases, retain
  lifetime ownership while finalizer runs, and unlock only after success.
  Timeout/finalizer failure must not release an active or incompletely closed
  owner.

The fixture reference binding extends the reviewed kernel-lock protocol to
exercise streaming contexts and cleanup-before-unlock. It is a test adapter,
not the missing managed implementation. The paired host contract, trusted
identity/generation policy, mount provenance and stable lock inodes must be
implemented and reviewed separately.

## WSGI correctness correction

Author review and independent QA identified the same self-iterator corner case:
`yield from iterable` can invoke its close on GeneratorExit, followed by a
second explicit close in finally. The final seam uses an explicit for-loop and
one finally-close. Regressions cover a self-iterating response's early close
exactly once under the lease, plus close failure releasing the active lease
while retaining the failed lifecycle owner until quiesce. A generator not yet
iterated has no application/lease effect when closed.

Acquired worker-fence cleanup is recorded before admission bootstrap. If bootstrap
and its initial cleanup both fail, the handle remains available to a later drain;
failed cleanup cannot release the lifetime owner. Only successful cleanup clears
the handle. The regression retains the real worker lock across both failures.

## Executed evidence

```sh
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p test_lifecycle_services.py -v
# Final corrected candidate: 21 passed in 1.521s
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p test_worker_supervisor.py -v
# Existing unchanged Supervisor regression suite: 9 passed in 12.530s
```

The final 21-test log supersedes earlier focused counts. It includes independent
QA corrections for self-iterator close, deferred data-path replacement and
bootstrap-plus-cleanup failure, plus overlapping worker/maintenance calls.
Supervisor source and existing process/thread behavior were not edited.

Coverage includes:
- hard-refused managed activation before any Store/thread;
- unsupported authority before real Store/SQLite/Studio;
- host-exclusive boot/control readiness without service construction;
- actual Store/Studio/Supervisor and admission bootstrap under lease;
- duplicate owner preventing another Store/Supervisor;
- actual /healthz and authenticated /api/workspaces GET delegation;
- streaming request and close exclusion, unstarted iterables and cancellation;
- real empty-fixture worker cycle and account maintenance under short leases;
- stale authority blocking GET, worker and maintenance before application code;
- worker-fence release before lifetime-owner release;
- failed bootstrap releasing the worker fence while retaining lifecycle owner;
- finalizer failure retaining ownership until cleanup can complete;
- no Store construction after cancellation while waiting;
- data-path replacement between control creation and startup refuses pre-Store;
- overlapping worker/maintenance invocations skip without re-entering mutable services;
- bootstrap plus cleanup failure preserves both worker lock and lifecycle owner
  until repaired cleanup succeeds.

The seam creates no threads or listener. Tests create explicit fixture threads to
exercise overlapping calls; the existing Supervisor suite uses its established
disposable serve/thread fixtures. No production account,
provider, network endpoint, deployment, ingress or remote write was used.

## Mandatory next gate, not an owner setting

Do not wire this seam into default startup merely because these tests pass.
The current helper retains exclusive admission while awaiting DB-backed health;
a correct pre-Store shared lease would conflict with that sequence.

The paired managed increment must:
1. Retain the host's outer release mutex, drain/stop the old lifecycle owner and
   preserve all queue, receipt, budget, asset and paid-off holds.
2. Persist/validate a qualified immutable image target and protected monotonic
   reader policy outside the data volume.
3. Support bounded, candidate-bound nonpublic control acknowledgement before
   Store; then release the admission gate before waiting for data/worker health.
4. Supply the actual LeaseBinding with stable verified locks, trusted runtime
   policy and global authority-failure handling. Do not expose an admin API.
5. Start exactly one designated generation/maintenance lifecycle; preserve
   existing poll/backoff intervals, request behavior and stop semantics. This
   seam intentionally does not choose Gunicorn or thread/process settings.
6. Qualify startup failure, drain timeout, forced exit, duplicate generations,
   every tenant/workspace Store path, incoming/fallback/same-image rollout,
   data-only restore, both supported image architectures and original receipts.
7. Run complete route/HEAD/range/auth and real process-manager acceptance.
   The fixture binding's conservative exception policy is not a qualification
   of production request-error handling.

No managed writer/mount/protocol activation, installed process factory,
historical-reader enforcement, new V2 language, full suite, live startup,
Gunicorn migration, image rollout or production readiness is claimed.
#146/#76 and staging/production remain gated.
