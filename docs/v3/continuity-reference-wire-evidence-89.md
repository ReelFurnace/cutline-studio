# #89: Offline subject-reference input qualification

Baseline: development `6e57bb98c524fc3e178c455e1a68d34990a62b40`,
tree `760ac48cae0c8e9d073ca7049ea721e90faf8991`. This is a fixture-only
qualification of the missing selection-to-input step. It does not change
the executable adapter, authorize a run, or close #89.

## Evidence boundaries

| Layer | Verified or documented scope |
| --- | --- |
| Manifest and Director (#44, #45) | Accepted offline prerequisites. A valid draft or shape is not permission to use account assets or generate media. |
| References (#138) | Immutable bible, approval, and per-shot binding; actual stored PNG, review, rights-attestation and scope checks; deterministic source selection after reopening. [Exact hosted #138 evidence](https://github.com/ReelFurnace/cutline-studio/actions/runs/48231704383). Its historical closure does not supersede [#89's Dec 11 reopening](https://github.com/ReelFurnace/cutline-studio/issues/89). |
| Documented mode (#63, #80) | Google's [Omni 1.2 subject-reference example](https://aistudio.google.com/docs/omni#subject-reference) shows a REST `input` list with inline base64 PNG image parts before a natural-language text part. Documentation describes six images total, up to three per character and two characters. Application selection currently enforces its aggregate planning limit; do not treat it as a validator of those documented per-character limits. |
| Optional mode override | Google describes the [task field](https://aistudio.google.com/docs/omni#tasks-parameter) as a fallback; its allowed values include `reference_to_video`. The subject-reference REST example does not send the field. This fixture uses that example's shape and retains the bound prompt byte-for-byte, without introducing legacy frame/reference control tags or treating image order as a declaration of start/end frames. It does not assert that a real model will choose the intended mode from that prompt. |
| Execution and account (#85) | [Hosted development evidence](https://github.com/ReelFurnace/cutline-studio/actions/runs/49829820113/job/153540870884) covers a text-only synthetic receipt path, not conditioned dispatch. The current reference path stops before adapter submission, pricing, budget mutation, or graph admission. |

## What the new fixture checks

The test-only projection uses the actual scoped, reopened `ContinuityService`
and the existing seven-shot story. It takes images in the saved manifest's
order and checks that every part decodes to the selected PNG and agrees with
the immutable media revision, SHA-256, and exact approval. The four relevant
single-reference cases, the two-image handoff, and the two text-only
locations are explicit in
`tests/fixtures/v3_continuity/omni_subject_reference_candidate_v1.json`.
The extra interchangeable two-character portrait is omitted from the test
pool so that the expected handoff order does not depend on fresh UUIDs.

After withdrawal of a selected fake approval, the saved binding stays
immutable and the current service prevents projection from that revision.
The same valid conditioned binding still fails the real service, graph
compiler and adapter preparation with their specific hold codes; the
disposable run, attempt, spend and budget records remain empty. There is no
`PreparedRequest`, provider transport, network, persisted base64 body,
file upload, response delivery choice, or caller- or model-supplied media URL.
The projection lives in tests, not in the application.

## Still required

An independently reviewed executable conversion would have to pin the exact
conditioning mode and all image/character/size bounds, revalidate current
approval for the exact frozen input, and combine it with qualified admission,
quote/consent, worker and receipt handling. In particular, six 8 MiB PNGs under
the local per-image approval limit do not necessarily fit an inline request:
the encoded aggregate plus JSON and prompt require a separate budget. Do not
infer encoding, upload, billing, or authorization approval from the example.

Test-account credential/project binding, entitlement, region, price bounds,
assurance that the exact intended mode actually executes, and real receipts
remain gated by #107/#113/#114, with separate paid authorization. First/last
frame interpolation, image-to-video, reference video, mixed inputs and visual
identity/continuity assessment are not qualified by this fixture; #90/#91
retain their separate dependencies and evidence. Authored for hosted Verify,
not a claim that tests or real media generation were executed locally.
