# Private offline repair selection (#90)

The existing V3 Studio WSGI boundary provides an opt-in
`GET|POST /api/v3/runs/{retained-run-id}/repair-selection`. Both
`CUTLINE_V3_OFFLINE=1` and `CUTLINE_V3_REPAIR_SELECTION=1` must be set in a
private, authenticated, no-live environment. The route is unavailable for
public signup, hosted members, and live-enabled Studio. No deployment enables it.

GET returns the verified saved head (empty, selected, cleared, or held). POST
takes the exact GET `expected_version` (`generation` and `event_sha256`),
`api_version`, and `action`. Select also requires `repair_revision` and
`session_id` as selectors only; clear takes neither. No request field supplies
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

The existing continuity file lock is acquired before a bounded `V3Store`
transaction. Trusted nested read helpers reuse its exact SQLite connection;
they cannot open a nested writer. Validate the complete journal shape and
scope, then verify every bounded event and append one event plus head CAS
atomically. Clear is a tombstone. A partial schema, altered event chain or
stale generation fails closed. A clear slot is reserved when the 256-event
history limit is approached. Administrative deletion of the entire namespace
is not supported; restore the workspace database from its approved backup
rather than resetting or rebuilding a previously used journal.

## Preparing eligible records in the app

A private authenticated client can explicitly POST to
`/api/v3/continuity-bindings/{saved-binding-revision}/admit` with
`api_version`, `request_id`, and `confirmed_offline: true`. The server loads
the scoped binding itself and compiles only through the current CPU/offline
capability and resource policy. Conditioning that the offline worker does not
support remains a hold. A new run and its immutable origin event (exact
binding hash and execution identity) are recorded in the same SQLite
transaction. Replay resolves the same origin or fails; an ordinary previous
run with a matching manifest can never be retrofitted.

After the bound run has its exact completed export and a submitted current
review, POST to `/api/v3/runs/{run-id}/repair-proposals` with `api_version`,
`session_id`, and `proposed_binding`. Studio derives the predecessor and prior
review from their trusted records, creates only inert lineage and impact
evidence, and publishes a bounded immutable proposal receipt after rechecking
the original review. The same prepared key reuses the existing proposal rather
than creating additional records. Interruption can leave unadvertised lineage
or repair artifacts, never downstream authority or paid work. Selection now
requires both that server-owned origin and prepared receipt. This changes no
historical export and does not set current creative approval.

Hosted WSGI tests call bound admission, run the real existing CPU worker,
submit a review, prepare the repair via API, and select it. They use actual
saved bindings from the scoped binder. An end-user browser authoring entry to
create/import a bible and bindings is still separate; these routes consume
existing saved bindings. They do not enable provider conditioning, paid
regeneration, quote/consent (#93), or staging/production.

## Browser workbench

With the existing private Review UI and offline repair-selection flags enabled,
open Video reviews. The workbench stays hidden unless its scoped capability
GET confirms the private offline route is available. It accepts an owner-authored `cutline.v3` draft
manifest and the scoped bible's entity declarations as JSON. The versioned
manifest must use text-to-video, with empty assets and reference arrays.
Entity declarations must use the existing continuity shape (`id`, `kind`,
`identity`, `states`, `reference_requirement`, with the last set to
`optional`). Owner notes are creative inputs, not review, provenance, or
rights attestations. There is no upload field for media or existing approved
records. Studio validates the draft through the current offline and
continuity compilers and saves an immutable binding. Reauthoring an identical
packet reuses the exact existing binding. A separate, explicit confirmation
queues the bound synthetic test run; saving does not queue or call a provider.

After the local worker completes, use the existing Review controls to submit
a review. The workbench lets the owner revise one shot prompt using the
original server-owned bound draft and its original saved bible. Prepare
records a proposal for the exact current review; Select writes the versioned
selection; Clear keeps the earlier history. The original video and review
remain readable. If a version changed in another tab, refresh rather than
retrying a stale selection. The workbench does not authorize provider use,
publication, or regeneration.

Hosted verification combines a Chrome smoke at 320/390 CSS pixels (labeled
authoring inputs and save-versus-explicit-queue with real authenticated WSGI)
and WSGI integration through author → local worker → submitted review →
single-shot proposal → selection. These checks are offline workflow evidence,
not quality acceptance.
