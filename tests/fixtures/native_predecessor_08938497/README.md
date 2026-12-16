# Native boundary predecessor: 08938497

This is the first published native **negative witness**, not a managed startup
qualification. [The original commit](https://github.com/ReelFurnace/cutline-studio/commit/08938497bc7b65f16fb3dd2d6ff9772edd3669b0)
added only its test and note to runtime base
`da5daf2e9cab59117173eeb7daf9e979367faca8`. The complete original test
and all its source hashes are retained. Do not modify the historical SHA to
make the current candidate pass.

[manifest.json](manifest.json) lists the exact 50 files in the historical
`cutline` package, the deployment helper and the original test, with their
Git blob and SHA-256. Of the 52 files, 41 are byte-identical to tracked
ordinary sources, 3 already exist in an older checked-in fixture, and only 8
different originals are stored here. When a reused file changes, preserve
its *original* bytes before changing the mapping under independent review.
The provenance mapping is protected by a separate manifest hash.

The five original discovery IDs now select one original test each in an
isolated ordinary directory containing only the verified originals. The
historical process runs with Python isolated mode, no inherited Python
path, no Git history requirement and no network fetch. Its children use
that same historical tree, not the candidate workspace. Runtime-only
non-source assets weren't part of the original native observation and aren't
copied. CI separately discovers the exact-candidate tests in
`tests/test_native_current_lifecycle_boundary.py`.

For review against an existing checkout with history (not required by tests):
compare each matched blob using `git show 08938497:<path>`; SHA-256 the
result. The old test remains SHA-256
`d79f2ed582dcaf96dde8ac861f0bf2050501de51a5b6c849a3d466287147667f`.
