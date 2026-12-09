# Exact-source offline evidence

`tools/v3_candidate_evidence.py` drives the authenticated WSGI plan/admission/run
and export routes and the production `Supervisor.serve` entry point. It renders
three 24-second cases: two silent shots, four narrated shots and seven narrated
shots. Local moving calibration patterns and Flite speech are synthetic software
evidence. They are not examples of provider story quality.

The CLI requires an exact 40-character commit and a clean checkout, records the
Git tree and SHA-256 of every tracked source/fixture/prompt/configuration file.
It independently compares actual file bytes and executable modes against the
named commit's tree, so index flags such as `assume-unchanged`, `skip-worktree`
or disabled Git filemode checking cannot hide changes. It rechecks that identity
after the runs. Outputs must use a new directory
outside the checkout. Python sockets are denied, V3 is explicitly offline and
all provider-spending tables must stay empty. Temporary workspaces use random
fixture-only credentials which are not exported.

Each case retains its manifest, admitted plan, public run, compiled timeline,
actual MP4, caption sidecar and technical verification. The index binds file
sizes/digests to the source candidate. A held case keeps its completed files and
an explicit held index. It cannot become a success because another case passed.

```sh
python tools/v3_candidate_evidence.py --expected-commit "$(git rev-parse HEAD)" --output /tmp/cutline-evidence-new
python tools/v3_candidate_evidence.py --expected-commit "$(git rev-parse HEAD)" --output /tmp/cutline-evidence-new --verify
```

The integrity verifier rejects missing cases/files, modified exports, broken
timeline/asset relationships, wrong candidate identities, symlink artifacts and
creative/production acceptance claims. It recompiles each retained manifest
under the known isolated fixture scope and binds its digest to the plan and run.
Mode, provider/cost gates, node completion and source asset revisions must agree.
A passing index is saved only after these relationships have been validated;
validation failure saves a held index. It checks retained hashes and report
relationships; it does not decode MP4s a second time or authenticate an external
report author. Its lightweight regression fixtures deliberately use non-media
bytes to test integrity only. Actual media is produced/decoded by the separate
CLI run through the real worker and checked by the existing media validators.

GitHub CI must upload the retained output under its exact checked-out SHA. A PR
merge-test SHA can differ from the branch head; the index records the actual
checkout. The release operator must independently verify the workflow run,
candidate tree, trusted artifact origin and required checks. Neither a JSON
index nor its hashes confer release permission or prove human viewing.

This increment advances #101/#103. Full fault/resource/security evidence,
actual provider recordings, human creative review and release decisions still
belong to their respective gates. CI artifacts should retain failures and be
kept for a bounded retention period; they do not contain workspace databases,
credentials or private provider receipts.
