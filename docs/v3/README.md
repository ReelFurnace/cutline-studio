# Cutline V3: adaptive planning and offline execution

This directory tracks the [production video program](https://github.com/ReelFurnace/cutline-studio/issues/32). Merged development supplies a creative draft/director contract, durable offline graph, authenticated API, scoped asset revisions, measured local video/audio rendering, shared capacity/spending contracts, conservative provider recovery and durable review history. A valid creative draft alone cannot dispatch generation, reserve money or certify a finished video. The [architecture acceptance record](architecture-acceptance-2026-12-09.md) identifies the exact inspected snapshot, accepted offline invariants, observed evidence and remaining live/release gates. Earlier checkpoints retain their original source and validation scope.

## What the foundation changes

The existing application connects four narrative beats to four narration files and four visual clips. V3 represents narrative events, scenes, shots, recurring entities, reference assets, audio and timeline placements separately. A scene can contain several shots, and one narration segment can cross several visual cuts. Coverage can vary with the brief while the duration stays the same.

`cutline/v3/manifest.py` validates a bounded `cutline.v3` creative draft. Its structural schema is suitable for passing to a future structured-output adapter; its Python validator additionally checks reference types, dependency cycles, timeline coverage, source trims, continuity declarations, resource limits and caller-supplied capabilities. Optional minimum duration, preferred target and hard maximum remain separate. The default product timebase is integer frames at 30 fps.

`cutline/v3/director.py` builds a versioned directing request for an explicitly supplied model callback. It validates the completed response, keeps claim/source references for nonfiction, and permits only the configured number of corrections. A callback exception stops the loop because the submission outcome may be unknown. There is no default network adapter or credential lookup.

The application server now exposes a separate, authenticated V3 API when `CUTLINE_V3_OFFLINE=1`; the default remains disabled. Its composite worker runs both legacy and V3 queues under the shared supervisor. V3 execution uses local synthetic motion and speech only. Historical paid work retains original provider pins and conservative recovery authority. The [architecture decision record](adr-001-adaptive-production-contract.md) accepts the bounded offline design, with [independent acceptance recorded](architecture-acceptance-independent-review-2026-12-09.md). The [original execution contract](execution-increment-contract-2026-12-09.md) remains historical implementation context. Production migration and rollback qualification remain separate gates.

## Working with the draft contract

Use `parse_and_validate_manifest(payload, capabilities=profiles)` for a UTF-8 JSON string or bytes. `profiles` is a caller-owned mapping of frozen `CapabilityProfile` objects; it cannot be defined by the model response. A profile supplies supported modes, request duration increments, reference bounds, sizes and any known video-output rate. The returned manifest is a defensive copy.

Inspect `result.valid`, structured `result.issues`, `result.digest` and `result.quote`. Validity applies to a creative draft only. `require_execution=True` still returns `EXECUTION_NOT_SUPPORTED` at this draft API. Trusted code instead calls `compile_execution` with a server-owned capability registry, authenticated scope and resolved immutable asset bindings. The separate execution revision and persistent graph are the worker's authority. Public callers cannot provide credentials, filesystem paths, measured metadata or a live-execution grant.

The draft quote is a **partial video-output estimate**. It uses decimal arithmetic and applies minimum billing and duration rounding per shot before summing. Unknown prices stay unknown. A subtotal above a supplied budget can reject a draft; a smaller subtotal does not establish affordability or authorize spending. The separate `costing.py` contract covers complete charge categories using integer microdollars and a shared account ledger. It retains uncertain exposure and requires authoritative settlement evidence. A qualified account-specific live tariff and actual provider dispatch integration remain unfinished; no paid V3 path is enabled.

Use `plan_draft(brief, model=callback, capabilities=profiles)` for the director boundary. The brief contains genre, audience, factual mode, narration preference, duration policy, source records and explicit required generation modes. The default is one callback and no correction. Additional calls require explicit `max_model_calls` and `correction_limit`, with a ceiling of three total calls and two corrections.

`DirectorResult.to_dict()` produces a bounded summary without raw response or source statements. `include_content=True` deliberately exposes retained private evidence and the full draft; persist that only in an appropriately protected tenant store. Prompt and response digests identify the evidence used in each attempt. `dispatch_authorized` remains false for every outcome.

The separately gated [durable director journal](durable-director-journal.md) persists authenticated source-context revisions, imported response attempts, rejections and source/claims/execution bindings. It commits intent before the fixed local callback, retains uncertainty across restart, and never labels imported material as newly model-generated. `CUTLINE_V3_DIRECTOR_JOURNAL` defaults off. The [standalone deployment allowance](director-history-deployment-contract.md) checks its exact retained schema and preserves the existing release holds. Measured timing, factual source approval, complete paid feasibility, installed-helper review and full restore/rollback qualification remain separate gates.

## Offline checks

From the repository root, with Python 3.12 and `requirements.txt` installed:

```sh
python -m unittest discover -s tests -p 'test_v3_*.py' -v
python -m unittest discover -s tests -v
python tests/run-create-recovery.py
```

The full suite also needs FFmpeg/FFprobe, Flite support, fonts and `prlimit`. Run `python -m cutline.v3.preflight` to exercise the actual motion/speech tools. CI runs that prerequisite before the suite and inside the built image without network access. Staging candidates additionally build and exercise an ARM64 image. A local environment without Docker cannot substitute for that container evidence.

The first increment's [verification record](verification-2026-12-09.md) includes the exact reviewed code tree, 229-test result, independent QA evidence and resolved review findings.

The [isolated restore rehearsal](isolated-restore-rehearsal.md) covers a real synthetic three-database catalog, original-receipt reconciliation, immutable media integrity and conservative recovery holds. Its [independent review](isolated-restore-independent-review.md) and [current integration checkpoint](isolated-restore-integration-2026-12-09.md) distinguish the original exact-source dossier from the combined application gate. This preparation evidence does not activate a production restore or paid dispatch.

Planning fixtures are hand-authored examples with synthetic capability profiles. The execution harness additionally generates actual moving calibration-pattern MP4s and local Flite speech, then compiles, renders and decodes their exports. It exercises two, four and seven shots with the same total duration and independent audio. These are software fixtures, not AI-provider recordings. Passing them cannot establish narrative relevance, identity consistency, factual truth, natural voice quality, pacing quality or audience response. The [media contract](media-execution-contract.md) records the exact supported offline profile.

The [quality report contract](quality-report-contract.md), merged in PR #127, separates technical validity from creative acceptance. The merged [durable review service](durable-quality-review-service.md) binds authenticated account attestations to exact artifacts and retains immutable sessions, evidence and decisions. The [human review interface](human-quality-review-ui.md) adds an explicitly gated review flow and protected evidence navigation. Its DOM/API tests simulate declarations; they do not establish actual human viewing or independent reviewer identity. Missing trusted factual context keeps overall quality acceptance held. The [calibration module](calibration-accounting.md) accounts for complete predeclared attempt inventories. Actual browser acceptance, real human viewing, source evidence and provider-quality calibration remain #92–#94/#100. The architecture acceptance record identifies its exact inspected application snapshot; later candidates retain separate evidence.

## Provider evidence and next integration steps

The [dated provider dossier](provider-capabilities-2026-12-09.md) links primary documentation and distinguishes documented model capabilities from unresolved account access, quota, asynchronous billing and media-quality evidence. Its [machine-readable companion](provider-capabilities-2026-12-09.json) is research evidence, not a production capability registry.

Continue in dependency order:

1. Retain the independently reviewed bounded architecture decision and exact evidence in #64. Account capability and complete live-pricing evidence remain #63/#80; unresolved modes are unsupported and cannot activate paid dispatch.
2. Validate the integrated runtime through current CI and retain the remaining criterion-level evidence for #65–#78. The [legacy acceptance audit](legacy-acceptance-audit-2026-12-09.md) distinguishes closure candidates from incomplete cards.
3. Complete migration/restore/rollback fencing and the live money/receipt integration; existing offline graph and shared-ledger tests do not establish those release gates.
4. Complete provider contracts and adapter integration in #80/#85/#88, then continuity assets, media critics and full quality/calibration acceptance in #89–#94. The default-disabled HTTP library has no live worker/permit integration or qualified hard network time limit. Natural provider speech and word alignment remain unqualified. Suggestion-budget reconciliation remains #79.
5. Integrate the V3 creation/storyboard/export experience, offline end-to-end evidence, security and operations before the separately approved release gates.

The [native delivery board](https://github.com/orgs/ReelFurnace/projects/1/views/1) and [release plan](https://github.com/ReelFurnace/cutline-studio/issues/33) track the remaining production work. #64 may close once the final architecture decision, examples and independent sign-off are recorded; that closure does not complete #63 or any implementation, quality, migration or release card.
