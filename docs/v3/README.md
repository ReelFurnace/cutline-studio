# Cutline V3: adaptive director foundation

This directory describes the first isolated implementation increment for the [production video program](https://github.com/ReelFurnace/cutline-studio/issues/32). It introduces a creative draft contract and an offline-testable director. A valid draft cannot dispatch generation, reserve money or certify a finished video.

## What the foundation changes

The existing application connects four narrative beats to four narration files and four visual clips. V3 represents narrative events, scenes, shots, recurring entities, reference assets, audio and timeline placements separately. A scene can contain several shots, and one narration segment can cross several visual cuts. Coverage can vary with the brief while the duration stays the same.

`cutline/v3/manifest.py` validates a bounded `cutline.v3` creative draft. Its structural schema is suitable for passing to a future structured-output adapter; its Python validator additionally checks reference types, dependency cycles, timeline coverage, source trims, continuity declarations, resource limits and caller-supplied capabilities. Optional minimum duration, preferred target and hard maximum remain separate. The default product timebase is integer frames at 30 fps.

`cutline/v3/director.py` builds a versioned directing request for an explicitly supplied model callback. It validates the completed response, keeps claim/source references for nonfiction, and permits only the configured number of corrections. A callback exception stops the loop because the submission outcome may be unknown. There is no default network adapter or credential lookup.

The application server, legacy worker, database, renderer and web interface do not import this new namespace. Historical paid work keeps its existing recovery meaning. The [architecture decision record](adr-001-adaptive-production-contract.md) explains the later execution boundary, migration and rollback requirements.

## Working with the draft contract

Use `parse_and_validate_manifest(payload, capabilities=profiles)` for a UTF-8 JSON string or bytes. `profiles` is a caller-owned mapping of frozen `CapabilityProfile` objects; it cannot be defined by the model response. A profile supplies supported modes, request duration increments, reference bounds, sizes and any known video-output rate. The returned manifest is a defensive copy.

Inspect `result.valid`, structured `result.issues`, `result.digest` and `result.quote`. Validity applies to a creative draft only. `require_execution=True` returns `EXECUTION_NOT_SUPPORTED` even for an otherwise valid draft. Trusted tenant assets, measured media, immutable execution revisions, credential pins, complete cost reservation and persisted graph execution remain later work.

The quote is a **partial video-output estimate**. It uses decimal arithmetic and applies minimum billing and duration rounding per shot before summing. Unknown prices stay unknown. Video inputs, provider text outputs, reference inputs, planning, narration, repair attempts, rendering, storage and export remain unpriced categories. This does not assert that every provider charges for every category; a later complete quote may establish a zero charge from evidence. A subtotal above a supplied budget can reject a draft; a smaller subtotal does not establish affordability or authorize spending.

Use `plan_draft(brief, model=callback, capabilities=profiles)` for the director boundary. The brief contains genre, audience, factual mode, narration preference, duration policy, source records and explicit required generation modes. The default is one callback and no correction. Additional calls require explicit `max_model_calls` and `correction_limit`, with a ceiling of three total calls and two corrections.

`DirectorResult.to_dict()` produces a bounded summary without raw response or source statements. `include_content=True` deliberately exposes retained private evidence and the full draft; persist that only in an appropriately protected tenant store. Prompt and response digests identify the evidence used in each attempt. `dispatch_authorized` remains false for every outcome.

## Offline checks

From the repository root, with Python 3.12 and `requirements.txt` installed:

```sh
python -m unittest discover -s tests -p 'test_v3_*.py' -v
python -m unittest discover -s tests -v
python tests/run-create-recovery.py
```

The full suite also needs the repository's existing FFmpeg/FFprobe and font prerequisites. The unchanged CI workflow includes Python and browser JavaScript syntax checks, the recovery runner, Docker Compose validation and an image build. A local environment without Docker cannot substitute for that container evidence.

The first increment's [verification record](verification-2026-12-09.md) includes the exact reviewed code tree, 229-test result, independent QA evidence and resolved review findings.

Fixtures are explicitly hand-authored offline examples, using synthetic capability profiles. They demonstrate variable coverage, independent audio and deterministic rejection behavior. They are not provider recordings or newly generated videos. Passing them does not prove model compliance, factual truth, visual motion, identity consistency, voice performance, pacing quality or audience response.

## Provider evidence and next integration steps

The [dated provider dossier](provider-capabilities-2026-12-09.md) links primary documentation and distinguishes documented model capabilities from unresolved account access, quota, asynchronous billing and media-quality evidence. Its [machine-readable companion](provider-capabilities-2026-12-09.json) is research evidence, not a production capability registry.

Continue in dependency order:

1. Review the architecture and capability evidence, resolving the remaining account questions in #63 and #64.
2. Finish #71's trusted execution validation and #72's versioned API/legacy serialization after the open-PR disposition in #70 is accepted.
3. Implement durable graph claims, migration fences, complete account-wide exposure and reconciliation in #75–#78.
4. Add measured narration, alignment and audio/timeline rendering in #81–#88; complete the provider contract and adapter in #80/#85/#88, then continuity assets and media critics in #89–#94. Budget display reconciliation remains #79.
5. Integrate the V3 creation/storyboard/export experience, offline end-to-end evidence, security and operations before the separately approved release gates.

The [native delivery board](https://github.com/orgs/ReelFurnace/projects/1/views/1) and [release plan](https://github.com/ReelFurnace/cutline-studio/issues/33) track the remaining production work. The first draft PR does not close the broad architecture, manifest, director or benchmark issues.
