# Independent review: explicit measured editorial timing

**Verdict:** no blocking finding for the bounded, default-disabled offline
increment at `5930893752cdc644de4418306e498e72e24f059b`, tree
`355b3672e21267ef6d0766588b05a69b1ef26ce9`. This review does not close the broader
[#84 timeline acceptance](https://github.com/ReelFurnace/cutline-studio/issues/84),
authorize a deployment or approve provider generation. The implementation author
and reviewer are different agents. No implementation file was changed in this
review increment.

## Reviewed boundaries

The review covers `cutline/v3/timing_revisions.py`, its authenticated API routes,
the optional trusted precondition inside `V3Store.create`, the versioned editorial
fixture decisions/helper, supplied tests and the implementation contract. Related
execution, asset, worker, timeline, rendering, admission and WSGI code was read to
check how the new paths reach existing authorities.

The service takes explicit decisions for named original video/silence placements.
It derives whole speech windows from verified original PCM samples and converts
using integer arithmetic. It cannot add, remove or reorder coverage, rewrite the
transcript, change the original minimum/target/maximum, replace a source purchase,
or inject a caller-supplied measurement or source path. Unequal visual coverage
remains an editorial decision; this increment introduces no duration-to-shot-count
formula. Its scope is recovery of an existing measured edit, rather than the full
idea-to-director product path.

Parent selection checks the saved scoped execution, every node identity and the
actual source binding. Unfinished, cancelled, accepted or uncertain source nodes
hold. New proposals and admissions remeasure source bytes and reconstruct the
same decision. The final write-transaction precondition rechecks cancellation,
parent revision, proposal and source inventory after the admission authority is
acquired. The independent source-pointer race regression confirms a change at
that boundary inserts no child run and creates no budget row.

Each new source node binds the original opaque asset revision. The shared worker
rechecks that artifact and completes the bound node without entering a new video
or speech handler. The parent execution stays historical. The supplied financial
regression retains the original accepted receipt, credential/quote identity,
reservation and 100 simulated cents of exposure through admission; the service
contains no ledger-update or purchase path. This is local preservation evidence,
not account/provider billing verification.

Exact admission retry is deliberately different from a new request. Once a child
has been admitted, its original request ID returns the same historical identity
even if the parent was later cancelled or its bytes became unavailable. The
independent regression checks this without acquiring another admission. A new
request in that state is refused. No replay grants paid authority or creates a
second local run.

The timing schema is an exact additive family with immutable update/delete and
insert-collision guards. Primary, composite unique and hidden-rowid replacement
cases are covered by the supplied tests. The independent review additionally
checks orphan prefixed views, indexes and triggers before initialization: all
hold without creating or repairing the timing tables. The current host helper's
unknown-family hold remains explicit; no compatibility allowance is implied by
application support.

## Independent validation

Six additional ordinary disposable regressions passed in **55.661 seconds**:

- Orphan timing-prefixed schema objects hold without history initialization.
- Another authenticated account scope cannot select the parent or proposal.
- A source pointer changed during actual admission is refused before child insert.
- Exact admitted replay remains historical after cancellation/missing bytes;
  a new request is held.
- A 24 fps source uses rational elapsed seconds for the 30 fps edit; named
  decision input order does not reorder the original placements.
- A fully silent source plan retains explicit silence and creates no narration
  node or audio purchase, while leaving its parent unchanged.

The tests reuse the supplied real retained-source fixture and deny socket
creation. They do not regenerate the three representative exported films.

```sh
PYTHONPATH=tests python -m unittest test_v3_timing_review -v
```

The author's exact-head gate was inspected: **59 tests passed in 218.665 seconds**
across timing, runtime, API and routes. Its actual Supervisor/WSGI/worker export
test prohibits video and narration generation during the revised runs, compares
parent records and source hashes, fully verifies the resulting exports, and
checks original-rate decoded PCM/moving coverage for the floor fixture. The
review does not mislabel that author-run gate as a second independently executed
render suite.

All **31 retained files** in the supplied gate index were independently rehashed.
The reviewer also ran bounded local media probes on each actual MP4 and validated
the retained timeline, proposal execution identity, timeline digest and exact
source bindings. No provider, host, cloud or browser action was performed. The
[machine-readable review evidence](evidence/measured-timing-independent-review-2026-12-09.json)
binds the reviewed source, tests, media index and export digests.

| Retained case | Shots | Actual duration | Caption evidence |
| --- | ---: | ---: | --- |
| `suspense_door_30` | 2 | 559 / 30 = 18.6333… seconds | Measured utterance windows |
| `recurring_glass_30` | 7 | 707 / 30 = 23.5666… seconds | Measured utterance windows |
| `floor_45_natural_54` | 5 | 1597 / 30 = 53.2333… seconds | **Inconclusive** |

For the versioned floor regression, original speech is 755,600 samples at 16 kHz,
or **47.225 seconds**. Its whole-speech window is 1,417 frames; the original
180-frame quiet ending remains explicit. The complete edit is therefore 1,597
frames. The original minimum and preferred target both remain 1,350 frames,
with a separate 1,800-frame maximum. This provides the retained #31/#84
floor-is-not-cap timing evidence. It is not a claim that the floor export's
caption, pronunciation or creative quality passed.

## Remaining acceptance and release gates

Broad #84 stays open. Supported transition/overlap arithmetic, wider boundary
and constraint cases, a full source-replacement/selective-repair workflow and
the remaining #82/#86 integration acceptance need their own evidence. These
three outputs do not constitute the twelve-film #74/#101 benchmark. Calibration
imagery does not depict the authored stories, and this reviewer performed no
human viewing/listening assessment.

The floor case's `caption_status: inconclusive` must remain visible in quality
and alignment work. Measured utterance windows are never word alignment. No
review of an older export can approve the new rendered artifact.

The timing family needs a separately reviewed read-only host preflight allowance.
The corrected asset-history reader/migration/host contract retains its own
integration gate; this review does not replace that earlier independent review.
Current account capabilities, pricing, joined spending/dispatch authority, live
provider qualification and production verification remain unchanged and held.
