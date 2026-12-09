# Explicit measured editorial timing revisions — #84

This increment resolves an existing V3 run's speech/timing mismatch by retaining
its actual source assets and recording an explicit new edit. It adds no provider,
credential, pricing, generation or live-dispatch authority. Existing strict
timeline and rendering guards are unchanged.

## The defect and the supported resolution

The twelve-brief director corpus contains ten narrated authored plans. Their
original speech windows are 24 seconds, or 39 seconds for the workshop case.
Measured local `offline-flite-slt` speech does not fill those windows. The existing
`SPEECH_TIMING_HOLD` correctly rejects unexplained dead air or clipped speech; a
valid planning graph is not yet a feasible measured edit.

The new workflow is:

1. Finish and retain the original sources. A held run with completed video and
   narration can be inspected; accepted/uncertain, currently running, cancelled,
   incomplete or incompatible source work remains held.
2. Read the actual source bounds. The authenticated service derives the parent
   execution identity, asset revisions, hashes, provenance, PCM samples/rates,
   original utterance-window evidence and available video seconds from the saved
   workspace. Request bodies cannot supply measurements, paths or source IDs.
3. Make explicit editorial decisions for every existing named visual placement
   and declared silence interval, with a bounded reason. The service does not
   choose a shot count, divide the duration into equal slots, scale every cut by
   a ratio or add silence to make an incompatible plan pass.
4. Derive whole narration windows from actual samples and compile the proposed
   edit. Both tracks must cover the same duration using the retained sources and
   unchanged minimum/target/maximum policy. Missing coverage or unsupported
   timing returns a structured hold with a safe corrective action.
5. Persist the complete proposal and its provenance. An explicit admission
   queues a new immutable execution through the existing shared capacity and
   claim interfaces. The parent remains unchanged. Video and narration nodes
   bind the original source revisions; only local derivatives are recreated.

This is an editorial recovery workflow, not an automatic director or complete
pre-purchase scheduling/quote service. A future plan needing longer source media,
a changed transcript, another take, a new shot, different duration policy or
another generation mode needs a separate creative revision and, where paid,
new exact pricing/authorization. This workflow cannot create that purchase.

## Timebase and original-rate speech

The edit uses integer frames at 30 fps. Each retained PCM segment uses its own
integer sample count and rate. For a whole source utterance:

```text
window_frames = ceil(sample_count * 30 / sample_rate)
rounding_seconds = window_frames / 30 - sample_count / sample_rate
0 <= rounding_seconds < 1/30
```

Calculations use integer arithmetic or exact fractions. The source is not
trimmed, stretched, resynthesized or overwritten. Existing render derivatives
resample to 48 kHz without asynchronous rate compensation; their optional
gain normalization does not change the retained primary PCM. The original
transcript, source request, provider/source provenance and whole sample range
remain bound to the revised execution.

Video is checked by its measured rational duration. A 24 fps source frame count
is not treated as a 30 fps frame count: the compiler derives available edit
frames from source seconds, and the existing renderer normalizes frame rate
while preserving elapsed time. The new workflow admits only trims supported by
both the original request contract and the actual saved source. No freeze
padding, loop, clip-speed change or hidden native soundtrack is introduced.

Caption timing retains the source's existing measured utterance windows and
adds the revised segment's absolute edit offset. Precision remains
`utterance_window`, never word alignment. Missing or unsuitable alignment remains
inconclusive. Full natural speech/pronunciation, first/last-word human listening,
caption readability and factual/creative quality still require their own review.

## Authenticated API

All routes use the existing `/api/v3` authenticated, scoped, strict JSON/Origin/
intent and release-lock boundary and require `CUTLINE_V3_OFFLINE=1`. That feature
defaults off. None enables `CUTLINE_ENABLE_LIVE` or a provider transport.

| Route | Purpose |
| --- | --- |
| `GET /api/v3/runs/{run_id}/timing-inputs` | Read original placements, measured source limits and exact parent identity before choosing an edit |
| `POST /api/v3/runs/{run_id}/timing-plans` | Validate and retain an explicit measured proposal with an exact request identifier |
| `GET /api/v3/runs/{run_id}/timing-plans` | Read compact retained history; each summary explicitly leaves current binding unchecked |
| `GET /api/v3/timing-plans/{plan_id}` | Read one proposal and current eligibility/hold |
| `POST /api/v3/timing-plans/{plan_id}/admit` | Explicitly admit a new local execution with the existing shared capacity authority |

A proposal body supplies `api_version`, `request_id`, `parent_execution_digest`,
an overall `reason`, and two complete decision lists:

- `video`: each original `placement_id`, `source_in_frame`, `duration_frames`
  and `reason`.
- `silence`: each original silent `placement_id`, `duration_frames` and `reason`.

Narration lengths and all placement starts are derived from ordered whole
utterances and explicitly selected silence/video intervals. The service preserves
the source/placement identities and ordering. It cannot add, remove or reorder
shots, scenes, events or audio segments. Zero-length/duplicate entries, booleans
as integers, unknown fields, unsupported transition/overlap instructions and
unbounded reasons fail before a proposal or new run is created.

Admission supplies only `api_version`, a new `request_id` and
`confirmed_offline: true`. The saved proposal, not caller reconstruction, selects
the exact resulting execution. A changed body under the same proposal identifier
conflicts. Exact proposal and admitted-run retries return their existing result
across restarts and lost acknowledgements.

Every new admission remeasures/verifies the original bytes and reconstructs the
same proposal. A trusted database-only precondition inside `V3Store.create` then
rechecks parent cancellation/revision and the complete source inventory in the
final write transaction. This prevents a cancellation/source-record race between
measurement and new-run creation. The optional precondition is server code and
is not a public request field; existing create callers retain their behavior.
An already admitted exact retry returns historical identity without creating a
second run or granting another source purchase.

## Immutable history and financial limits

The helper owns two additive tables:

| Table | Retained record |
| --- | --- |
| `v3_timing_schema` | Singleton version 1, `cutline.timing-revision.v1`, exact authenticated scope |
| `v3_timing_plans` | Parent run, request identifier/digest, canonical proposal/digest and creation time; unique parent/request identity |

The exact application fingerprint is
`9947a0a476b8f94a093b6ee7a8ca0fe9884189d801584b93aa7511029ed99006`.
It covers the two table definitions and six immutable-history triggers. Existing
shape/version/scope must match exactly; unknown attached objects, partial state
or missing guards hold without recreation. Update/delete guards and collision-
rejecting insert guards cover primary, unique and explicit rowid collisions,
including SQLite `REPLACE` with recursive triggers off.

Proposals retain the exact parent execution, original source inventory and
metadata digests/provenance, requested edit reasons, whole speech measurements
and retained alignment evidence, resulting immutable execution, measured timeline
and exact downstream invalidation. A selected-proposal read/admission rederives the saved
decision rather than trusting a recomputed checksum alone. Prior proposals and
parent runs remain history. At most 16 proposals per run, 128 per workspace and
1 MiB per proposal are supported; limits hold without deleting earlier evidence.

The new execution reuses original video/narration revision IDs. The changed
timeline, caption binding, render and verification are new derivatives. Existing
silence intent records are local JSON, not a purchased placeholder soundtrack.
Prior reviews belong to their earlier exact exports and cannot approve the new
render. The service cannot edit ledger rows, receipts, original credential pins,
quotes, approvals or source bytes.

The returned cost description explicitly says no new provider requests and no
paid quote. Local processing is not metered here. Original accepted/uncertain
financial exposure is retained, even where all original media is locally usable;
a new local edit does not settle that obligation. Complete live tariff, joined
ledger/permit authority and paid re-quote integration remain #63/#71/#77/#78/#80.

### Deployment compatibility

The application money validator permits unrelated additive tables, but the
currently reviewed host preflight deliberately rejects unknown `v3_*` families.
**This new family needs its own reviewed read-only host allowance before a
deployment may accept a database containing timing history.** The separate
[timing host integration](timing-history-deployment-contract.md) supplies that
narrowly pinned allowance for review without changing deployment configuration
or the compatibility epoch. It does not install the helper. Unknown history
must remain a deployment hold; do not delete it to bypass the check.

## Evidence and retained duration regression

The versioned [editorial fixture decisions](../../tests/fixtures/v3_director/measured_editorial_edits.json)
are explicit authored inputs for the existing ten narrated corpus plans. They
retain all old drafts and adjust their named coverage with specific reasons.
They are not a runtime pacing formula or independent creative scores. The
[fixture helper](../../tools/v3_measured_timing_fixture.py) also defines delayed
multiple utterances and the retained longer-than-floor case.

The floor fixture begins with a 45-second draft, a 45-second optional minimum
and preferred target, and a separate 60-second maximum. Its complete local speech
measures **755,600 samples at 16 kHz = 47.225 seconds**. The original declared
six-second quiet ending remains six seconds. The measured edit uses **1,597
frames at 30 fps = 53.233333… seconds**, with five shots and unequal coverage.
The four explicitly selected cuts are at 9, 21, 30 and 42 seconds; the final
moving observation ends after the complete take and original quiet ending.

This is the versioned equivalent of the retained 45-second-floor/approximately-
54-second regression from #31. The test starts at authenticated WSGI, queues the
revision through real admission, runs the shared Supervisor and real V3 worker,
renders/decodes an actual MP4, verifies measured coverage and compares decoded
audio against the beginning and end of the original PCM. It denies every video
or narration generation handler during revision execution. Original source
hashes and the complete held parent record stay unchanged.

The suite additionally covers actual two- and seven-shot exports; cross-cut
narration; delayed/two whole utterances within one long take; internal silence;
absolute caption offsets; exact fractional rounding; stale capability/parent/
source holds; original quote/credential/receipt/exposure retention; release lock,
lost-ack and cancellation-race recovery; tenant boundaries and append-only schema.

All media is local calibration footage and Flite speech. Corpus variants reuse a
declared existing calibration take to bound test CPU; the imagery does not depict
the authored stories. Full clip/identity/creative quality and human viewing are
not inferred. These tests are not the full twelve-film benchmark in #74/#101.

Run with project dependencies and actual FFmpeg/ffprobe/prlimit available:

```sh
PYTHONPATH=tests python -m unittest test_v3_timing_revisions test_v3_runtime test_v3_api test_v3_routes -v
```

To retain the three representative test exports, original PCM, proposals,
held/new run records, captions, technical evidence and source/tree/hash index,
set `CUTLINE_TIMING_TEST_EVIDENCE_DIR` to a new output directory. Existing case
directories are not overwritten. This opt-in test artifact output is not a
production setting or provider feature.

## Acceptance boundary for #84 and related cards

| Criterion | This increment | Remaining limit |
| --- | --- | --- |
| Stable placements and pinned source revisions | Existing named track records plus immutable explicit edit rationale and original source inventory | General track/transition extension needs its own versioned contract |
| Independent voice, visual and captions | Whole measured speech, explicit quiet intervals, cross-cut voice, delayed/multiple takes and utterance-window captions | Native audio, overlap/mixing modes and word/phrase aligner qualification remain separate |
| Minimum/target/maximum and clip availability | Original policy preserved; target is not cap; measured floor case exceeds minimum; original source/request bounds checked | New coverage purchases or altered policy require a new creative/priced decision |
| Invalid timing and diagnostics | Missing/changed sources, non-integer/negative/zero bounds, coverage mismatch and unsupported overlap/transition fields hold without dispatch | Supported transition-overlap arithmetic and broader near-boundary/property evidence remain open |
| Durable timeline revision and resume | Exact proposal, resulting execution, source inventory and timeline digest survive restart; original history retained | Broader source replacement/selective repair and client recovery remain #90/#93/#100 |
| Timeline-to-render integration | Real authenticated API, Supervisor/worker, measured MP4/PCM/caption and resource-bound renderer evidence | Full #82 alignment acceptance and complete #101 inventory are not completed here |

Keep broad #84 acceptance open until the remaining supported timeline/transition
and integration criteria are explicitly resolved. This increment advances the
measured-timing gap rather than weakening the guard or treating all other media
work as complete. Default-disabled source availability does not authorize a
paid request, staging-host activation or production release.
