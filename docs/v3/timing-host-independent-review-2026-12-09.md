# Independent review: timing-history host allowance

## Decision and source

**Ready for the normal development review/CI path. No blocking finding remains
in this reviewed increment.** This decision covers the read-only host allowance
and its pinned predecessor Python reader evidence. It does not install a host
helper, deploy an image, activate a paid feature or qualify production output.

Reviewed source:

- Commit: `9f293c496cf0667eb50d8a559dc877b31dec3429`.
- Tree: `642e3267d68e55961f0b78ee0a8a8063604a6301`.
- Exact predecessor: `cf460ca6fecb66b89ab6065f825752e204fa2328`.
- Isolated review tree: `cutline-timing-host-independent-review`.

The author kept the candidate frozen during this review. This review changes
only independent tests and this report. It does not amend the implementation.

## Reviewed boundaries

| Boundary | Finding |
| --- | --- |
| Schema recognition | The literal timing fingerprint covers ten persisted objects: both tables, six history guards and both automatic indexes. Discovery includes prefixed names and all attached objects, including case variants. The exact canonical family is required. |
| Metadata and ownership | The only accepted row contains version 1, the exact contract and the canonical bounded account/workspace identity already stored by V3. Each proposal must retain a parent run and that run's execution revision. Missing owners are held. |
| Read-only behavior | The host only inspects SQLite schema, metadata and relationships. It imports no application policy, runs no migration, reconstructs no proposal, reads no media and modifies no receipt. Proposal contents and eligibility remain service checks. |
| Active work | A proposal alone is inert history. An admitted edit is an ordinary graph run and remains subject to the existing queue, attempt and receipt holds. The allowance does not skip those checks. |
| Other contracts | The director fingerprint stays unchanged. Existing asset/review checks, admission locking, image requirements, spending/asset epochs and durable paid-off activation behavior are unchanged by the production diff. |
| Historical reader | The retained Store, API and worker bridge are original predecessor bytes. The loader binds the original Store through old API/worker/review operations and restores its temporary imports on exit. |

The host's parent/revision check is a relational completeness check. It does not
claim to authenticate every value inside a proposal or execution document.
Current and predecessor application readers still validate execution scope and
identity before using a run. The preflight intentionally does not import those
readers or claim that passing its checks makes a proposal admissible.

## Independent evidence

### Exact predecessor source

An independent read-only comparison fetched each retained file's original blob
from the predecessor commit and compared the actual bytes and recorded SHA-256.
All **three retained source files and eighteen unchanged dependencies** matched.
This comparison used committed blobs, not an inference from the current index.

The historical Store hash remains:

```text
32b10e83669c3851ee89cb61a26b715c1bc23fe09020c7c06aa0e8b6f1fdd847
```

The current Store hash is different:

```text
f929a3a01da7cb64a51ab8022b934938b4da34dc151e117c0ad1e58089b480f6
```

The new trusted admission precondition has therefore not been mislabeled as
predecessor behavior. The independent import test also verifies that the
historical `create` signature lacks that argument, and that API, worker and
review bindings all use the historical Store while the bounded context is open.
Canonical module and package bindings are restored after both normal completion
and an ordinary interrupted test operation.

Source-check record SHA-256:

```text
569c59c5e66f5bcb88b6bdc75d3ec9199bcb447fec6c8dbddbfca42f75440010
```

### Actual combined history execution

The added regression populates the same disposable workspace with:

- A completed director job retaining a rejected response and its correction.
- A queued director job.
- An uncertain director callback intent.
- A measured timing proposal and its explicitly admitted ordinary graph child.

The exact predecessor worker then renders a **450-frame, 15-second silent local
calibration video**. Original video and audio generation handlers are forbidden;
director callback replay and legacy run execution are forbidden. The worker
reuses the exact original video revisions and produces only the already admitted
derived edit. The output is probed from its actual saved file.

The assertions compare all director/timing rows and attached schema objects,
the complete parent run and each original source revision record/hash. All
remain unchanged. Completed, queued and uncertain journal states remain the
same. Repeating the already admitted timing request returns its original child.
No nonlocal graph attempt, budget record or spending reservation is created.
The host refuses the active child queue and accepts the settled history without
changing database bytes. Sockets are denied throughout the fixture.

A separate independent test proves the historical API cannot open this retained
history under a different authenticated account scope. It refuses before any
database change, and the current reader remains usable after import restoration.

The independent command is:

```sh
PYTHONPATH=tests python -m unittest test_release_timing_history_review -v
```

All **three independent cases passed in 10.592 seconds** on the final test
source. The tests retain their assertions in source rather than treating a
temporary output as a production artifact. Final independent test-log SHA-256:

```text
f94ffc62356632bc7fff6a2b9b698b834fad35eff6f8a75eccd439073c771a81
```

### Existing composed gate

The author's exact-head composed gate passed **179 tests in 103.220 seconds**.
The reviewer inspected the completed log. This includes all 97 host checks plus
focused runtime, authenticated API, director read/replay and timing-boundary
regressions. That run is reused here; the independent review did not repeat a
large media suite without a new risk to resolve.

Composed-gate log SHA-256:

```text
9dc16f496af285f95f917b67dbb9896a515bcef4b9d46965ab4eef5b7d7d8fba
```

## Compatibility and remaining release limits

No new timing epoch is needed for the narrow behavior observed here: the family
is additive offline history, the predecessor does not consume its proposals,
and an explicitly admitted edit uses the existing execution/source contract.
This is not proof for arbitrary older images, a complete container rollback or
future director-to-run lineage changes. Those changes require their own reviewed
schema and compatibility decisions.

Existing protected spending/asset epochs remain necessary. A data backup that
predates the whole timing family cannot establish that no later proposal was
lost. The helper does not reconstruct that history; verified backup inventories
and post-backup reconciliation remain separate evidence.

The existing helper will continue to refuse an unrecognized timing family until
a reviewed helper is actually installed. Source publication alone does not
change the host. No host, container, registry, browser, cloud account, real
credential or paid provider was used for this review.

This result advances the specific #84/#76 integration. It does not close broad
media acceptance, the twelve-film benchmark, factual/creative quality, human
listening/caption review, current-source CI, host qualification or production
release. The original measured-timing evidence retains its original source
identity and its explicit caption-inconclusive result; this review does not
relabel it as new production evidence.
