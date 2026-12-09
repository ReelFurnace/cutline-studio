# Independent review: artifact storage recovery

Reviewed implementation: `8daca3b946902ded2548e666fe0a90de3afeb0b9`.
Parent: `f99e3bd`.
Date: 9 December 2026 (Asia/Kolkata).

**Verdict: no blocking defect found within this recovery increment.** The
implementation is suitable for integration and exact-candidate CI. Production
rollout, actual provider behavior, and generated-video quality are separate
gates; this review does not grant them.

The reviewer did not implement this candidate. Review used a separate worktree
at the exact commit. Candidate implementation files were left unchanged. No
earlier forensic reproduction script or external infrastructure was used.

## Findings

The implementation connects a typed local artifact failure to the existing
production `Supervisor.serve()` scheduler. The affected workspace is deferred
and its cached worker is evicted; other workspaces remain eligible. Rebuilding
the worker only requeues stranded run headers. The accepted step, receipt,
credential/model pins, saved locator, cursor window, and financial evidence are
not reset to authorize another purchase.

The supervisor persists its retry state in the existing health tables. A
restart restores the remaining delay. If the run-level marker was committed
before the shared health record, a later ordinary visit recovers that diagnostic
even when the accepted cursor is not yet due. Source inspection and the supplied
serve-loop tests exercise this boundary without adding another scheduler.

Local destination preparation is inside the existing `before_read` gate. Phase,
deadline, cap, and due time are checked first; unsuccessful local preparation
does not commit a provider read intent. The deadline is checked again after the
probe. Thus storage repair cannot reset or extend a retained read window.
Polling/file reads on a marked run and accepted downloads use the local probe.

The native transport converts network failures into `ProviderError` or
`ReadPending`, preserving its existing distinction from artifact `OSError`.
New invalid provider output remains a run-level hold. Previously committed
missing, unreadable, empty, or invalid output can wait for local restoration.
Synchronous script/narration uncertainty retains the existing no-repeat-purchase
rule; a valid output already published can be adopted, while absent output
becomes an explicit uncertainty hold.

Marker clearing is connected to successful validation/publication of the
affected stage or completion of the marked run. Tests confirm that an idle
tick, another successful run, an earlier completed stage, and one repaired stage
with another marked stage pending do not falsely acknowledge artifact recovery.
A precise credential/provider/read-window hold may supersede automatic storage
recovery. Workspace health can then become ready without an artifact-recovered
event or an assertion that the held run succeeded.

## Independent execution evidence

The supplied focused command passed **75 tests in 27.957 seconds**, exit 0:

```sh
PYTHONPATH=/workspace/scratch/29c524217619/cutline-test-deps:tests \
python -m unittest test_worker_artifact_recovery test_worker_supervisor \
  test_legacy_cooperative_polling test_legacy_acceptance_capture \
  test_run_actions test_provider_failures test_account_budget -q
```

Seven separately written tests passed **7 tests in 14.973 seconds**, exit 0:

```sh
PYTHONPATH=/workspace/scratch/29c524217619/cutline-test-deps:tests \
python -m unittest test_worker_artifact_recovery_review -v
```

| Independent ordinary case | Observed result |
| --- | --- |
| Marked polling phase with failed local fsync probe | No interaction GET, no read-count increment, original receipt/pins/window/accounting unchanged |
| Marked file-status phase with failed probe | No file GET, no read-count increment, same retained authority |
| Interaction, file-status, and download caps | Each cap produced the existing explicit read-window hold before another probe or GET; no reset or recovered-artifact event |
| Persistent storage failure through maximum backoff | Probes occurred at simulated times 0, 2, 6, 14, 30, and 62; the final delay was 60 seconds |
| Restart at simulated time 63 | The remaining delay was 59 seconds; another serve interval sent no premature probe or provider request |
| Independent healthy workspace | Its job reached review while the failing workspace remained deferred |
| One marked stage repaired while another remained pending | The repaired stage cleared its own reason; the run marker and deferred health remained, with no artifact-recovered event |

The independent comparisons include original key version, model pins, manifest,
recovery-only flag, cap/mode, accepted step receipt/state, and reservation/exposure
rows. Injected provider submission methods refuse replacement purchases. New
tests run the actual supervisor serve loop and local Store transactions; socket
creation is denied, clocks advance deterministically, and probe/fsync operations
use disposable local files. No paid call or real provider operation occurred.

## Limits retained for the board and release review

These tests qualify scheduling, persistence, and authority boundaries. Their
media validators/renderers and provider responses are fixtures; they do not
establish decoded video quality, live account access, pricing, or provider
retention behavior.

The tiny destination probe proves that an ordinary local write/fsync/rename can
succeed. It does not reserve the eventual video's disk capacity or impose a hard
wall-time deadline on stalled filesystem calls. Synchronous script/TTS, local
rendering, and existing media processes can still occupy a tick. Direct
standalone `Engine.serve()` does not acquire the production supervisor's
persisted recovery scheduler.

Existing legacy artifacts keep their pathname/format-validation contract; this
change does not introduce immutable hashes for every historical output. The
existing saved-inline hash is retained and tested. Global worker/admission fence
failure still stops dispatch rather than being treated as a workspace retry.

Attach this reviewed commit and green exact-candidate integration/hosted CI to
#133 and the #68 acceptance evidence. Do not infer production promotion, creative
approval, or owner release verification from this review.
