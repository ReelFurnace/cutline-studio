# Supplemental dependent-asset handoff (#74)

Base: PR #154 head `03d03a68e4ebb1476a69cc8eb553aacceea7e264`.
This test-only increment adds an explicit dependency overlay to the existing
hand-authored middle-silence supplement. It pins that fixture's SHA-256 and
leaves the original twelve briefs, all their digests, the previous supplement,
and runtime/application code unchanged.

## Honest supported contract

The overlay adds `shot_2.depends_on = ["shot_1"]` while retaining `text_to_video`
and empty `reference_asset_ids`. This is a generic execution prerequisite and
asset-provenance edge. It is **not** a subject-reference/seed/first-frame
conditioning contract. The saved-plan service can express this dependency;
no new capability, API, provider grant or runtime handler is needed.

The test imports the caller-authored offline response into the real director
journal. It then saves and admits the exact source-bound plan through the real
authenticated WSGI routes. Only the two relevant motion nodes are executed using
`cutline.v3.render.offline_handlers()["video"]`, the existing local FFmpeg
`moving_testsrc2` calibration handler. The captured handler delegates to that
unchanged implementation. No synthetic bytes are passed off as a playable MP4.

## Assertions

- The admitted manifest retains the dependency, scope and original shot request.
- The first motion node completes before the dependent node becomes executable.
- The dependent handler receives exactly the expected parent asset, including
  revision, checksum, metadata and producer-node identity.
- The persisted child request pins the exact execution revision and node digest,
  plus the parent's revision/checksum/type/size/metadata digest; its own request
  digest recomputes exactly. The parent asset names the observed producer attempt.
- With the parent uncompleted, all independent roots can be claimed but the child
  cannot; no child attempt exists.
- An asset produced for another run cannot complete this run's parent, even
  though its logical asset/node identity and requested scene are the same.
  The child remains unclaimable. No direct database tampering is used.
- Another authenticated account cannot select the original catalog store; a
  separate catalog-created workspace cannot resolve the parent asset, its path
  or this run's execution revision.
- Sockets are denied and live execution is disabled. No budget records, accepted
  receipts, dispatching/accepted/uncertain provider attempt states or true provider
  authorization appear. Cleanup cancels and drains every disposable run.

Run from the repository root:

```sh
python -m unittest discover -s tests -p test_v3_director_dependent_assets.py -v
python -m unittest discover -s tests -p 'test_v3_director*.py' -v
python -m unittest discover -s tests -p test_v3_runtime.py -v
```

The focused three-test suite passed locally. Missing FFmpeg/FFprobe/prlimit is
an explicit failure here, not a reported successful skip. Exact outputs and
related regression outcomes accompany the independent-review handoff.

## What remains unproven

The real MP4s contain calibration patterns, not the authored door or cat. The
existing text-to-video calibration handler does not use the parent image to
condition the child. Thus these checks establish durable input handoff, not
identity continuity, creative quality, real-provider support or seed replay.
The other graph nodes are canceled; this is not a complete film/export test or
measured audio qualification. It does not exercise every possible corruption
boundary, browser interaction, full application suite, hosted run or deployment.
Existing reference-conditioning rejection remains intact; provider-specific
conditioning/seed acceptance and creative review need separate evidence.
