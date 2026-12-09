# V3 executable offline increment

Date: 9 December 2026 (Asia/Calcutta). Inspected tree: `a2e389ea1e34c75af1c97873804a6fcb32a43cbf`, matching foundation PR #125. This is an implementation contract, not live-provider qualification.

Historical implementation plan: the [architecture acceptance record](architecture-acceptance-2026-12-09.md)
reconciles the actual merged execution/media/recovery/review behavior and remaining
gates at its exact source snapshot. Preserve this plan's original evidence scope;
its future-tense descriptions are not the current integration status.

## Goal and ownership

Ship a working offline path from a validated arbitrary-shot draft through durable named graph nodes, actual moving video/audio artifacts, measured independent tracks, an MP4 and technical evidence. Restart reuses immutable completed outputs. Cancellation stops new work while preserving history. Unknown submission outcomes remain held. A synthetic clip verifies software behavior and is never described as a real AI-generated or production-qualified result.

Developer A owns `cutline/v3/assets.py`, `execution.py`, `store.py`, `worker.py` and their tests in an isolated worktree. The media developer owns new V3 timeline/audio/render modules and real-media tests. Root owns cost integration, legacy schema/accounting changes, versioned API/server routing and UI. No developer edits another owner's files without coordination.

## Frozen shared interfaces

All public payloads are bounded JSON. IDs identify records; no API accepts paths, URLs, credentials, caller-authored measurements, runtime profiles or executable flags as authority.

`TrustedScope(account_id: str, workspace_id: str)` is constructed by server code only after existing authentication/catalog lookup. `V3Store(legacy_store: cutline.db.Store, scope: TrustedScope)` verifies its workspace root through trusted server wiring and uses `legacy_store.tx()`; V3 work never enters the legacy `runs` table.

`AssetRevision` is a frozen record with fields:

| Field | Meaning |
| --- | --- |
| `asset_id: str` | Stable logical output/source ID, such as a draft shot/audio ID |
| `revision_id: str` | Server-generated immutable revision ID |
| `kind: str` | `video`, `audio`, `image`, `json`, `captions` |
| `sha256: str` | SHA-256 of persisted bytes |
| `size_bytes: int` | Actual persisted length |
| `relative_path: str` | Private server-generated path beneath workspace `v3/`; never serialized by public API |
| `metadata_json: str` | Canonical JSON from a trusted probe/handler, never copied from client claims |
| `provenance: str` | Explicit evidence class, e.g. `synthetic_offline`, `owned_import`, `provider_capture` |
| `producer_node_id: str | None` | Producing graph node where applicable |

The `.metadata` property returns a fresh dictionary. No absolute path is stored in portable execution JSON. `AssetStore(v3_store)` provides `ingest(source: Path, *, asset_id, kind, metadata, provenance, producer_node_id=None) -> AssetRevision`, `get(revision_id) -> AssetRevision`, and `path(asset: AssetRevision, *, verify=True) -> Path`. `ingest` is an internal service method, not an HTTP arbitrary-path import. It copies into a new immutable file, fsyncs, hashes and records bytes. `path` enforces current workspace, private canonical path, no symlinks and optional checksum/size verification. Cross-workspace assets produce the same unavailable result as absent assets.

Required measured metadata:

* Video: `width`, `height`, `fps_num`, `fps_den`, `frame_count`, `duration_num`, `duration_den` (positive integers; rational seconds, native frame rate retained).
* Audio: `sample_rate`, `sample_count`, `channels`, `sample_width` (positive integers, WAV PCM initially). Duration is exactly sample count divided by sample rate.
* JSON: `schema_version`. Image metadata includes dimensions and MIME type. Captions carry format/version.

`compile_execution(payload: str | bytes, *, capabilities: Mapping[str, CapabilityProfile], scope: TrustedScope, mode='offline', limits=Limits(), asset_bindings: Mapping[str, str] | None=None) -> ExecutionCompilation` validates the original draft again, freezes its canonical bytes and builds stable named nodes. `ExecutionCompilation` has `valid`, `revision`, `issues`; `.revision` is `None` on invalid input. `ExecutionRevision` exposes `revision_id`, `digest`, `schema_version='cutline.execution.v1'`, `mode`, `scope`, `manifest` (defensive copy), `nodes` (immutable tuple), `capability_revisions`, and `to_dict()` (fresh copy). `NodeSpec` exposes `node_id`, `kind`, `dependencies: tuple[str,...]`, `request` (fresh copy), `asset_id`, `artifact_kind`, `extension`. Private canonical JSON strings, not mutable dictionaries, hold immutable values.

Initial node kinds: `video`, `audio`, `timeline`, `render`, `captions`, `verify`. The media handler may generate multiple output assets indirectly only through explicitly registered nodes; a node's committed primary artifact is immutable. Narration nodes are independent of shots. Explicit silence has no TTS node. The timeline depends on every required motion/audio source; render depends on timeline and all referenced source assets; verify depends on render/timeline. Reference-producing edges are preserved. Current offline generator must reject unsupported conditioning rather than claim identity conditioning occurred.

`NodeContext` exposes `run_id`, `revision`, `node`, `inputs: Mapping[str, AssetRevision]`, `assets: AssetStore`, `store: V3Store`. `inputs` maps logical asset IDs, including inherited completed ancestors, not just immediate predecessor IDs. Every reference is checksum-verified before handler invocation. The shared handler protocol is `handler(context: NodeContext, destination: Path) -> Mapping[str, object]`: write bytes at the private temporary destination and return measured metadata. `Worker(v3_store, *, handlers: Mapping[str, handler])` exposes `tick(run_id: str | None=None) -> bool` and `run_until_idle(run_id: str | None=None, *, max_ticks=1000)`. The root/media adapter wires these handlers; the worker never imports a live provider or invents a zero-cost live adapter.

Compiled timeline JSON uses `schema_version='cutline.timeline.v1'`, `fps=30`, `width=720`, `height=1280`, `duration_frames`, `video`, `audio`, `captions`, and `source_revisions` (logical ID to immutable revision ID). Video placements carry `id`, `asset_id`, `asset_revision_id`, `start_frame`, `duration_frames`, `source_in_frame`. Audio placements carry `id`, `kind`, `asset_id`/`asset_revision_id` (null for silence), `start_frame`, `duration_frames`, `source_in_sample`, `sample_count`, `sample_rate`. They may cross visual cuts. Media developer may add versioned diagnostic fields, but must retain this interoperability core. No model-authored `measured_duration_frames` is authoritative. Speech mismatch must become a structured hold or explicitly explained bounded timing revision; no fabricated measurement or silent aggressive time stretching.

## Persistence and worker semantics

V3 tables share the existing workspace database but have separate queue/state names. Minimum tables: `v3_runs`, `v3_execution_revisions`, `v3_nodes`, `v3_attempts`, `v3_assets`, `v3_events`. A run points to one immutable execution revision. Idempotency key plus original canonical request digest detects exact retry versus changed-scope conflict. Revision JSON and asset history cannot be overwritten by resume.

`V3Store.create(revision, *, request_id: str) -> str` persists the whole graph atomically. `get_run(run_id)` returns redacted structured graph/action state. `load_revision(run_id)` verifies digest/schema/scope. `claim_next(run_id=None)` produces one current node claim token and durable attempt; only a matching run/revision/node/token can transition or commit. Claim tokens monotonically change when local work is retried. Previous output filenames never establish success without a matching registered checksum and producer claim.

Node states: `pending`, `running`, `dispatching`, `accepted`, `uncertain`, `done`, `failed`, `cancelled`. Offline local handlers use pending/running/done/failed; injected transport fixtures can exercise durable dispatching/accepted/uncertain. Recovery of interrupted local work may safely retry, with the original completed ancestors intact. Recovery of dispatching without receipt must become uncertain. Accepted work retains the original receipt and pins and may only poll. A stale token cannot overwrite a newer result. Receipt acceptance is append-only evidence even when cancellation was requested.

`cancel(run_id)` marks the run cancellation requested, cancels never-started nodes, preserves done assets and accepted/uncertain history, and forbids new dispatch. `resume(run_id)` resumes local retryable failure only; uncertain work requires reconciliation and accepted work requires polling. A node error holds its run while leaving other workspaces eligible. Bound node count, tick count, local artifact sizes and runtime. Maintain the deployment's single-worker volume lock; durable claim comparisons add correctness across stale responses.

Attempt fields reserve future paid integration: scope/run/revision/node/attempt IDs, canonical request digest, capability/model/endpoint/adapter revisions, credential version reference, reservation ID, dispatch/ack times, original operation ID, outcome/evidence and claim token. A new request after an unknown outcome is never a resume. Current offline code cannot produce a paid reservation or certify account entitlement.

## Trusted inputs and later live compilation

The present draft validator's profiles are externally supplied. HTTP clients/model JSON must never supply them. The server owns a frozen registry; documentation support, offline adapter tests, account access and live quality are distinct evidence states. Model defaults changing does not rewrite admitted work. New-live, approved-canary and production purposes need separate gates so canary quality evidence is not a circular prerequisite for the canary itself.

Reuse `provider_settings.pin_for_run/load_for_run` only via authenticated catalog/workspace code, with `allow_legacy=False` for new V3 paid work. Account key inheritance copies the encrypted immutable version into the workspace, already supported by `pin_for_run`. Persist key-version/model references; never put raw keys/ciphertext in execution JSON, public API or logs. A missing original key holds accepted work instead of selecting current settings. Account/project entitlement and quota mapping remain unverified, so production provider dispatch remains off.

Future generated references bind a producer node revision/output slot, not an invented hash. A concrete attempt request is materialized only after its dependencies have measured immutable outputs. The request digest then includes actual asset hashes. Final render revision binds measured source assets and the compiled timeline. This distinguishes immutable creative execution intent, immutable concrete purchase request and immutable render result without mutating history when future outputs arrive.

## Cost reservation integration owned by root

`schema.sql` currently recreates `all_exposure` on every Store initialization. `AccountBudget.other_exposure` scans that view across all account workspaces. Root will add `v3_cost_reservations` permanently to schema and the exposure view. A one-time view patch or isolated V3 ledger is unsafe because legacy live generation would ignore V3 spend. Preserve integer cents for the shared guard, with Decimal/microdollar quote detail and explicitly conservative ceiling rounding per reserved operation.

Never treat draft video subtotal as complete quote. Required inputs include exact request/model/mode, generation seconds (not final trim), input/media limits, output text/audio limits, token/billing units, reference costs, maximum creates/polls, scope/revision/request digest, tariff evidence/version/effective period, expiration and account/run remaining exposure. Unknown rates/bounds stay unknown and block live admission. Zero is valid only for an evidenced zero component or clearly labeled local offline work. The current dossier leaves async failure/cancellation and polling billing unresolved; no manufactured complete live quote may erase them.

Reservation requires `legacy_store._budget_guard()` before `legacy_store.tx()`. Compare account and lifetime-run caps and persist reservation/attempt transition in the same guarded critical section before external I/O. Same attempt ID + same request is idempotent; changed digest conflicts. Unknown liabilities remain `reserved` across UTC day/month boundaries. Releasing an undisbursed plan allocation must not release an uncertain dispatched attempt. A complete envelope and its allocated child attempts must not be double counted. Retain already spent planning/TTS when later motion compilation fails. Provider failure/cancellation is not proof of non-charge.

## API and legacy compatibility owned by root

Route `/api/v3/*` only after current authentication, tenant catalog selection, origin/intent checks and `X-Cutline-Workspace` scope validation. The existing generic POST limit is 5 KB; a separate bounded strict V3 reader may allow the validator's 256 KiB without relaxing other routes. Reject duplicate JSON keys, unknown fields/versions and oversized/deep bodies. Root derives scope and profiles; clients submit a draft and opaque asset binding IDs only.

Recommended routes: POST `/api/v3/plans` validates/compiles an offline plan; POST `/api/v3/runs` idempotently admits an offline revision; GET `/api/v3/runs` and `/api/v3/runs/{id}` expose named nodes and progress; POST versioned `/resume` and `/cancel`; GET scoped `/artifacts/{revision_id}` serves registered verified bytes with bounded range handling. No user-supplied path or arbitrary external URL is accepted. Unsupported live requests return an explicit gate error, never silently run a demo.

Legacy `/api/runs`, manifests, accepted receipts and exports keep their current interpretation. V3 must not append arbitrary arrays into legacy manifests or call legacy `Engine.run`, `media.edit_manifest`, `media.render` or `_compile_script`. Versioned serializers advertise supported actions and schema. Unknown future execution versions are a safe hold, never downgraded. Existing hosted admission (`Tenants.admit`) counts only legacy runs: root must extend shared queued/run resource limits or add equivalent cross-version accounting before public V3 admission.

Old workers cannot enforce guards they never had. V3 queue isolation prevents accidental execution, but old `schema.sql` could erase V3 exposure from the shared view. Paid rollback needs deployment/admission fencing, not simply opening a database with an old binary. Accepted/uncertain V3 work requires a compatible reconciler; completed recent V3 exposure still blocks old paid accounting. Offline-only development can proceed before that production rollback rehearsal.

## Concrete inherited hazards to avoid

1. `Engine.tick` selects every queued legacy row without a schema discriminator.
2. `Engine.stage` adopts a file by filename after weak validation; new code must require revision/hash and matching node/attempt evidence.
3. `Store.transition` turns every done/rejected purchase into windowed `exposure`, although async billing may be unresolved. V3 retains uncertainty separately.
4. `providers.Live.submit` currently discards the initial response except interaction ID. Future V3 adapter must retain redacted response/model/media locator as well as receipt.
5. `Live.narrate` enforces a legacy 2–14 second beat and `VOICE_CEILING=10`; neither is a general arbitrary narration contract. Do not reuse it unchanged for longer speech.
6. `media.render` pairs every shot to voice-N, and `edit_video_filter` appends cloned frames. New V3 renderer must use independent tracks and forbid freeze-frame duration padding.
7. `media.atomic` uses `os.replace`. Do not use it to overwrite an existing immutable revision; register fresh revisions and reuse by verified checksum.
8. `media.tool` buffers subprocess output and has only a fixed timeout. Media owner must constrain invocation/output/resources and use shell-free paths.
9. Existing AccountBudget protects per-account separate DBs, but no code yet maps several user keys to one provider project quota. Do not claim key rotation avoids provider limits.

## Required acceptance for this increment

Run through actual API/store/worker/media handler entry points, not only hand-authored expected dictionaries:

* Two and seven shots at the same final duration, unequal visual lengths, independent narration crossing cuts, fully silent output with no synthesis call.
* Actual FFmpeg-produced moving clips and final MP4; verify frame count, 720×1280, 30 fps, complete decode and measured audio boundaries. Preserve source frame-rate rational on conversion.
* Restart after an intermediate artifact commit, after attempt preparation, after accepted receipt and before completion. Reuse completed bytes and preserve hashes/history; no duplicate logical paid attempt.
* Inject lost receipt, known accepted receipt, duplicate completion, stale claim, cancellation in flight, missing or changed asset, unsupported future revision and malformed timeline. These produce explicit safe states.
* Cross-account/workspace asset IDs and forged measured metadata are denied before handler execution. Public JSON omits root paths, keys and receipts belonging to another tenant.
* Same admission idempotency key is replay-safe; a changed draft/scope conflicts. V3 remains absent from legacy queue and legacy checksums/exposure totals are preserved.
* Shared exposure tests cover legacy+V3 race for the last balance and day/month rollover. Offline zero-cost execution cannot enable live dispatch.

Issues #71/#72/#75/#76/#77/#80/#81–#88 receive explicit partial evidence. #89–#94 remain real continuity/quality/calibration work: synthetic moving patterns and structural validity cannot satisfy them. Full provider qualification, source/rights review, production rollout, post-release observation and human creative review remain open. Do not mark broad issues done merely because the new offline export succeeds.

## Evidence inspected

Repository files: `cutline/engine.py`, `db.py`, `schema.sql`, `account_budget.py`, `provider_settings.py`, `workspaces.py`, `public_accounts.py`, `server.py`, `providers.py`, `media.py`, `v3/manifest.py`; V3 ADR, README, provider dossier; source issue payloads #71/#72/#75–#94 in the saved board payload. Provider findings use existing official-source dossier dated 9 December; no extra network research or provider calls were needed to settle this increment's concrete offline interfaces.
