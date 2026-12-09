# Inert read-only reader-authority foundation (#76)

Base: exact published #158
`e0c977bb05109e78bafe43e7f0a0ebb721a27487`.

**Status: isolated, unintegrated foundation.** This adds only a pure checker,
synthetic tests and this document. It does not change existing application
files, install a startup call, activate a mount/epoch, advertise an image
capability, migrate a database, support execution V2, or qualify #76 for closure.

## Interface and policy ownership

```python
from cutline.reader_authority import inspect_authority

snapshot = inspect_authority(
    authority_directory,
    expected_identity=trusted_identity,
    supported_contracts=verified_reader_contracts,  # immutable frozenset
    minimum_contracts=trusted_minimum_contracts,    # immutable nonempty frozenset
    minimum_generation=trusted_generation_floor,
    # expected_owner=0 is the managed default; do not override from environment.
)
snapshot.assert_current()
```

Both calls are bounded read-only snapshots. Neither holds a lock after return,
grants dispatch/mutation permission, nor proves that a subsequent Store open is
safe. The host/lifecycle integration must provide the concurrency handshake.
The supported/minimum contracts, identity and minimum generation must come from
trusted lifecycle policy, never be copied from the document being checked.

The optional `expected_owner` keyword exists for disposable non-root fixtures.
It defaults to UID 0, is never read from an environment variable, and is not a
managed-runtime configuration option. For fixtures only, the explicit UID and
root are allowed ancestor owners; the final directory and file must belong to
the exact specified UID. With the default, every component must be root-owned.

`RECOGNIZED_V1_CONTRACTS` is a finite syntax vocabulary from current source, not
an image qualification or production feature announcement. Passing a supported
set is a caller assertion. Unknown contracts, including execution V2, refuse.

## Proposed metadata (not installed anywhere)

A future protected directory contains one regular `reader-floor.json`:

```json
{
  "schema_version": "cutline.reader-authority.v1",
  "authority_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "generation": 3,
  "required_contracts": [
    "cutline.execution.v1",
    "cutline.director-execution.v1"
  ]
}
```

The identity above is synthetic. The metadata schema version is not an execution
schema version. The checker rejects unknown/duplicate fields, duplicate JSON
keys/contracts, invalid UTF-8, nonfinite numbers, booleans masquerading as an
integer generation, empty/unbounded metadata and unsupported versions. The
maximum document is 8,192 bytes; generations are integers from 1 to 2^63-1.

Every path component is opened with no symlink traversal. Writable ancestors,
writable final directory/file, incorrect ownership, nonregular files and
hardlinked authority files refuse. FIFO opens are nonblocking and then rejected.
The reader checks file identity/metadata around reading and reopens the authority
directory to detect ordinary replacement during the snapshot.

The returned frozen snapshot pins document SHA256, file/directory identity,
owner policy, observed generation and required contracts. Rechecking refuses
weakened, unsupported, replaced, removed or changed authority. Even an identical
atomic file replacement requires explicit token reacquisition; a stronger floor
is not silently adopted by an existing process. This deliberately favors a hold
rather than interpreting an update as permission.

The module does not persist monotonic history. On a fresh process, the host must
supply the trusted minimum generation/contracts; outside-volume durable history
and a controlled writer prevent rollback of those inputs. Snapshot rechecks do
not replace that writer or guarantee immunity to privileged concurrent changes.

## Integration contract still required

At #158, standalone `server.main` constructs Store at `cutline/server.py:713`;
`Store.__init__` can create paths, enable WAL and start schema installation at
`cutline/db.py:89-111`. The eventual lifecycle owner must invoke the checker
before this boundary, and before constructing Studio or Supervisor.

Additional required call-site coverage:

- Tenant/workspace Store resolution on GET as well as POST
  (`server.py:104-108,210-212`). POST-only admission checking is insufficient.
- Worker construction and legacy recovery (`worker_supervisor.py:43-51,164-180`).
- V3 recovery before claim/parse (`v3/worker.py:97-111`,
  `v3/store.py:246-288`). Do not convert unknown execution languages into held
  records after recovery has already changed state.
- Every factory/management entry point in #146 that can open the managed volume.

`ReaderAuthorityUnavailable` deliberately imports neither admission nor Store.
The composed lifecycle must translate/propagate it as a global authority hold,
not a per-run failure, retry, reconciliation release, or mutable repair.

A managed runtime must not silently allow missing authority. When activated,
mount a dedicated root-controlled directory read-only outside the restored data
volume. A directory mount is important: atomic replacement of an individually
bind-mounted file can leave the process observing the old inode. Actual mount
source/read-only enforcement is a host responsibility and is **not verified by
this checker**. Do not mount all production configuration into the container.

Startup cannot simply block on the shared admission lock: the existing deploy
helper holds its exclusive lock while launching/verifying the candidate.
Coordinate bootstrap, authority pinning, later rechecks and mutation fencing
with #146's single lifecycle owner. No race-free handshake is supplied here.

Existing host budget/asset epochs, paid-off holds, same-image/fallback checks and
provider-receipt protections remain unchanged. A reader floor is not an external
operation ledger and cannot reconcile a restore predating provider acceptance.

## Executed fixture scope

```sh
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p test_reader_authority.py -v
```

16 focused tests pass in the isolated candidate. They cover valid immutable
snapshots; root default versus explicit fixture ownership; missing paths;
symlinked/writable ancestors, directories and files; hardlinks/FIFOs/nonregular
files; malformed/oversized/duplicate/nonfinite metadata; exact identity/version
and bounded generations; unsupported V2 and missing supported capability;
weakened minimums; stronger/replaced/removed authority; file/directory replacement
during reading; invalid caller policy; and read-only I/O/no-process/no-SQLite
traps with unchanged synthetic sentinel bytes.

The sentinel is deliberately not a real managed database. These checks establish
only the checker's own behavior. They do **not** execute actual Store/startup
refusal, old/new image launch, incoming/fallback/same-image activation, a real
mount, a full application suite, a production restore, or provider dispatch.

Required next evidence before activation: independently review this module;
compose all lifecycle call sites and host authority writer; then run exact
no-Store/no-SQLite mutation traps at the real entry points, original-reader and
same-image/fallback tests, data-only restore and crash-boundary tests, and the
combined supported-architecture image gates. No remote edits, merge, deployment,
paid call or production action occurred during this foundation work.
