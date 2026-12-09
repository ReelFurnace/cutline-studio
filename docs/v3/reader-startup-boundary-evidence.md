# Standalone reader-startup boundary evidence (#76 / #146)

Base: exact synced #161 `5f774e1c6659d4fe0393825d77e54b021a1e679a`,
stacked on #158 `7ca55e513bc3b13724626b8260c91d7e37d9b92e`.

## Status and scope

This increment adds one test module and this document. No application, host,
image, workflow or runtime entrypoint changes. It is integration acceptance
evidence, NOT an installed startup fence or a qualified rollback implementation.

The test-only `_fixture_startup` composes the real #161 authority checker,
snapshot recheck and existing `cutline.server.main`. It is explicitly not
importable production policy or a replacement lifecycle owner.

On rejected authority, traps prove no Store, Studio, Supervisor, listener,
SQLite connection, recovery method, subprocess or directory-creation boundary is
crossed. Missing trusted configuration fails rather than inferring policy from
environment hints or the authority document. Missing files are never created.
Incompatible execution V2 is rejected: this slice does not implement V2.

For the compatible case, the fixture creates a real disposable V1 graph using
the compiler, V3Store and offline profiles. The run is idle/cancelled. The real
server entrypoint reaches its real existing Store constructor after the two
authority snapshot reads. Execution is stopped immediately upon Studio
construction, before network, lifecycle threads, recovery or serving. All
fixture-file bytes are unchanged, including the populated database.

## Explicit counterexamples: why runtime activation remains blocked

Two passing tests assert unsafe boundaries still exist, rather than pretending
they have been fixed:

1. Calling current unwrapped `server.main` reaches Store without checking
   reader authority. The test traps Store before any mutation.
2. Replacing authority immediately after its final snapshot recheck can still
   reach Store through the test shim. The test traps the actual Store and SQLite,
   retains unchanged database bytes, then demonstrates the old snapshot refuses
   its new authority. A check-to-mutation interval remains.

The second case is a deterministic TOCTOU counterexample, not evidence of
race-free fencing. Checking twice is not a lease. Copying the test shim into
server.main would not satisfy #76.

## Executed verification

```sh
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p 'test_reader*.py' -v
```

25 tests passed in 0.258 seconds on this exact base plus the new module:
16 existing authority-checker tests and 9 new startup-boundary tests.
An earlier 9-test boundary pass used an empty existing Store; the final combined
run strengthens it with the actual idle V1 execution graph described above.
No network/provider calls, production data, server listening, full application
suite, image builds, host operations, merge, deployment or publication occurred.

The fixtures use explicit current-user ownership for isolated temporary
authority directories; root remains the unchanged checker default. No managed
owner-override setting is introduced.

## Concrete next integration gate

Coordinate one implementation owner under #146. Do not install a second
Supervisor, process manager, bootstrap service or Gunicorn entrypoint here.

Before activating pre-Store enforcement, the combined implementation must:

1. Supply exact authority identity, required contracts and minimum generation
   from protected deployment/lifecycle policy, never from request data or the
   authority document itself. Implement and qualify its outside-volume writer
   and dedicated read-only directory mount.
2. Establish an exclusion/lease protocol covering authority changes and the
   first mutating Store open, and revalidation for later tenant/workspace Store
   resolution and recovery/claim operations. A retained snapshot alone is not
   such a protocol.
3. Avoid waiting for the shared admission lock during ordinary startup while
   the host holds that lock exclusively and waits for startup health. Define
   this handshake explicitly; do not solve it by dropping existing locks.
4. Place the guarded boundary before Store in the designated standalone/factory
   path; cover management and tenant/workspace GET paths too. Unknown execution
   languages must refuse before V3 recover_interrupted changes state.
5. Propagate ReaderAuthorityUnavailable as a global startup/authority hold,
   not a per-run error/retry. #161's exception deliberately does not import
   lifecycle or admission code; the integration owns that mapping.
6. Re-run these boundary fixtures against the actual composed entrypoint
   instead of the test-only shim; add concurrent epoch-change, shutdown,
   overlapping-reader, incoming/fallback/same-image, data-only restore and exact
   image/ARM64 qualification. Preserve all original receipt/exposure/budget and
   asset guards.
7. Keep provider-acceptance reconciliation independent: a reader floor is not
   an external-operation ledger and cannot make pre-acceptance restore safe.

Current V1 readers and schema semantics must remain supported; unsupported older
images may be refused while a qualified current reader recovers idle predecessor
stores. Do not erase the outside-volume requirement merely because a restored
database no longer contains newer history.

Full #76, host protocol activation, historical-reader guarantees, #146 process
migration, staging and production remain gated. No owner action is required to
continue the offline coordinated integration work.
