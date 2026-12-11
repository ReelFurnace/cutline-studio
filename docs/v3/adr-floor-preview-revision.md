# Proposed ADR: save a duration-floor preview without creating a runnable plan

**Status:** Proposed for [#84](https://github.com/ReelFurnace/cutline-studio/issues/84), against development `ca7345a`. No endpoint, schema, feature flag, quote or capability is installed by this decision.

## Decision

A new brief may ask for **at least** 61 seconds. Its preferred length is advisory, not a ceiling. Let an authenticated editor save that intent alongside a *proposed* cut, without presenting it as a job the current worker can run. Call this object a **floor preview revision**. A historical assessment of an existing V1 plan answers a different question and remains read-only.

Use an additive, explicitly non-executable revision namespace, outside every existing worker scan, dispatch queue and V1 execution table. Never coerce the object into a V1 manifest or widen V1's 60-second envelope. Keep existing guards, pinned historical readers, account budgets and provider per-clip restrictions unchanged. A second detached lab would not establish whether real API/save/replay or old workers honor this boundary.

**Proposed API/store contract (names illustrative):**
- A separate authenticated preview-create operation accepts only a client intent, candidate editorial plan or immutable scoped authoring reference, and an idempotency key. Resolve account/workspace from the authenticated server context. Revalidate authorization for every read/replay. Never accept client-supplied prices, capability grants, budget authority or raw credential identifiers as authority.
- Seal canonical versioned intent (fixed timebase, floor, nullable preference), planned edit duration, ordered distinct full-motion source requests and placements, trusted reader/capability/resource and tariff versions, and the applicable scoped credential-version reference if present (never its secret). A preview must work without a paid credential; record absence explicitly. A missing or stale policy cannot become spending authority. Atomically bind scope + idempotency key + request digest to exactly one immutable preview ID and response. Changed input under the same key conflicts; an authorized replay returns original evidence, not a silent replan.
- Return the planned duration and shortfall in frames, clearly labeled **planned, not measured**. Record source inputs separately from trims; this is neither an executable quote nor a promise of affordability. No run ID, admission slot, lease, budget hold, operation, paid request, or retry is created. No existing admission, resume or worker entry point may accept this ID. An unsupported reader cannot rewrite it or mutate an old run to a hold.

## First implementation PR: acceptance tests (not executed by this ADR)

Through the real authenticated WSGI boundary and disposable production store code, block network/providers and start with known V1 run/receipt, credential-version pin and outstanding synthetic exposure. Initialize existing schemas and snapshot logical rows before the first preview request.

| Case | Required evidence |
| --- | --- |
| Plan/save | 30 fps; floor 1,830 frames, preference 900. Five distinct legal 15s sources (2,250 source frames) trimmed to 1,845 output frames give zero shortfall. An otherwise legal 1,829-frame edit reports one frame short. Neither preview can start work; no padding or measured compliance claim. |
| Lost response and concurrency | Reopen store, replay or race identical scoped requests: one revision and byte-identical response. Different input under the same key conflicts without mutation. A fresh key creates a distinct revision; policy/key rotation never rewrites the first one. |
| Access and validation | Missing auth/CSRF where required, foreign workspace/account, malformed intent, invalid placements or unsupported profiles fail with no protected-state mutation or leak. GET is read-only. Revoked workspace access cannot replay an old response. Also exercise a cold, missing, or unauthorized tenant: deny before tenant initialization, create no preview storage/schema/sidecars, and distinguish logical no-write claims from SQLite bookkeeping on an existing authorized database. |
| Old workers, receipt and spending | Independently inventory every DB/schema family. Only the specified preview-family rows may change on a successful create; compare all pre-existing V1 rows, receipts, reservations, credential pins and exposure exactly. Exercise current and pinned predecessor startup/worker paths against the disposable workspace. No claim, hold rewrite, slot, operation, generation or external call attributable to the preview. If versions cannot safely coexist, require a separate, reviewed migration and refuse enabling durable writes. |

**Existing evidence, not to repeat:** [intent and historical plan assessment](new-run-duration-intent.md); [uninstalled assessment boundary](duration-assessment-read-boundary.md); [old-worker retirement](duration-worker-retirement-proof.md); [decoded export-floor fixture](offline-export-duration-floor.md); [atomic affordability tests](../../tests/test_v3_affordability_atomic.py). None proves an installed floor-preview save or permits a >60s admission.

**Release boundary:** review implementation, tenant isolation, retention/backup, storage bounds and reader compatibility separately from review of this ADR. Default off; disable new writes on drift and preserve retained originals. Before any executable promotion, qualify the versioned plan → admission → worker → actual export, receipt reuse, source-level costing, and native startup/crash/rollback on the exact proposed image and volume (#76/#146). No scheduling, purchase, provider, or production authorization follows from a preview.
