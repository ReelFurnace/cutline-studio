# Verification record: first adaptive director increment

Date: 9 December 2026 (IST). Scope: isolated V3 creative drafts, director response validation and offline evidence. Program: #32; release plan: #33; partial work: #63, #64, #70, #71, #73 and #74.

## Result

**229 offline tests passed. Independent code review and QA found no unresolved blocker to publishing this increment as a draft PR.** The existing application continues to use the legacy generation path. This result does not establish real-model behavior, finished-video quality or production readiness.

The reviewed code candidate is `ff4c3454dcca0c1401ab13f3d5a8269065174696`, source tree `cb0569a8efeadea3f46ff78178e9ae3d554befbe`. Its upstream source baseline is `main` at `7d4911ee335c86933289ed2e15ee16c059f35253`, tree `30a917324a18e20a1cdb9df241a8c356106daecc`.

The reviewed implementation contains 16 added files and no existing-file changes. Publication adds this record and the two review reports, plus a documentation link/issue-range correction. Code, tests and fixture bytes remain those reviewed and tested. The published commit is parented to the real upstream revision; local review commit ancestry is not substituted for upstream history.

## Verification performed

| Check | Evidence and result |
| --- | --- |
| Existing baseline | 170 tests passed before implementation; existing Create/recovery runner also passed. |
| Integrated regression | `python -m unittest discover -s tests -v`: **229 passed in 53.813 seconds**. Includes 33 manifest tests and 26 director tests in addition to the original 170. |
| Recovery harness | `python tests/run-create-recovery.py`: six named browser/recovery checks passed, including lost acknowledgement and input correction. The harness uses a private temporary SQLite application, a fake provider key and no worker. |
| Syntax | Python compilation and Node syntax checks for `studio.js`, `settings.js`, `publishing.js` and `home.js` passed. |
| Patch hygiene | `git diff --check` passed; no legacy imports, call sites, workflows or database migrations were added. |
| Independent generated boundary probe | 100 seeded plans × six checks = **600 assertions passed** at `9fffa56`: valid/permuted plans, one-frame gaps, final overruns, source overtrims and cycles. Validation ran with file/socket operations blocked. The later recurrence fix was independently reverified on the final candidate. |
| Independent final preview/provenance | All 12 cases passed through the director API and actual local preview CLI; 24 stored prompt/manifest digests matched. Privacy omission, uncertain callback failure, oversized response, duplicate input key and recurrence checks passed. |
| Container configuration/build | **Unavailable locally:** the environment has no Docker executable. Hosted CI must supply this evidence before the candidate can advance; no local Docker pass is claimed. |

The final regression environment was Python **3.12.16** with the repository-pinned **cryptography 51.0.1**, FFmpeg and FFprobe. Dependencies were installed in an isolated path; the repository dependency declaration was not changed. Existing media tests exercise actual offline rendering where already covered by the baseline suite; they do not exercise a new V3 renderer.

The unchanged GitHub verification workflow runs on push and pull request, and includes the container check. The separate deployment workflow requires a qualifying `main` push or explicit dispatch. Publishing the feature branch and draft PR is not a deployment. Consult the PR's current checks for hosted CI rather than treating this pre-publication record as a CI result.

## Independent review findings resolved

| Finding | Fix and retained regression |
| --- | --- |
| Cost subtotal could inherit low Decimal precision and round below a ceiling | Explicit arithmetic context now preserves the per-shot estimates and sum, including hostile rounding/trap settings. |
| Invalid Unicode could crash the next correction request | Preserve the bounded original privately, omit invalid UTF-8 from correction input with a reason, and retain bounded correction behavior. |
| A candidate could omit an explicitly required generation mode | Validate required modes against both available profiles and actual candidate requests. |
| Declared recurrence could be invalidated by record order | Validate undeclared originals separately from repeat references; keep ID/timeline semantics independent of array storage order. |
| Fixture state and scene context contradicted the action | Correct door, courier, pendulum, bottle and notebook states; use actual location/time contexts instead of treating every cut as a scene. |

The review also corrected caller-supplied CLI provenance, invalid provenance handling, a duration test masked by an earlier mutation, and explicit unpriced cost categories. These findings were fixed before the frozen candidate was tested.

Read the [independent code review](independent-review-2026-12-09.md) and [QA report](qa-review-2026-12-09.md) for exact scope, attribution and reproduction details. The manager audited dependency/readiness claims separately and recommended a partial draft PR, with all broad implementation issues still open.

## What the corpus demonstrates

The 12 hand-authored cases contain two examples in each requested group. They include 2/4/5/7-shot structures. At 30 seconds, the prism uses one scene and four shots, doorway suspense one scene and two shots, and the bottle demonstration one scene and seven shots. The quiet window story retains one scene and two shots at both 15 and 30 seconds. A narration segment crosses three cuts before a silent ending. Purposeful recurrence and an intentional material transformation remain valid.

These are example candidates, not golden shot-count targets for future model responses. They show the draft schema can represent varied coverage without imposing four clips. They do not prove that an AI model will choose good coverage. Narrated cases still share a simple voice-plus-silent-tail arrangement; independent creative calibration, a controlled baseline comparison and more varied audio/pacing cases remain #74 work.

## Remaining acceptance and next boundary

- #63: actual account/model entitlement, regional and quota evidence, selected voice support and unresolved asynchronous billing questions. The public dossier is available; account-dependent claims remain blocked. Any paid smoke proposal still requires its separate gate.
- #64: proposed ADR ready for review; account assumptions and architecture acceptance remain explicit.
- #70: preliminary PR disposition exists; fresh exact-head integration review, overlapping patch resolution and combined CI remain.
- #71: creative-draft validation is implemented. Trusted tenant assets, measured prerequisites, immutable execution revisions, credential pins, complete costs and runtime admission remain.
- #73: offline directing and correction exist. Durable attempt history and worker/provider-facing execution integration remain.
- #74: versioned fixtures and structural checks exist. Independent creative calibration, baseline comparison and actual request-plan evaluation remain.

`require_execution=True` rejects every candidate at this boundary. `dispatch_authorized=False` remains true of every director outcome. A partial video-output subtotal is never a reservation or complete affordability verdict. Actual-media evaluation, provider purchases, merge, deployment and release are not outcomes of this increment.
