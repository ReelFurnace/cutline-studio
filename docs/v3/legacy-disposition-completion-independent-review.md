# Independent review of legacy disposition completion

Date: 9 December 2026 (Asia/Kolkata).

**Reviewed candidate:** `93c5db1dd8346e1b180bf724a668bc781f020a3b`,
parent `4e6f9fd`. Only the completion record and one added reason variant in an
existing regression differ from that parent. The implementation was not changed
by this reviewer.

**Verdict: no blocking finding for disposition-specific #70 acceptance.**
Closure remains tied to the retained exact regression evidence and reviewed
publication; downstream feature, migration, browser, provider-quality and
production gates are not closed by this record.

The current #70 body was read from GitHub. Its completion criterion is a
reviewable decision about what survives and what replaces each incompatible
path. The new record retains #26 explicitly, with its reviewed head, merged
revision, stable Library pagination and export contract. It records #29/#30 as
consolidated and #31's implementation as superseded, without claiming the old
PRs were individually merged. The concrete duration/pending-ID, count-neutral
narration, rounded-cost, measured-floor and mixed-version requirements remain
assigned to named destination cards. The document distinguishes branch CI and
staging integration from host deployment and production approval.

The test change only adds `SCRIPT_FIELD_FAILURES["shape"]` to the existing
reason loop. Every reason still exercises actual `Engine.stage` and Store
replacement behavior. It preserves all assertions for ordinary-resume refusal,
wrong replacement kind, a single explicit output replacement, unchanged
550-cent cap, retained 10-cent original exposure, 20-cent total exposure after
the next failed attempt, disappearance of further replacement eligibility, and
second-replacement refusal. The separate safety-refusal regression remains
unchanged. This is an Engine/Store contract check, not an HTTP or browser
replacement-flow experiment.

Independent verification at the exact candidate:

```sh
PYTHONPATH=/workspace/scratch/29c524217619/cutline-test-deps:tests \
  python -m unittest test_prompt_contract test_provider_failures \
  test_suggestions test_v3_manifest test_v3_director test_v3_costing -v
node tests/library-pagination.cjs
```

The focused run passed **120 tests in 1.468 seconds**. The actual Library DOM
harness passed its append, failed-page retry and focus behavior. It is a DOM
handler harness, not a browser-engine session. `git diff --check` passed.

This short check supplements the peer's exact-PR disposition audit; it does not
repeat or relabel that audit as a new full review of every PR or every hosted
CI run. No provider request, paid purchase, user-data migration, remote issue
closure, merge or deployment was performed. The larger #71–#74 and destination
feature contracts remain separate acceptance work.
