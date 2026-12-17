# Private offline repair selection (#90)

The existing V3 Studio WSGI boundary provides an opt-in
\`GET|POST /api/v3/runs/{retained-run-id}/repair-selection\`. Both
\`CUTLINE_V3_OFFLINE=1\` and \`CUTLINE_V3_REPAIR_SELECTION=1\` must be set in a
private, authenticated, no-live environment. The route is unavailable for
public signup, hosted members, and live-enabled Studio. No deployment enables it.

GET returns the verified saved head (empty, selected, cleared, or held). POST
takes the exact GET \`expected_version\` (\`generation\` and \`event_sha256\`),
\`api_version\`, and \`action\`. Select also requires \`repair_revision\` and
\`session_id\` as selectors only; clear takes neither. No request field supplies
a scope, reviewer identity, execution ID, lineage, binding, hash of historical
evidence, quote, consent, or cost. Re-read the head after an uncertain client
response instead of replaying an old generation.

The server derives one edit slot per immutable retained run and authenticated
workspace reviewer. The proposal must already contain a verified registered
lineage tying its previous binding and exact execution revision/digest to that
run. A matching manifest, equal export bytes, or an earlier conditioning
source by itself is insufficient. Resolve the submitted review in the exact
run and reviewer, reverify the current binding and export, and rederive all
saved hashes from that snapshot. Changed or withdrawn rights, stale evidence,
or a changed historical pin holds the selected revision without rewriting it.
Historical approvals never become current creative acceptance.

The existing continuity file lock is acquired before a bounded \`V3Store\`
transaction. Trusted nested read helpers reuse its exact SQLite connection;
they cannot open a nested writer. Validate the complete journal shape and
scope, then verify every bounded event and append one event plus head CAS
atomically. Clear is a tombstone. A partial schema, altered event chain or
stale generation fails closed. A clear slot is reserved when the 256-event
history limit is approached. Administrative deletion of the entire namespace
is not supported; restore the workspace database from its approved backup
rather than resetting or rebuilding a previously used journal.

The route selects or clears persisted, inspected repair evidence. It does not
produce bindings or repair proposals, change the previous export, enqueue
regeneration, or expose controls in the Review UI. Hosted WSGI tests use the
real binder, registered lineage, worker, Review service and real local database
to prepare eligible records through existing internal services. This supports
private offline app integration, not a complete browser authoring workflow.

A future producer needs a server-owned origin mapping from an offline edit/run
to the exact continuity binding that produced it (and the reviewed export),
plus a saved proposed continuity binding and an explicit authenticated
request to prepare a repair. It can then derive and store lineage/impact
using the existing bounded continuity service. The browser must not be able
to assert a historical mapping by presenting two similarly shaped manifests.
Quote and consent remain separate #93 work.
