# Legacy artifact storage recovery

## Defect and scope

This increment completes the previously unproved artifact-storage branch of
[#68](https://github.com/ReelFurnace/cutline-studio/issues/68). The earlier
supervisor tests covered workspace/database open, claim and query failures.
They did not prove recovery when a local media write failed inside
`Engine.tick()`: that exception became a terminal per-run hold before the
supervisor could observe it. A healthy workspace could progress, but repairing
the affected filesystem did not resume the retained accepted operation and no
workspace storage diagnostic was recorded.

The change uses the existing production `Supervisor.serve()` lifecycle and
persisted retry scheduler. It does not introduce another scheduler, queue,
financial ledger, credential, provider request identity or database schema.
Provider transport remains mocked in all new tests. This is a legacy recovery
increment, not a qualification of generated-video quality or live V3 dispatch.

## Durable diagnostic and recovery behavior

`cutline/artifact_recovery.py` owns a bounded v1 diagnostic. It uses the existing
`runs.public_error` and affected `steps.reason` fields, with the fixed
`artifact-recovery.v1` event stage. Only fixed human-readable messages are
stored. Exception strings, filesystem paths, credentials and provider payloads
are not copied into these diagnostics. Repeated failures of the same marked
run do not append another artifact-wait event. The existing supervisor audit
still records each scheduled workspace retry.

A local `OSError`, missing or unreadable committed output, empty committed
output, or failed validation of an already committed artifact is reported as a
typed storage failure. Native provider transport already translates network
failures into `ProviderError` or `ReadPending`; those existing distinctions are
retained. A newly downloaded invalid provider result is still a per-run hold.
The worker does not treat arbitrary provider/media validation errors as proof
of a temporary filesystem failure.

The typed failure escapes `Engine.tick()`. The supervisor records
`STORAGE_UNAVAILABLE`, evicts that workspace's cached worker and applies its
existing exponential jittered delay, capped at 60 seconds. On the next eligible
visit it reconstructs the worker and changes only stranded run headers from
`running` to `queued`. The accepted/dispatching/uncertain step, original receipt,
credential/model pins, reservation/exposure rows, media locator and recovery
cursor remain intact. Root capacity reconciliation and the global dispatch
fence still execute before and after work.

Recovery is acknowledged only after the affected saved output validates or a
new output is published. A successful earlier stage, an idle cooperative tick,
or a successful unrelated job cannot clear an active artifact marker. For
unscoped preparation or narration-timing IO failures, the marker remains
conservative until that run publishes its verified outputs. A supervisor
restart reloads the original retry delay from the existing health table.
If a crash occurs between the workspace marker commit and the root health
commit, the next supervisor reconstructs a bounded health/backoff entry from
that retained marker, even when the original cursor is not yet due.

An explicit original-pin, provider or exhausted-read-window hold supersedes
automatic workspace recovery. The run remains held with its precise safe
reason. Workspace health may return to `ready` because the worker is available;
that does not imply the held run succeeded, authorize a new purchase, or clear
the retained financial exposure. The original artifact-wait event remains in
history. The helper does not manufacture an artifact-recovered event for that
user-action hold.

## Filesystem preflight before another retained media read

Every accepted media download performs a real, tiny local write, file fsync,
atomic rename and directory fsync in the affected destination before another
download request. When the run is already storage-marked, polling and file
status reads use the same probe because a response can contain inline media.
A marked run also probes before a not-yet-dispatched paid step. The probe
neither consumes a provider read nor changes any paid state.

`RecoveryCursor.before_read(..., prepare=...)` first checks the existing phase,
read cap, deadline and next-due time. Its optional callback is exclusively local
IO preparation: no provider call or nested Store transaction belongs there.
The read intent and counters commit only after successful preparation. The
deadline is checked again after preparation, so a slow probe that returns
after expiry cannot authorize a late GET. Expired cursors are eligible for a
tick even if their stored next-due time lies later, allowing the explicit hold
to take precedence over another automatic storage retry.

The existing limits remain **60 interaction reads, 12 file-status reads, three
downloads and a 600-second window**. The change does not reset any counter,
deadline, window number, total lifetime read count, locator, original receipt or
pin digest. Only the existing explicit Resume action can authorize a new
bounded read window. A local inline result can still be restored from its
original hash without a provider read; changed inline bytes are not accepted.

## Synchronous paid-write uncertainty

Script and narration requests do not gain a new retry authority. If the
provider may have completed but local publication failed, the saved step
remains `dispatching`. At the next bounded recovery attempt:

- A valid final artifact already published before a directory-fsync failure can
  be adopted locally and the original step becomes `done`.
- If no final artifact exists, the existing state machine transitions to
  `uncertain` and holds to avoid charging twice. The paid function is never
  invoked again automatically.

An existing final artifact that fails validation remains held for inspection;
it does not authorize an automatic repeat of the paid function.

Completed artifacts that disappear or become unreadable wait for local
restoration. Their completed paid steps are not reset to ready. Legacy outputs
retain their existing pathname and format-validation contract; this increment
does not claim to add immutable hashes to every historical artifact. The
already existing inline-result hash is enforced during inline restoration.

## Production-loop offline evidence

`tests/test_worker_artifact_recovery.py` invokes the actual supervisor serve
loop, claims, Engine stages, Store transactions, atomic filesystem publication
and durable recovery cursor. Its fake clock advances through waits without
sleeping. Network sockets are blocked. Provider keys, receipts and outputs are
fixtures; media validators/renderers are injected where needed, so these tests
are evidence about recovery and authority rather than decoded video quality.

The principal fault/restart/repair case establishes this sequence:

| Simulated time | Observed behavior |
| --- | --- |
| 0 seconds | One interaction read and one file-status read retain the original URI. The first download returns original fixture bytes, then a real candidate-file fsync is injected to fail. The workspace is deferred; the original step, receipt, pin and budget rows remain unchanged. |
| 1 second | A new supervisor reloads the remaining persisted delay. A healthy other workspace has already reached review. |
| 2 seconds | The real local write/fsync probe still fails. No additional media GET or read-count increment occurs. Backoff advances to the existing four-second interval. |
| 5 seconds | Storage repair is applied. Before repair, the healthy workspace is verified complete and the original reservation, receipt and pin are compared exactly. |
| 6 seconds | The probe succeeds. The second download uses the same original URI; publication succeeds without a second submission. The marker and workspace health recover. |
| Completion | The run reaches review through its saved remaining outputs. The original window/deadline/pin digest remain unchanged; read counts are one interaction, one file and two downloads. Health history is `deferred`, `deferred`, `recovered`. |

Additional cases cover:

- An idle tick and an unrelated successful retained local-owner job leave the
  original active artifact health deferred. Public hosted admission's
  one-active-job rule remains unchanged.
- A run-level preparation fault is not acknowledged by its earlier completed
  script and narration stages while its accepted video is still pending.
- A stop after the run marker commits but before root health/backoff commits
  restores the workspace fault on restart without another provider read.
- Expiry during storage backoff takes precedence over another probe; expiry
  during a successful probe also sends no read.
- A write failure consuming the final download allowance ends in the existing
  explicit read-window hold, without an extra GET or a reset.
- Missing and corrupt completed script artifacts recover after local
  restoration, with no provider adapter loaded or new reservation.
- Synchronous write failure before publication never repeats the paid
  function; a valid artifact published before directory fsync failure is
  adopted without repeating it.
- Loss of the original credential during backoff holds even when a different
  current credential is present.
- Newly invalid provider media stays a per-run hold without workspace retries.
- Changed saved inline bytes wait for the original checksum and recover with
  zero provider reads.

The focused verification command is:

```sh
PYTHONPATH=/workspace/scratch/29c524217619/cutline-test-deps:tests \
  python -m unittest test_worker_artifact_recovery test_worker_supervisor \
  test_legacy_cooperative_polling test_legacy_acceptance_capture \
  test_run_actions test_provider_failures test_account_budget -v
```

Attach the exact frozen commit, observed test result and independent review
before closing #68. Earlier acceptance summaries that described artifact
recovery as proved should be read with this correction.

## Limits and release gates

The probe tests ordinary local write/fsync availability. It neither reserves
enough disk space for a whole video nor gives a hard wall-time bound to a stalled
filesystem syscall. Synchronous script/TTS calls, local rendering and existing
media tools can still occupy a tick. The production Supervisor owns the new
automatic retry; direct standalone `Engine.serve()` callers do not acquire a
second copy of that scheduler.

Independent review and exact-candidate integration/CI remain required. This
work makes no live provider request, account entitlement/pricing observation,
deployment, production promotion or creative-quality acceptance. Those gates,
including #63 and owner production verification, remain separate.
