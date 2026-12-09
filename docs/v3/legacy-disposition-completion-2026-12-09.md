# Legacy PR reconciliation — 9 December 2026

This records the disposition-specific acceptance for #70. It does not complete
the downstream V3 product, browser, live quality, migration or release gates.
Those remain open in the destination cards below.

## Exact reviewed sources

| PR | Reviewed head | Decision |
| --- | --- | --- |
| #26 | `dca2a0b7a7c1fdf9cb8e4fcc48aba977bd289c48` | Retain merged Library pagination and export work; merge `249eea39bfd1860203330a7baf095eee6e10b8a0` |
| #29 | `08018f4461a3f8a86a594dde71b8b4df9cf6fc4d` | Close as consolidated by #128 and retained by #130 |
| #30 | `b20c454ccaf8d1719449aa6c47853182835fd5d0` | Close as consolidated by #128 and retained by #130 |
| #31 | `88008eaac8b2a397702ebb04c60ef46609449e88` | Supersede implementation; retain the requirements mapped below |

The fresh independent audit read GitHub metadata and discussions and compared
the merged runtime's exact local equivalent `a31f800fed58536a45c55f870c64c9f108b5dd6a`.
#128 merged at `9ab2caadcb873cbcce35648399c9796b941bd9f6`; #130 merged at
`17748ef73f3f71e3f86b44c1329082238f2be3d6`. Their final CI runs were
[48223300923](https://github.com/ReelFurnace/cutline-studio/actions/runs/48223300923)
and [48223508065](https://github.com/ReelFurnace/cutline-studio/actions/runs/48223508065).
#132 promoted that source tree to staging, with passing
[staging CI 48225654651](https://github.com/ReelFurnace/cutline-studio/actions/runs/48225654651).
These are branch integrations, not host deployment evidence.

Fresh GitHub reads also found successful historical exact-head CI for
[#29, run 48050409548](https://github.com/ReelFurnace/cutline-studio/actions/runs/48050409548),
[#30, run 48054973238](https://github.com/ReelFurnace/cutline-studio/actions/runs/48054973238),
and [#31, run 48055720836](https://github.com/ReelFurnace/cutline-studio/actions/runs/48055720836).
Those historical green runs do not resolve the documented integration/product
findings or approve their old branches for production.

The earlier detailed rationale remains in `development-legacy-review-2026-12-09.md`.
This record replaces the preliminary #125-only disposition, without changing
historical artifacts or claiming the old PRs were merged individually.

## Retained and intentionally changed behavior

### #26: Library and exports

Retain the stable `(created, rowid)` pagination order, authenticated cursor
validation and loading behavior, clean MP4 and separate caption exports, and
the existing captioned-export controls. Saved legacy exports retain their
contract. V3 API export ownership and actual 2/4/7-scene export evidence are
separate additions in #128/#130; they do not certify completed V3 browser UX.
Browser-specific unfinished acceptance remains in #66/#69 and the creation/
storyboard cards. The ordinary pagination harness and caption-export tests
remain part of the repository verification gate.

### #29: bounds, error compatibility and whitespace

The consolidated implementation derives model-facing field bounds from the
compiler, keeps safe field-specific failures, and normalizes ordinary narration
wrapping without truncating words or making another model call. Existing render
pairs retain their original validation contract.

The exact historical reason `Gemini did not return exactly four storyboard beats.`
remains eligible for one explicit script-output replacement with previous
exposure retained. Current shape and action errors share that bounded path;
safety refusals do not. This increment adds the current shape reason to the
existing end-to-end one-replacement test, retaining its 10/20-cent exposure,
unchanged cap, wrong-kind refusal and second-replacement refusal assertions.

One input-policy difference is intentional: #29 accepted tabs inside new visual
fields, whereas the consolidated #30 policy rejects those control characters.
Narration wrapping remains accepted. The original named rogue-planet fixture is
covered by broader compiler/bounds/handoff and ten-topic structural fixtures,
not a claim of byte-for-byte fixture preservation or factual-quality approval.

### #30: strict output contract and creative limitations

`cutline/prompt_contract.py` is byte-identical to the reviewed #30 blob
`9b9b586405b7e381ed0c2549238b319d66ed34fd`. It retains strict JSON, duplicate-key
rejection, finite numbers, bounded input/depth, reasoning-only part exclusion,
exact field sets, prompt hygiene, safe errors and saved-artifact protection.

Word counts are guidance. Partial or purposeful repetition remains permitted;
the old blanket partial-repetition criticism does not describe this reviewed
policy. New V3 manifests use explicit recurrence and narrative review.

Exact-four/global-anchor/per-beat behavior remains for admitted legacy work.
Story-led new generation, natural audio and actual creative/factual quality
remain owned by #73/#74, #48 and #92–#94. Closing #30 does not close them.

### #31: superseded code, retained product acceptance

Retire the universal duration-derived clip count, coupled narration/shot arrays
and old queue-migration approach. The replacement is an adaptive story graph,
independent measured tracks, concrete executable quotes and explicit compatible
rollout gates.

| Useful requirement | Destination and concrete acceptance |
| --- | --- |
| Optional minimum is a floor, separate from target and maximum | #71, #84, #95; genuine per-run opt-out and no silent coercion |
| Story determines shot coverage | #73; no `ceil(duration/8)` or universal exact-four rule |
| Natural speech independent of shots | #81/#82; count-neutral prompts, one passage across cuts and several utterances in a long take |
| Full executable affordability before prerequisites are bought | #77; retain 45s / 430¢ lower bound versus 454¢ rounded executable total as a labeled test-tariff example |
| Measured output may exceed the floor | #84/#101; 45s floor to approximately 54s moving footage, or versioned equivalent, without sped-up/clipped speech or fake padding |
| Pending identity survives duration/flag/preference changes | #95, preserving #65; reconcile original ID/payload before any new submission, including reload/workspace change |
| Mixed-version and restore safety | #76/#109; preserved receipts, compatible writer/reader checks, explicit migration and verified restore evidence |
| Complete moving coverage and original-rate audio | #81/#82/#84; measured immutable assets, explicit insufficiency holds and no unsupported stretch |

The precise duration-pending-ID case is now recorded in #95; count-neutral
narration wording is recorded in #81. The concrete rounded-cost and measured-
floor cases are recorded in #77, #84 and #101. No unique requirement is discarded
because its original implementation branch is superseded.

## Evidence and completion boundary

The independent fresh audit passed **120 supplied tests in 1.546 seconds**:

```text
python -m unittest test_prompt_contract test_provider_failures test_suggestions \
  test_v3_manifest test_v3_director test_v3_costing
```

Its supplied tests establish bounded contract, error, manifest, director and
costing behavior. They do not establish provider quality or actual browser use.
The added shape-error regression requires the exact candidate's fresh focused
verification and hosted full CI before merge. Those results belong in the PR.

The completed candidate passed the same 120-test group in 1.451 seconds and the
existing Library DOM harness. Independent review repeated them successfully
(120 tests in 1.468 seconds plus the Library harness). After integration with
the reviewed cooperative polling source from #133, all 16 provider-failure
tests passed in 0.453 seconds. Full hosted CI remains the final merge gate.

Disposition acceptance is complete only after these decisions, linked tracking
cases and the passing reviewed regression are retained. Feature acceptance stays
on the destination cards. No provider calls, user-data migration, host rollout or
production approval is implied by this reconciliation.
