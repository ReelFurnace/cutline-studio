# Director policy before the measurement-provenance correction

`director.py` and `execution.py` are exact source bytes from development commit
`da5daf2e9cab59117173eeb7daf9e979367faca8`. `sha256.json` records their original
paths and hashes, plus the unchanged manifest, registry and journal sources.
These are inert test fixtures, not supported application entrypoints.

The original director uses prompt `cutline.director.v3.1`. Keeping its bytes
lets tests verify the twelve-brief corpus's original prompt and manifest
digests without relabelling them as evidence for the stricter policy. The same
unchanged briefs and responses are separately exercised by the current
director; they remain hand-authored offline fixtures.

The compiler copy is also pinned so a composed candidate containing the
narration-trim correction in PR #174 can reproduce both original policy
sources. A test must not manufacture a historical job with a mixture of the
old compiler and new director and describe it as the original policy.

`tests/historical_director_policy.py` loads the copies under their canonical
module names and restores module and package bindings on exit. Tests bind any
journal references explicitly and use disposable workspaces with network
calls denied. Accepted old evidence remains readable; changed policy holds
pending work without a callback or automatic reprocessing. This does not
qualify a container rollback, target host or live provider integration.
