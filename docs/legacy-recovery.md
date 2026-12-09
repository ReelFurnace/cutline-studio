# Legacy recovery and account authority

## Admission and definitive non-admission

The root database owns `admission_requests`, keyed by account, workspace and
request UUID. Its canonical digest covers the approved brief, voice, mode, cap
and confirmation. Outcomes are pending, admitted, or permanently rejected.
Rejection is immutable and retained indefinitely; there is no automatic
tombstone expiry. A changed payload cannot revive an ID. Public responses include
the request ID, workspace scope, status and `safe_to_start_new`. HTTP status and
a lookup miss are not non-admission evidence.

Create holds a process-shared `admission.lock` throughout this sequence:

1. Record the scoped request and reserve global capacity in the root database.
2. Commit the workspace run, original credential pin and submission mapping.
3. Bind the reservation to that run and record the admitted outcome.

There is deliberately no claim of an atomic transaction across two SQLite files.
A crash after step 1 retains capacity. Under the same exclusive writer fence, a
complete readable workspace snapshot may prove that no local commit exists and
permanently reject that request. A crash after step 2 adopts the original run.
An unavailable database never proves absence. A request already executing under
the fence cannot race a terminal rejection. Only the matching request/scope
outcome may clear the browser draft; correction requires fresh explicit approval.
Unknown outcomes retain the same ID, including after reload.

## Global capacity and recovery

`admission_slots` is a durable global capacity index, separate from financial
exposure. Every legacy or registered versioned queue shares the hosted ceiling
and per-account limits. Slots are pending, active, inactive, or rejected. Pending
slots and held accepted/dispatching/uncertain provider operations still occupy
capacity. A terminal held run without an unresolved provider operation may be
inactive; its prior financial exposure remains in the separate spending ledger.
Resuming the same run reuses its slot instead of counting it twice.

Initialization requires a complete snapshot of every initialized account and
workspace. Once initialized, an unavailable tenant retains its established
counts while healthy accounts can use proven remaining capacity. Health reads
use short SQLite timeouts and exponential backoff capped at 60 seconds. Missing
bound runs never release a slot. An unsupported queue contract, inconsistent
request identity, missing root index or missing integrity trigger stops admission.
The durable authority marker prevents silently recreating missing tables as an
empty ledger. Existing V3 tables require a registered V3 snapshot before any
capacity-dependent admission can continue.

Other queues use `AdmissionIndex.slot(member, workspace_id, reservation_id,
kind=..., version=..., hosted=..., new_run=..., run_id=...)` and explicitly call
`ticket.confirm(run_id=actual_id, active=True)` after their local commit. Exceptions
leave pending capacity. Register a complete, versioned workspace snapshot with
`register_kind`; it returns every retained run ID, its request ID and whether it
occupies capacity. It must include uncertain held operations. A ticket grants
capacity only; it does not authorize a provider purchase.

### Migration, validation and repair

Perform first migration with the existing release admission fence held and old
server/worker processes stopped. Do not run an older admission writer alongside
this authority. The single-worker service must hold its worker lock before
bootstrap; startup resumes only after a complete initial reconciliation.
The marker and root tables must be backed up together with account catalogs and
workspace ledgers. Root index loss is a global hold, not an invitation to skip
the affected workspace.

For repair, stop and fence every server and worker, back up all current files,
and restore the root marker/index from the same consistent backup where possible.
Compare every slot against all versioned workspace snapshots, retaining any
unknown or missing-workspace counts. A missing committed run or a run associated
with a terminal rejection is a discrepancy requiring operator investigation.
Never delete or age out rejected requests, admission history, financial exposure
or unresolved slots. If no trustworthy index backup exists, do not enable new
admission from a recount alone: the retained tombstone/audit history must first be
recovered or an explicitly reviewed migration must preserve its unknown scope.
There is no unsafe automatic "reset index" repair operation.

Offline tests exercise actual WSGI routes, same-ID concurrency, original-response
loss, lookup while a writer is in flight, pre/post-local-commit interruption,
restart, a missing tenant, concurrent admission at the ceiling and missing global
authority. The JavaScript harness covers authoritative correction, unknown
outcome retention and delayed responses after an account change. These are
offline fault injections, not a production outage experiment.

## Saved-run actions and original credentials

The run detail API returns `actions.resume` and `actions.replace`, with stable
reason codes, accessible explanatory text, eligibility and a revision digest.
Create, Runs and Library links open this same saved-run detail flow. The browser
does not infer recovery eligibility from the currently selected workspace key.
Changing or removing that key cannot replace the admitted run's encrypted key
version or pinned model configuration. A missing original pin blocks provider
work even when a different current key is valid. Historical runs without any
original pin are held for restoration rather than borrowing the environment key.

Recovery has three explicit modes:

| Mode | Behavior | Global live generation disabled |
| --- | --- | --- |
| `poll` | Check/download the original accepted operation with its original credential; stop before any new provider submission | Allowed with an authenticated owner/member and available original pin |
| `local` | Rebuild from all retained purchased outputs, without creating a provider adapter | Allowed; no provider credential is needed |
| `continue` | Reuse saved outputs and continue eligible new provider work under the original authorization and budget checks | Held |

Polling and local recovery persist `recovery_only=1`. Both the current dispatch
method and SQLite triggers forbid new budget reservations or a step transition
to `dispatching`. This also fences an older worker that ignores the new field:
its claim can succeed, but a purchase attempt fails inside its per-run error
boundary. After polling finishes, a remaining unpaid step holds again and
requires a new explicitly described Continue action. Missing purchased artifacts
require restoration and are never repurchased by recovery.

Resume sends the exact mode and revision displayed by the server, so a stale
"Check accepted request" button cannot turn into paid continuation after another
tab changes the run. Replacement additionally requires explicit confirmation,
the exact quote ID, failed-step amount and replacement kind. The Store rechecks
the revision and original pin inside the workspace mutation transaction. Prior
exposure remains archived; uncertainty and accepted operations cannot be
replaced through this action.

`tests/test_run_actions.py` exercises the actual HTTP actions and the real
`Engine.tick`/stage flow with offline media/provider fixtures: deleting the
current key, losing the original pin, polling-only dispatch fences, local rebuild
with live generation disabled, stale action revisions, paid quote confirmation
and cross-account denial. `tests/run-actions.cjs` exercises the production
browser handlers, native keyboard-capable controls, focus preservation when
current-key readiness changes, and live status explanations. A real-browser
screen-reader walkthrough remains a release evidence item.

## Worker isolation and global dispatch fences

The server runs `Supervisor.serve` as its single generation worker. It holds the
existing OS worker lock for its lifetime and verifies the lock inode/ownership
before each workspace visit and before each paid legacy dispatch. Every paid
dispatch also requires the exact run's active durable global capacity slot.
Missing authority, a lost worker fence, unsupported queue contracts or an
untracked post-migration run stops the worker globally. Such failures propagate
past the per-run error handler; they are not converted into an ordinary retry.

Workspace catalog/open/read/claim failures are isolated. The supervisor rotates
its first visited workspace, retains durable steps and receipts, and defers a
failing workspace with exponential delay and jitter capped at 60 seconds. Claim
transactions use a short timeout. Root `worker_workspace_health` records the
next retry, and immutable `worker_health_events` record defer/recovery events.
Restart retains the remaining delay, bounded to 60 seconds even if the clock
changes. Logs contain a category and bounded delay, without database exception
text, credentials, account names or workspace identifiers. The current workspace
API exposes a safe deferred reason; the public health response gives only an
aggregate degraded count.

On a workspace's first successful visit after startup or a fault, only its
running legacy runs return to queued. Provider steps, accepted operation IDs,
credential pins and uncertain reservations remain intact. An accepted operation
is polled again; a dispatch without a known response becomes uncertain and is
held. No recovery operation changes an accepted/uncertain attempt to ready.
Restoring a failed workspace's database/artifact files lets it recover after its
backoff. Repairing the shared admission authority requires the maintenance fence
described above; workspace restoration cannot bypass a global hold.

Additional versioned workers join the same loop through
`Supervisor(studio, engine_factory=...)`, where the factory receives member,
workspace ID and Store and returns an object with `tick()`. A composite worker
must expose `set_dispatch_guard(guard)` and forward it to every paid executor.
Call `guard(run_id, kind='v3', version=1)` before a V3 dispatch; the default legacy
Engine uses the legacy contract. Global `AuthorityUnavailable` failures must
propagate. Creating another worker thread is not part of this interface.

`tests/test_worker_supervisor.py` invokes the production `serve` loop with
deterministic clocks and offline provider/media fixtures. It injects workspace
open, claim and run-read failures, verifies healthy-account progress before
repair, then polls the original accepted operation exactly once without a second
submission. It also verifies persisted bounded backoff, an actual SQLite writer
lock, overlapping worker rejection, untracked queue rejection, and worker/index
fence loss between two paid stages inside one `Engine.tick`.

## Workspace names

The account database's `owner_workspaces` record owns the display name and
`name_key`. Names are trimmed, whitespace runs become one space, and display
text is normalized to Unicode NFC. Uniqueness uses NFC after Unicode casefold
within the account. Names contain 1–80 visible characters; Unicode control,
format, private-use and surrogate characters are rejected. The default workspace
may be renamed. Its immutable ID stays `default`; names are not routing keys.
Different accounts may use the same name. A previous name is reusable immediately
after the catalog rename commits.

The one-time migration preserves the formerly visible workspace-settings name
when that database is readable. It records every decision in
`workspace_name_migrations`. Normalized collisions are resolved deterministically
by appending the later workspace's complete immutable ID, shortening its display
prefix if necessary. No run, credential or asset moves. Unavailable workspaces
retain their catalog name. After migration local `workspace_settings.name` is
only a derived cache and is never used to decide uniqueness or display naming.

A settings save commits the catalog name and a complete settings command in one
account SQLite transaction. It then applies that command to the workspace cache
and removes the matching journal revision. If the process dies between these
steps, settings reads use the committed command and the next admission replays
it. The account budget lock serializes rename/replay with other settings writes.
A successful local cache write followed by an interrupted journal removal is
safe to replay. A failed cache write does not roll back an already committed
name; the pending journal is the explicit recovery record.

For diagnosis, inspect the account's `owner_workspaces`,
`workspace_name_migrations`, and `workspace_settings_journal` tables. Restore an
unavailable workspace database before replaying its pending command. Do not
rename workspace directories or edit credential/run IDs to repair display names.

Offline evidence is in `tests/test_workspace_names.py`: actual settings/list
routes, Unicode-equivalent duplicates, concurrent rename, case-only edits,
cross-account reuse, deterministic migration and a simulated process loss before
the derived-cache write. No live-browser accessibility or production outage
experiment is implied by these tests.
