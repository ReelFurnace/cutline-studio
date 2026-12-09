# Independent review: offline calibration accounting

Date: 9 December 2026 (Asia/Kolkata). Scope: PR #131 at
`5726a8aff70998e2ca0d91e7f64004e87d543df9`, three added files. This review
did not author or change the accounting implementation.

## Result

No blocking finding remains for the stated offline accounting helper. This
does not close #94 or establish production quality acceptance. The caller must
provide a complete frozen inventory and already authenticated attempt/reviewer
identities. There is no API route, database mutation, provider invocation or
release authorization in this module.

The exact implementation, documentation and supplied test blobs were checked
against GitHub: `a53a3f29ca74d1d43cbd2853bced5cf9154478e9`,
`3ede89a39fb6326a6c83ca06c57815fba1247132`, and
`d85676039ce68f543f8ec3bdd4cbf3bf45041779`, respectively. They were exercised
on the already reviewed runtime/evidence integration tree, identical to
development `17748ef73f3f71e3f86b44c1329082238f2be3d6` before these additions.

## Evidence

All six supplied tests and five independent regressions passed: **11 tests in
0.237 seconds**. The independent cases verify:

- Missing, excluded and uncertain attempts remain in the complete planned
  inventory, and every genre/defect partition preserves the totals.
- False passes and false failures remain distinct from incomplete comparisons.
  An inconclusive third-reviewer decision preserves disagreement and does not
  become a decisive human label.
- Every one of the eight frozen input digests participates in stale-result
  rejection; input dataclasses remain frozen.
- Exclusions cannot coexist with evaluated human/critic results and thereby
  hide a negative outcome.
- Half-open frame intervals include only their own observed frames; empty
  sampling is reported as zero coverage, and invalid indices are refused.

The supplied actual-media regression generated and decoded a 90-frame,
lossless synthetic video. Decoded pixels contain a three-frame flash at frames
15–17. Sampling frames 0, 30 and 60 observes none of that defect; decoding all
90 frames observes all three. This establishes a specific sampling blind spot,
not an actual provider sampling measurement or a human viewing session.

The primary [Google video-understanding documentation](https://aistudio.google.com/docs/video-understanding#agentic-video-understanding)
was checked during review. It describes default static sampling at one frame
per second and optional adaptive processing. Neither this documentation nor
the synthetic test establishes coverage of an arbitrary generated video.

## Limits and required follow-up

The tuple of eight pins has a documented fixed order. The caller must preserve
that schema and the full attempt inventory; this pure helper cannot detect an
attempt omitted before it is called. Reviewer strings establish distinct
labels only, not distinct authenticated people. These records must eventually
come from a trusted review service and a blinded review workflow.

Per-dimension rubric adjudication, representative corpus coverage across the
required genres/defects, immutable authenticated calibration persistence,
escaped-defect issue linkage and live evaluation remain open under #94.
No percentage is reported without its stated denominator; this helper returns
counts and retains critic/human uncertainty. It grants no repair, purchase or
production decision.

The final PR including these review probes must pass exact-head CI before merge.
No paid call, credential access or production change was used in this review.
