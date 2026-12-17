# Durable private gain Render and Verify (#83)

Requires the immutable parked private gain request, the separately reviewed
sealed scratch renderer and the per-channel attenuation observer. This is a
distinct execution compiler and an explicit private owner-only V3Store opt-in
in the same existing, explicitly enrolled private vault. Use a separate physical
owner/default workspace, with existing verified asset and scratch directories.
This mode does not bootstrap either directory and does not promote or reopen
the parked request. Both gain modes' writers take the frozen app-authority
flock before SQLite. The trusted execution Worker also holds that flock
across asset ingest and failed-ingest cleanup, but not native rendering or
completion preflight. Ingest reuses its existing short SQLite writer after
the bounded copy. An already-mounted vault is refused, including by private
stores opened before the mount. The unchanged legacy installer itself can still
create app authority later: never mount this vault as an app or old-version
state directory. No default worker or route discovers this pin.

The final execution admission and completion writers recheck the parked binding
and bounded exact retained input bytes using that transaction's snapshot. They
also check the retained encoded MP4 at each phase's completion against the
stage/producer pin. The no-follow byte check detects replacement present at the
last hash, not arbitrary same-UID filesystem changes after that check or commit.
Orderly failed-ingest cleanup is protected from the app installer; direct
low-level ingest outside the trusted Worker, process loss before cleanup, and
other filesystem writers are not an orphan-free guarantee.

The dedicated private gain Worker uses the unchanged local Worker state machine
for two fenced claims. The ordinary Worker cannot claim or recover these runs
even if mistakenly handed a private gain execution store. Render uses the exact
parked media recipe and lends the private native output to the current
claim's dedicated spool; scoped attempt evidence binds the resulting encoded
candidate bytes. Verify independently reopens and strictly decodes that actual
committed Render asset, not Render scratch or a report DTO. It checks the
exact previous visual sequence and timing, both channels' fixed gained level,
and the original sidecar bytes. A private append-only success event and the
real complete Verify attempt/node commit in one transaction. A staged proof
alone never counts. The read-only private receipt binds each local attempt,
its exact retained MP4/Verify bytes and unchanged parent receipt.

No inherited requests, automatic retry of interrupted claims, fallback
handlers, dispatch transport, new speech synthesis, provider, app route,
public release or creative approval. This is a technical offline private
narration-only proof, not audio rights, optionals, fades/ducking or #83 closure.
Hosted fixtures use an authentic narrated parent and the real native local
worker and proving path. They cover independent same-run Verify, stale claim
completion, preflight-to-writer parent/output replacement, no-bootstrap, real
installer contention during failed-ingest cleanup, and post-mount refusal, restart, and a real interrupted Verify after ingestion
whose staged artifact never becomes a successful record.
