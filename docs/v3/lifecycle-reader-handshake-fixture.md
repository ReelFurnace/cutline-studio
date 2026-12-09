# Synthetic lifecycle / reader-authority handshake (#146 + #76)

Base for the isolated candidate: #161
`570a24709d24978681726f30abca4d9110dffc30`.
Separately inspected published development:
`5ca90601721bf7120bd51a0d8d1d6def097a9a69`.

This adds a tools-only protocol model, deterministic integration tests and this
document. **No default server wiring, host protocol activation, mount,
Gunicorn implementation, deployment, paid call or production operation.**
All harness roots must be explicitly marked disposable fixtures.

## Progress beyond the snapshot-only checker

The new fixture uses actual Linux flock locks and thread-safe lifecycle state.
It holds a shared release lease for the entire Store-construction or mutation
callback, not merely while checking metadata. The existing #161 authority
checker runs inside that lease. A cooperating host's exclusive lease cannot
overlap that callback. The authority snapshot stays pinned across callbacks.

A second exclusive lock is retained by the single lifecycle owner until its
active callbacks drain. It is separate from the short-lived release lease.

- `begin()`: acquire owner without touching the Store; state becomes waiting.
- `status()`: distinguish control-ready (owner alive) from mutation-ready.
- `poll_startup(open_store)`: nonblocking release-lease acquisition; validate
  authority then call the real fixture Store constructor under the same lease.
- `mutate(callback)`: verify ownership and stable lock identity, take release
  lease, revalidate pinned authority, then execute one controlled callback.
- `quiesce(timeout)`: reject new callbacks first; retain ownership while any
  callback remains. Timeout does NOT make the old process safe to replace.
- `host_exclusion(root)`: synthetic host writer must take the same release
  lock exclusively. It never creates or replaces either lock file.

Unexpected authority/operation failure enters a failed global lifecycle state;
there is no automatic retry, receipt reconciliation or per-run repair.
A missing/unsupported floor fails before the real Store/SQLite/recovery boundary.
Missing lock configuration is not automatically bootstrapped.

## Two-phase boot resolves the existing startup deadlock

The current deployed-helper source holds the admission/release gate exclusively
while starting a candidate and waiting for database-backed health. If a new
runtime correctly requires a shared lease before Store, preserving that exact
order would deadlock until the host health timeout.

The bounded successor protocol must distinguish:

1. **Control-ready:** the candidate owns the lifecycle lock and can participate
   in the protocol, but has not opened Store. This is NOT application readiness,
   database readiness or evidence that its authority is compatible.
2. **Data/worker-ready:** after the host releases its exclusive release gate,
   the candidate acquires a shared lease, validates authority, constructs Store
   and finishes the qualified lifecycle startup.

The harness proves that while host EX is held, repeated startup polls return
waiting without opening Store; once EX is released the same owner can proceed.
It does not introduce an HTTP readiness/admin endpoint.

## Concrete coordinated integration sequence

These are proposed changes, NOT actions performed by this fixture:

1. Keep the host's outer release mutex across the entire deployment. It is
   distinct from the short-lived admission/release gate.
2. Under the existing drain/idle/receipt and protected-epoch requirements,
   quiesce the previous lifecycle owner and ensure it has exited before an
   incompatible successor can own the volume. Retain paid-off activation.
3. The host validates exact immutable incoming/fallback image capabilities,
   persists the durable safe recovery target and monotonic authority floor,
   preserving budget/asset epochs and all provider receipt holds.
4. Under release EX, start a candidate that can acknowledge control-ready
   without opening data. Qualify a bounded **nonpublic status-only process
   channel** with #146; do not expose an admin API. The acknowledgement must be
   tied to the actual candidate/process, not stale status from a previous boot.
5. After control acknowledgement, release the admission gate while retaining
   the outer deployment mutex. Only then require database/application readiness.
6. If data readiness fails, quiesce/stop the failed candidate before considering
   fallback. Fallback must satisfy the still-active authority floor; otherwise
   retain the capable stopped target and require forward repair.
7. Same-image validation must also avoid waiting for shared-lease-dependent
   health while holding release EX. A same image is not a compatibility bypass.

The authority file may be replaced atomically, but **lock inodes must stay
stable**. Both host and runtime need a protected, verified mount/source contract.
The fixture checks ordinary lock replacement before callbacks, but does not
qualify actual mounts or defend against an administrator bypassing the protocol.

## Where to combine with #146/#76

- #146 owns one application factory and lifecycle object, not a second
  Supervisor. Integrate these state/lease boundaries there before Store,
  Studio, account maintenance and worker creation. Initial pre-Store
  construction and every later tenant/workspace Store resolution require
  coverage, including GET and management paths.
- `cutline/worker_supervisor.py` remains the generation-dispatch owner behind
  that lifecycle. The new coarse lifecycle owner must be composed with its
  existing locks, not replace them or permit a second generation owner.
- `cutline/v3/worker.py` recovery-before-claim mutations must execute under the
  same guarded lifecycle lease; do not only guard provider dispatch or version
  parsing after recovery.
- `deploy/node404/deploy-cutline` needs the coordinated two-phase handshake
  and bounded failure/fallback sequence above. Existing image-switch code is
  not changed here.
- Dockerfile/process-manager and workflows must qualify the final exact
  implementation for non-root/read-only execution and each supported
  architecture. Do not advertise V2: current contracts remain V1-only.
- Root-owned authority writer, monotonic policy, mount verification, managed
  exception mapping and external-operation restore reconciliation remain
  #76 work. No snapshot or lifecycle lock is an external receipt ledger.

## Executed evidence

```sh
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p test_lifecycle_handshake_fixture.py -v
# 15 passed in 0.599s
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p 'test_reader*.py' -v
# 25 passed in 0.276s
```

The 15 tests cover unsupported/missing/weakened authority; no Store/SQLite or
recovery on refusal; host-exclusive waiting boot; Store callback exclusion;
stale authority after host update; duplicate owners in-process and across an
actual subprocess; cancellation before Store; active callback vs host write;
drain timeout retaining ownership; replacement after drain; changed lock inode;
callback failure with no automatic retry; unmarked/missing fixture setup; and
actual kernel lock release after killing a disposable control-owner process.

An actual V1 graph/worker receipt fixture runs recovery under the shared lease,
retains its original accepted receipt and creates zero paid budget records. A
second interrupted local attempt remains running when host EX refuses the
mutation callback, then becomes interrupted with its node pending only after
leased recovery executes.
The 25 existing checker/startup tests retain their explicitly limited evidence,
including their snapshot-to-mutation counterexample outside this cooperative
lease model.

The real fixture child process has no server, provider transport or network
work. No actual application listener is started. Only its own local process is
terminated in the forced-exit test.

Source comparison: Store, Supervisor, V3Store and V3Worker files are identical
between the exact #161 base and inspected development. server.main AST is also
identical; development's separate frontend routes/imports differ. This is not a
claim that the full combined development tree was exercised.

## Limits and stop/go gates

This is a cooperative synthetic protocol, NOT production rollback proof:
historical readers that do not use these locks are not fenced by this harness.
Host/image capability enforcement must prevent those readers from being
launched. Uncooperative/root writes, deleted/replaced lock inodes during an
already-running callback, fork/preload descriptor inheritance, signals during
actual provider activity and arbitrary callback cancellation are not qualified.

The drain timeout only bounds waiting by the caller. It does not interrupt
callbacks or prove a maximum provider/render duration; a timeout keeps the
owner locked. Forced termination/restart of a control-only fixture does not
prove safe recovery of every in-flight production operation.

No managed authority writer, mount/protocol activation, actual container boot,
incoming/fallback/same-image rollout, data-only restore predating provider
acceptance, Gunicorn factory, public readiness route, full application suite or
ARM64 image gate was run or implemented. Those require the composed candidate
and independent review. Keep #76/#146 and staging/production gated.
