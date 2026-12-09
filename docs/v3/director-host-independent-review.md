# Independent review of director history deployment recognition

Reviewed on 9 December 2026. The production-source change is commit
`a66ae6f79f1df809eea8ea0490a28cd639bf182c`; the exact reviewed composition is
`ed3e4505de00245db424addc94f0a3670b5eb9bf`. Its parent application source includes
the already reviewed durable journal runtime, including the complete-schema
discovery and explicitly closed scratch SQLite comparison fixes. The runtime
review is recorded in `durable-director-journal-independent-review.md`.

## Verdict and scope

No blocking finding remains for the narrow, default-disabled offline increment.
The standalone host helper can recognize the exact seven-table director history
family without importing application code, creating tables, changing deployment
flags, authorizing a provider purchase or discarding interrupted evidence.

The literal fingerprint covers all 37 objects, including automatic indexes and
objects attached to a journal table under another name. Partial families,
unsupported scope/version, altered guards, missing owners and a correction or
terminal result that skips prior response/assessment evidence are held. Existing
queue, uncertain receipt, budget, review and asset-history checks remain in
place. SQL identifiers come only from the reviewed fixed relation list.

An interrupted final offline intent is inert history: it has no background
consumer or paid authority. Current request handlers already participate in the
shared admission fence. The helper's allowance therefore does not justify
rerunning the intent or accepting a creative verdict. The application separately
revalidates policy, document digests and results on access.

The no-new-epoch decision is supported only for this additive offline family.
Existing asset/budget epochs and image capabilities remain required. A future
live director, changed shared-record interpretation or unknown reader needs a
new compatibility decision. A complete backup predating the journal does not
prove that no later history was lost; backup inventory acceptance is separate.

## Independent validation

Executed the following exact-source gate on the reviewed composition:

```sh
PYTHONPATH=tests python -m unittest \
  test_release_director_history test_release_deploy test_release_admission \
  test_release_budget_contract test_release_review_history \
  test_release_asset_history test_release_asset_epoch \
  test_release_asset_host_review -v
```

**85 tests passed in 2.246 seconds**, exit 0. The local environment also supplied
its isolated installed dependency directory through `PYTHONPATH`. These are
temporary fixture tests; mocked deployment messages in the test output are not
evidence that a host command or deployment occurred.

Separately read the original committed predecessor
`cf460ca6fecb66b89ab6065f825752e204fa2328` with Git and compared exact bytes and
SHA-256 hashes for both retained API/worker-bridge files and all ten shared
dependencies. All matched. Thus the old-reader tests describe the stated source,
not a relabelled current implementation. They demonstrate journal preservation,
absent old director routes and non-consumption of retained local intents.

The forthcoming measured-timing composition changes `cutline/v3/store.py`.
Its integration must retain the historical store source (or prove an explicitly
different boundary), rather than refresh the old hash and call new code the
predecessor. The current review does not silently extend that compatibility.

## Remaining acceptance

Exact published-source CI and normal development-to-staging gates remain
required. No installed host, container rollback, production restore, browser,
paid model or live creative-quality qualification was executed. Feature flags
remain default-off. Whole #73, #76 and the wider release program remain open;
this review accepts only the documented runtime/storage increment.
