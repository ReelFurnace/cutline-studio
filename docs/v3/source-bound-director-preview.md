# Source-bound imported plan review and local preview

This increment advances #73 and supplies bounded software evidence for the plan
review and recovery parts of #95/#71. It is an **offline imported-response path**.
It does not call a director model, generate requested AI scene footage, verify
sources, establish creative quality, authorize spend, or qualify a production
release. The user has delegated bounded architecture decisions; this document
records the implementation for independent review, not an owner approval gate.

## User-visible behavior

With `CUTLINE_V3_OFFLINE=1` and `CUTLINE_V3_DIRECTOR_JOURNAL=1`, an authenticated
owner/member can open `/director`. Both flags retain their existing default-off
behavior. The page saves an explicit creative brief and a response supplied by
the caller. Genre, audience, fiction/nonfiction intent, required modes, preferred
length, optional minimum, and hard maximum remain separate inputs. The preferred
length is required by the current contract; a blank minimum serializes to JSON
`null`, never an inferred floor. Sources are saved excerpts with supplied URLs;
no source URL is fetched or declared true.

The response passes through the existing durable director journal. The page
shows the actual saved scenes, event purposes, ordered shot placements, unequal
lengths, continuity state changes, narration across visual cuts, intentional
silence, source records, claim/source references, and retained attempt findings.
A rejected, uncertain, incomplete or stale-policy journal job has no local
admission path. The page does not synthesize a correction or invent four clips.

A valid current job permits two separate explicit actions: save an exact preview
decision, then start that saved preview. The server selects the execution from
the original frozen journal result. The request cannot supply an alternative
manifest, account, workspace, claims, quote, approval or capability pin. Local
moving calibration imagery and local speech are clearly labeled as test media.
They do not depict or validate the requested story.

If measured speech requires a timing edit, the page reads actual retained source
bounds. The user explicitly decides every original video placement and declared
silence, including reasons. The existing timing service preserves complete
speech at its original rate, source requests, source assets, placement coverage,
and the original minimum/target/maximum. It does not buy another take, add filler,
change shot count, freeze a final frame, or silently accelerate speech. A separate
start action admits the saved edit while carrying its original director lineage.
The preview links to the existing authenticated export review page. That quality
service still holds factual support because the supplied sources are unverified.

## Service contract

All paths use existing authenticated V3 routing, account/workspace comparison
pins, same-origin write-intent checks, private/no-store responses, shared release
admission lock, account capacity authority, and offline-only execution. `GET`
refreshes do not execute a director callback or admit a run.

| Method and path | Behavior |
| --- | --- |
| `GET /api/v3/director/jobs/{job}/review` | Readable saved brief, sources, claims, scenes, shots, speech, findings and decision history. |
| `POST /api/v3/director/jobs/{job}/execution-plans` | Save a bounded, expiring decision from the exact server-resolved current result. Body contains only `api_version`, `request_id`, `confirmed_offline`. |
| `GET /api/v3/director/execution-plans/{plan}` | Read original binding and separately report its current admission hold. Historical content is not fresh authority. |
| `POST /api/v3/director/execution-plans/{plan}/admit` | Atomically admit the original execution and retain its immutable source association. |
| `GET /api/v3/runs/{run}/director-lineage` | Resolve an actual direct admission or a checked chain of explicit measured edits. A generic copied manifest has no inferred lineage. |
| `POST /api/v3/director/timing-plans/{plan}/admit` | Admit the existing timing proposal with its exact parent/root source lineage in the same graph transaction. |

Existing source-context/job and timing-proposal APIs remain authoritative. Run
reads additionally expose the trusted `scope` and immutable `execution_digest`
so the page can compare timing evidence with the selected source revision.
Neither value comes from the browser.

## Binding and transaction boundaries

`DirectorExecution` requires the exact trusted `V3Store` type. Its saved decision
pins the job request digest, immutable source-context revision and hash, claims
hash, director policy/source digests, current capability/compiler bindings,
result hash, final execution revision, and a digest of the original job's
complete journal evidence. A separately created source revision or sibling job
does not silently rebind an older decision.

New decisions live for 900 seconds. A workspace holds at most 128 decisions and
each job at most eight. Retained JSON is bounded to 2 MiB. An execution can have
at most eight source-preserving measured edits. Limits are holds; history is
never automatically deleted or rewritten to regain capacity.

The final `V3Store.create` precondition rechecks the exact saved record and
original journal snapshot inside the graph transaction. It inserts the lineage
record before the new run using a **genuinely deferred foreign key** to the
unique `v3_runs.request_id`. Commit must contain both; rollback removes both.
There is no second-transaction claim of atomicity and no orphan approval row.

For measured edits the only timing-service change is an optional trusted Python
`lineage_precondition` hook after all existing final parent/source checks. Public
JSON cannot set it. Direct timing callers omit it and keep their prior behavior.
A timing exact retry returns before that hook; the lineage wrapper therefore
verifies its own already-retained association first. An earlier generic timing
admission cannot acquire a source association retrospectively, even when its
execution digest is identical. Parent cancellation during final admission still
blocks the child, preserving original source assets and receipts.

Exact previously committed retries return their original run. They do not
re-admit it under a newer policy, reapprove sources, or imply that an expired
historical decision is fresh. A changed request, missing association, conflicting
run, or different plan is refused. Every source approval, provider dispatch and
production qualification field stays false.

## Recovery and explicit new requests

The page retains original form inputs and the **complete exact pending request**
in session storage scoped by both authenticated account and workspace. It saves
the context request ID, the future job request ID and original job body before
the first POST. Only the acknowledged immutable context identity is added at the
stage transition. Each preview/admission/edit request is similarly retained
before transport. Editing inputs never rewrites an unfinished request.

Reload, focus, visibility changes and Refresh perform reads only. A user must
click Retry to resend a pending write. Reload does not restore confirmation
checkboxes as checked. Storage failure blocks further writes. Failed reads lock
editing while preserving inputs. A changed account/workspace aborts the active
read, hides private detail, unloads media and ignores late responses. Supplied
text uses DOM text nodes; source URLs do not become executable links.

There is a narrow authoritative non-admission outcome for the shared queue's
existing terminal rejection. The V3 wrapper retains the authority guard,
reconciles the exact authenticated workspace, requires the matching version-one
slot to be `rejected` with no bound run, checks there is no run for that request,
and invokes the trusted exact lineage/schema absence check. Only then does it
return `ADMISSION_NOT_COMMITTED` with the original scoped request identity and
`safe_to_start_new=true`. Queue tables, reconciliation and rollback semantics
are unchanged. The page offers an explicit revised request and keeps a copy of
the rejection; it never silently generates a replacement ID.

A generic 409, unknown acknowledgement, unavailable workspace, inconsistent
schema, or committed run does not establish that outcome. The original request
remains pending. Definite input validation errors before context/job/timing-plan
insertion can also be explicitly revised while retaining the rejected body.
Stale-policy or expired-plan admissions that have no authoritative rejected-slot
outcome remain conservatively held; this increment does not add a general
operator abandonment/reset API. That limit is distinct from the tested
committed-lost-acknowledgement recovery.

## New immutable schema family and deployment hold

`v3_plan_lineage_*` is a **new independent family**. It does not extend or weaken
the existing director/timing fingerprints. Version 1 comprises four tables,
twelve update/delete/insert collision guards, and six SQLite unique autoindexes
(22 persisted objects including indexes):

- `v3_plan_lineage_schema`: immutable contract/version/scope singleton.
- `v3_plan_lineage_plans`: original decision request and server-resolved binding.
- `v3_plan_lineage_admissions`: original request/plan/run association.
- `v3_plan_lineage_edits`: timing proposal, parent, root plan and child request.

Every primary key, alternate unique key and hidden rowid collision is guarded
before insertion, including SQLite `REPLACE`/`INSERT OR REPLACE`; no global
recursive-trigger pragma is assumed. The runtime compares exact DDL, attached
objects, autoindexes, singleton version and scope. An unknown prefixed object,
foreign attached index, missing guard, partial family, or different version
holds without repair. Fresh bootstrap is allowed only when the whole family is
absent. The family depends on the exact director, timing, execution/run and
asset-history contracts. Constructors initialize existing dependencies before
the lineage family; they never repair unsupported lineage objects.

Prefix discovery is case-folded for both object names and attached table names,
matching SQLite's identifier behavior. Exact validation retains each original
name and SQL; it does not normalize an unknown uppercase or mixed-case object
into a supported object. Independent review of the initial `005718e` source
identified the case-sensitive discovery gap; the separate correction includes
fresh and populated table/view/index regressions. The object fingerprint below
is unchanged. Evidence retained for `005718e` remains historical to that source.

Canonical JSON SHA-256 of the sorted runtime object map (object name to type,
table name and whitespace-normalized SQL) is:
`b3b4447bc5ea3b2d4622cb10024fc965ff1f8952e64c4e0410da3e1a78c3ad4c`.
This is an implementation fingerprint, not a host allowance or capability grant.

**Release hold:** the host preflight has not been taught this new family. Its
strict unknown-family rejection remains. A separately reviewed exact host/image
allowance and isolated backup/restore fixture coverage are required before this
state is deployment-qualified. No host installation, migration, restore,
provider call, credential access or deployment is performed by this increment.
Existing host epoch, queue, receipt, spend and activation holds remain in force.

## Validation and evidence

`tests/test_v3_director_execution.py` exercises exact binding, source siblings,
rejected/uncertain/policy/expiry holds, body-forgery refusal, generic-request and
concurrent-create collisions, actual deferred-FK rollback, guarded schema
families, authenticated/release/scope checks, and typed non-admission.

Its actual-media case routes a director-bound source admission through WSGI,
generates original local moving footage and local PCM, reaches the real speech
timing hold, explicitly edits the measured two-shot placement, then routes the
child admission. Video/audio handlers are forbidden for the child: all original
source revision IDs must be reused. The exported MP4 decodes both audio and
video and has 559 frames at 30 fps. The root remains held and unmodified;
parent/source/claims lineage survives. Quality review's source-context hold
remains. This is one actual local export, not a twelve-film creative benchmark.

`tests/director-ui.cjs` drives `web/director.js` using a small repository DOM
harness and real WSGI responses over pipes. It checks context/job/preview/run/edit
lost acknowledgements, changed fields and reloads, feature disable/re-enable,
full account/workspace comparison, ignored stale async results, storage failure,
explicit revised requests, safe source text, optional minimum serialization,
error focus, and original timing-edit lineage. It does not simulate a successful
API save. It also does not qualify native browser layout, media controls,
assistive technology, device keyboard behavior, mobile behavior or visual polish.

Run the focused source gate from the repository:

```sh
PYTHONPATH=tests python -m unittest test_v3_director_execution test_v3_director_ui -v
```

For a clean frozen source checkout, set `CUTLINE_DIRECTOR_EVIDENCE_DIR` to a new,
nonexistent disposable path while running the media test. It retains the original
journal/plan, timing proposal, child lineage/run, held quality session, original
video/audio sources, MP4, captions, technical verification and a SHA-256 index.
The index records the exact commit/tree and every tracked source blob. Existing
output directories are refused. Actual fixture outputs contain only synthetic
software-test input and are not production source evidence.

The wider regression gate also covers the director journal, V3 API/routes and
shared admission recovery/migration contracts. Independent review is required
before promotion; this author's passing tests are not independent signoff.
