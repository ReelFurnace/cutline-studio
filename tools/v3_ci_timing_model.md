# Detached CI timing experiment

This tool models a different grouping using already-green GitHub runs. It is not
used by Verify, does not produce a shard plan, and does not update any weights.
It never runs test bodies, calls GitHub, or writes artifacts. Do not equate its
projected suite span improvement with measured CI speedup.

1. For two independent runs of normal Verify on the same exact tree, check the
   overall workflow attempt succeeded, as did `frontend`, `offline`, and all
   four `dev_shards`. Confirm the attempt and checkout SHA in the exact GitHub
   artifact names. Save each run's inventory, four authoritative results, and
   four optional diagnostic timings in separate directories.
2. Create `receipt.json` from trusted, attempt-specific GitHub metadata. Supply
   `checkout_sha` (from artifact names), `run_id` (decimal string), `attempt`
   (integer), and `profile` = `Verify/development/ubuntu-24.04`. In `overall`
   supply the attempt endpoint fields `id`, `run_attempt`, `status`,
   `conclusion`, `path`, `workflow_id`, `event`, `head_branch`, and `head_sha`.
   Supply `jobs` keyed by the names above with `id`, `run_id`, `run_attempt`,
   `status`, `conclusion`, and `head_sha` from the attempt-specific jobs
   response; supply `artifacts` keyed by filename with original GitHub
   `id` and `name`. GitHub's PR head SHA and merge-checkout SHA are distinct
   bindings. The receipt is a local operator assertion of metadata, not a
   GitHub attestation; checks detect mismatches, not forgery.
3. In a separate isolated clean checkout at that exact tree, with the recorded
   Python version installed, use the CLI. Discovery may import trusted repo
   modules; the CLI validates shard grouping and test order against independent
   canonical discovery. The two observed artifacts must use the same full
   recorded Python runtime and the checkout must match its Python release.
   The inputs do not establish identical runner image revisions or contention.

```sh
python -B tools/v3_ci_timing_model.py --root /path/to/clean-checkout \
  --expected-commit <exact-clean-checkout-sha> /path/to/fit /path/to/held-out
python -B -m unittest discover -s tools -p test_v3_ci_timing_model.py -v
```

The model uses a deterministic contiguous minimax split over the same
first-to-last module-affinity rule as the canonical inventory. It reconstructs
each shard's measured callback and gap spans exactly. When modeling a new cut,
it counts the entire observed inter-callback gap at both sides of that cut,
since there is no measured distinction between teardown and setup in that gap.
At a former cut now internal to a new segment it retains both observed gap
components. This is a conservative attribution convention, not a guarantee:
moving test groups may affect cache state, setup or contention. The output
compares projected suite spans against the other run's observed canonical
spans in each direction. No cut positions are written out.
