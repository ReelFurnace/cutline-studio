# #84 private long-silent duration and restart edge evidence

This adds hosted test coverage only, based on development
`d04258d633021f6f4019e6852c2d075af05c7a23`. It does not change the app,
compiler, renderer, capability, default-off state, public activation,
provider rights, or spending.

## Evidence already observed

- [PR #267's merged native fixture](https://github.com/ReelFurnace/cutline-studio/actions/runs/49982607812)
  verified 1,830 actual private native frames across uneven moving slots.
- [PR #271's merged private WSGI/worker/Review fixture](https://github.com/ReelFurnace/cutline-studio/actions/runs/49996052086)
  verified the genuine 1,830-frame app route, restart after first source,
  default and immediate-predecessor claim fences, and its exact Review
  evidence boundary. Creative status remained inconclusive.
- [Exact prior development](https://github.com/ReelFurnace/cutline-studio/actions/runs/50012002070)
  passed post-merge Verify before these tests.

## New hosted checks (not yet executed)

| Measured program | Authored minimum | Actual unequal cut lengths |
|---|---:|---|
| 1,801 frames (60 + 1/30 s) | 1,801 | 299, 377, 338, 367, 420 |
| 1,817 frames (60 + 17/30 s) | 1,811 | 317, 386, 329, 365, 420 |

Both go through the ordinary WSGI private long-silent admission and actual
workspace worker with the private profile explicitly enabled on a fresh
isolated owner scope. Compile and admit original minimum-only policy (no
user target/maximum). Stop after native Render and Captions but before
Verify. Reopen the real workspace; all pre-Verify source/timeline/MP4/VTT
asset IDs and hashes must be unchanged, and no export may be offered until
exact Verify finishes. One new Verify attempt records the exact frame,
timestamp, AAC coverage, per-slot motion evidence and original media hash.
Read the exact served MP4/VTT through WSGI; create Review, restart, replay
the same Review request and require the original immutable binding.
Verify no budget reservation or provider call. The native evidence is
technical, not a human creative result.

The separate non-media test rejects 1,800 frames with a 1,801-frame floor
and 1,817 frames with an impossible 1,818-frame floor before any plan or
queue row is saved. Existing 1,831-frame rejection and default/legacy holds
remain covered by the established fixture.

The two odd counts exercise non-integer-millisecond mux clocks that 61.000 s
did not. A host/container clock mismatch cannot be treated as a pass; attach
the actual Verify failure by exact run and preserve the existing thresholds.

No arbitrary 60+ duration coverage, alternate long shot counts, long speech
or captions, provider assets, staging or public operation is claimed. The
private profile is explicitly five distinct clips and full silence, and only
these specific positive examples are requested from hosted CI.
