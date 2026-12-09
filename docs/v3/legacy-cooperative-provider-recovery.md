# Cooperative recovery of accepted legacy video jobs

Date: 9 December 2026 (Asia/Kolkata). Advances [#68](https://github.com/ReelFurnace/cutline-studio/issues/68), [#75](https://github.com/ReelFurnace/cutline-studio/issues/75) and [#107](https://github.com/ReelFurnace/cutline-studio/issues/107).

## Problem and behavior change

The shared supervisor visits workspaces fairly, but the previous legacy `Engine.stage` loop could poll and sleep inside a single visit for ten minutes. A pending accepted video or a completed interaction whose file was still processing therefore prevented other workspaces from reaching their next turn.

The legacy engine now yields after each provider unit. Submission, an interaction GET, a Files readiness GET and a media download happen on separate ticks in the production `Live` adapter. An inline response is saved durably and adopted locally on a following tick. Script and narration stages also yield after a completed provider operation. Saved stages are reused when the run is revisited.

Pending work returns to the queue with a durable next-due time. The scheduler skips it until that time and can claim another queued run. It does not sleep inside a provider stage. The supervisor and the existing legacy/V3 alternation can therefore give healthy queues their next turn while an accepted provider operation remains pending.

## Persistent recovery contract

`legacy_polling.py` owns an additive, explicitly versioned table family through the existing `Store.tx` writer fence. It does not modify money tables or step-state enums. Initialization checks the complete table/trigger contract; a partial, unknown or altered family is held without recreating it.

Each cursor is bound to `(run, step, original receipt)` and a digest of the original provider/key/model pins. It retains:

- Recovery phase: interaction polling, file readiness, download, pending inline publication, saved inline result, injected fixture result or done.
- Original canonical file URI, when the creation response provides one. Later inline-only or URI-omitting poll responses cannot erase it.
- Immutable inline-media digest/name/size and private saved bytes.
- The next read time, bounded read-window deadline, per-operation counters, lifetime read count and explicit window number.
- An immutable initial-response journal committed in the same transaction as the accepted step and cursor. Response interpretation happens only after that commit.

Database triggers prevent deleting cursor history, changing receipt/pins, replacing known media identity, lowering lifetime read counts or altering the schema version. BEFORE INSERT collision guards cover declared keys and hidden rowids, so SQLite REPLACE cannot bypass UPDATE/DELETE guards and reset the journal or read budget when recursive triggers are disabled.

The read intention and its count/backoff are committed before the GET. A crash retains that budget and delay. A received inline digest is committed before bytes are published atomically. Initial-response media can be reconstructed from the private journal after a crash without another provider read. For an inline result returned by a later poll, interrupted publication can re-read the original receipt while retaining the expected digest. Changed bytes are held. No recovery path creates a replacement provider job.

The initial-response journal is ASCII JSON, SHA-256 checked and capped at 45,000,000 bytes (covering the existing 32 MB inline-media bound plus base64 and envelope). It is private workspace evidence, never included in run views or event messages. Malformed, unserializable or oversized initial data preserves the known receipt with a constant capture-error marker and holds the run; it cannot authorize another purchase. A failed acceptance transaction leaves the prior dispatching reservation intact and requires reconciliation. A crash before a response is durably recorded remains an uncertain provider outcome, not evidence that the purchase failed.

Journal rows are retained with recovery history; audited retention/deletion remains #106. This contract has not been deployed. An earlier prototype of this helper family is intentionally rejected by exact-schema validation rather than automatically reset.

## Backoff, limits and owner Resume

Interaction polling is limited to 60 reads per ten-minute window, Files readiness to 12, and media download to 3. Pending reads use bounded exponential backoff starting at the configured delay and capped at 60 seconds. Transient GET timeouts, 429 and 5xx errors retain the accepted operation and defer another read; bounded numeric Retry-After can extend the next delay. Unknown contracts and nontransient failures hold the run.

A worker restart does not reset a read window. Expiry or exhaustion holds the run with its receipt and exposure intact. An explicitly authorized owner Resume may open another bounded read window; lifetime counters, receipt, model/key pins and saved media remain retained. The reset must happen inside the existing authorized resume transaction, not in a worker retry.

### Integrated owner Resume hook

`Store.resume` calls these two lines in its existing transaction after updating the run to queued:

```python
from .legacy_polling import resume_window
resume_window(cx, rid)
```

The helper is a no-op for databases without this table family and strictly validates an existing family. Independent integration probes use the real owner Resume action, verify preserved lifetime counters and receipts, and confirm that a corrupt helper schema rolls the queued update back to hold.

## Provider and financial invariants

The production adapter preserves the original receipt and validates the same receipt on each interaction response. It records the initial canonical URI, treats interaction completion and Files `ACTIVE` as separate states, rejects foreign locations and queries, bounds inline base64 before decoding and keeps media reads bounded in size.

Read operations use a ten-second socket timeout. Transient read errors do not imply that a submission was unaccepted. A failed or cancelled interaction follows the existing explicit replacement policy. Existing reservation/exposure behavior remains unchanged: timeout, missing media, cancellation or repeated polling never establishes zero cost or grants a new purchase.

The worker does not borrow a newly saved workspace key. It continues using the run's original key/model pins, and the cursor independently detects pin drift. Already captured inline bytes can be adopted locally by the stage without a provider adapter. The full `Engine.run` and recovery action layer still require the original key for accepted steps, even when inline bytes have been captured; keyless end-to-end adoption is not claimed by this increment.

Fresh script prompts, narration instructions and the fixed-format legacy plan schema are unchanged by this scheduling increment. Dynamic V3 generation remains a separate implementation path.

## Verification and practical limits

New offline tests exercise the actual `Engine.tick` and `Supervisor.serve` paths. A pending accepted legacy operation performs one read while another legacy workspace reaches review and an actual V3 worker claim completes in another workspace. That V3 fixture uses labeled synthetic scheduling bytes; it is evidence of scheduling and graph progress, not decoded video quality.

Other cases cover durable restart/backoff, initial URI preservation, file processing across separate ticks, read-intent crashes, interrupted inline publication, credential drift, strict schema refusal, window exhaustion, explicit window reset and immutable history. Existing provider failure, spending, saved-run recovery and supervisor tests advance explicit bounded ticks instead of assuming an entire paid pipeline finishes in one tick. Money and original-receipt assertions remain in place.

`test_legacy_acceptance_capture.py` injects a process-style exception immediately after the actual SQLite transaction changes `dispatching` to `accepted` and commits. Initial-only URI and inline-byte cases then restart through `Engine.serve`, retain the one original submission and reservation, and finish using the retained evidence. Additional probes cover a crash during inline publication, malformed and oversized observations, private immutable journals, replacement collisions and all-or-nothing acceptance writes. Together with polling, action, provider-failure and budget-contract regressions, 60 tests passed on 9 December 2026. Independent review and hosted CI remain promotion gates.

This change removes the ten-minute in-tick polling loop. It does not make every workspace turn instantaneous. A synchronous script/TTS call, media decoder or render can still occupy its own bounded operation. The current socket timeout is not a strict killable deadline for DNS or slow blocking parsing. Isolated network/media execution, cancellation and measured production latency remain required before claiming full service-level fairness or production latency guarantees. No real provider call, paid request or production deployment was used to verify this increment.
