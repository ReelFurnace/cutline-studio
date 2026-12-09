# Offline calibration accounting increment (#94)

This is a bounded evaluator for a predeclared attempt inventory, not a model
critic or a production quality gate. The caller must freeze the complete
inventory and resolve authenticated review records against exact input
identities; these Python objects do not authenticate reviewers. Each attempt
pins, in order, SHA-256 digests of brief, prompt, manifest, capability,
validator, critic, rubric and artifact. If an artifact is unavailable, use
a canonical failure-record digest and keep the attempt unavailable; do not
invent an artifact hash.

Record two independent human votes where possible, blinded to the critic
and implementation variant. A single vote or disagreement without a
distinct adjudicator is unresolved. Preserve the original votes and
adjudication reason. This module counts proposed critic verdicts rather
than automated quality acceptance. Its data is private review evidence.

The planned count is the denominator for completeness. Report missing,
excluded, critic unavailable, critic inconclusive, and human unresolved
counts separately. False pass = proposed critic pass against decisive human
fail; false failure = proposed critic fail against decisive human pass.
For conditional error rates, divide these by the decisive human-fail and
human-pass counts respectively; report critic uncertainty alongside them.
For agreement on decisive comparisons, use the decisive-comparison count.
Never present these metrics as release readiness or suppress an exclusion.
Group by genre and injected defect; retain each attempt, including failures.

Google's [video-understanding guide](https://ai.google.dev/gemini-api/docs/video-understanding)
(accessed 9 December 2026) documents default static sampling at 1 FPS and
optional adaptive/adjustable processing. Default sampling may miss brief
defects; adaptive sampling does not guarantee coverage. The coverage helper
counts observed frame indices against a known injected interval, independent
of a critic verdict. A regression also creates and decodes an actual lossless 90-frame synthetic
video with a three-frame flash. The local 1-FPS sampling simulation misses
all three bright frames; exhaustive decoding observes all three. This is
software-level coverage evidence, not actual provider sampling, critic
detection, or human full playback. No provider calls are made.

Still open: actual media corpus linked to #74/#92, immutable authenticated
review records, per-dimension adjudication, independent reviewer calibration,
blinded UI, regression issue linkage, real provider evaluation and independent
review of this increment. No acceptance checkbox or card is closed.
