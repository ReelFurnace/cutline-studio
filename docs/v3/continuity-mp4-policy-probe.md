# MP4 ingestion is not conditioning approval (#90 / #91)

Evidence base: development `ff5c39a242a556d16677c39bd59777ed311710cb`,
tree `11c28d1ffade28da8a9b9e47456e23be14e78629`. Development matched that
exact revision at the initial check. This independent test-only increment has
no dependency on the separate #154 benchmark branch.

## Reuse and scope

The test calls the existing accepted seven-shot fixture and selector helpers
from `tests/test_v3_continuity.py`, without copying or changing their story,
selection algorithm, approvals, capabilities or expected shot coverage. At this
base that helper file's SHA-256 is
`8ef1efd3de241889a121b0b4919ba913af9bafcef4bbb100dbb60439e005fcb6`.
The optional additional PNG-across-an-establishing-shot case is deliberately
omitted; the existing selector already checks relevant independent/nonadjacent
coverage. No extra conditioning capability is invented.

## Generated evidence and assertions

A versioned JSON recipe drives the existing local
`generate_motion_fixture` handler: three seconds of `moving_testsrc2`,
720×1280, 24 fps, 72 source frames and no native audio. Its 90-frame request
uses the normal 30-fps planning contract. The `fixture-video` profile and
text-to-video/no-reference envelope are unchanged. FFprobe independently
verifies dimensions, frame count, duration, audio absence and complete decode.
The test uses actual locally generated H.264 MP4 bytes, not an empty file or
pretend image metadata. Nothing is fetched from a provider.

After the scoped asset store accepts those bytes as an immutable synthetic
**video** revision, the test verifies its checksum, size and byte identity.
The valid preexisting reference binding and approvals remain intact. Calling
real `ContinuityService.review_reference` with explicit fixture reviewer
credentials and otherwise valid subject annotations returns
`REFERENCE_MEDIA_POLICY`: video ingestion has not created an image approval.
The failed review adds no approval/binding revision. After reopening the same
scoped store, the original selected binding revalidates with identical asset,
document bytes and checksum.

The original conditioned shot still refuses provider preparation with
`CONDITIONING_ADAPTER_UNIMPLEMENTED`; offline execution compilation returns
`OFFLINE_CONDITIONING_UNSUPPORTED` and no executable revision. Neither call
instantiates a provider transport or admits a run. All run/attempt/budget and
spend-reservation counts remain zero. Optional provider tables are checked if
present; absence is reported as zero records, not claimed as a constructed
provider ledger. Socket creation is denied for the entire fixture.

## Reproduction

```sh
python -m unittest discover -s tests -p test_v3_continuity_mp4_policy.py -v
python -m unittest discover -s tests -p 'test_v3_continuity*.py' -v
```

The first focused run passed in 2.038 seconds using FFmpeg/FFprobe
`7.1.6-0+deb13u1`. Its probe was 1,603,420 bytes, SHA-256
`44b6161fb41d647aa61cc74818991ebc4eac051a7f49e29eead7c7cb7564c9ea`.
The test prints a machine-readable `MP4_POLICY_PROBE` record containing actual
measurements, fixture and artifact digests, unchanged binding digest, holds and
zero counts. Disposable workspaces are cleaned normally. These values describe
that run; encoder-version-independent byte equality is not an acceptance rule.
The fixed local recipe is repeatable, while review binding IDs are deliberately
fresh. Exact repeat and related-suite outcomes accompany the review handoff.
Missing media tools fail explicitly rather than creating a successful skip.

## Limits

This is a scoped service/compiler/asset-store policy regression, not a browser
login/session test or an actual cross-shot creative assessment. The pattern
contains no person, prop, geography or meaningful action continuity. Existing
PNG fixtures are synthetic reviewer attestations, not real-world rights or
identity evidence. No provider-rendered video, temporal critic, identity score,
full export, full application suite, hosted qualification or deployment is
claimed. #90/#91 remain open for their dependency-invalidation and actual-footage
acceptance criteria. Adapter support and paid authorization remain unchanged.
