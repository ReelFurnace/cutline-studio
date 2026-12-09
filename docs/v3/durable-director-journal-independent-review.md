# Independent review: durable director journal

Date: 9 December 2026 (Asia/Kolkata). Reviewer: integration lead, separate
from the implementation author, in an isolated worktree.

**Verdict: no unresolved blocking finding in the corrected, default-off
offline journal increment at `f36681fc4c61988fe09b6c0f8d07ed2aa7ff8314`.**
This qualifies the journal for integration and exact-candidate CI. It does
not close all of #73/#71 or approve live director execution.

## Exact source and corrections

The implementation is `305c462`, followed by the author's unknown-response
state correction `5852213`, the reviewed schema-discovery correction
`b81394b`, and deterministic scratch-connection cleanup `f36681f`. The
original application base is `d934045`, equivalent to merged development
`f180de5`, tree `57c94a07f97a38f65c780acf9031dd2a659cd0b2`.

Source review found that the first journal schema inspection selected only
names beginning with `v3_director_`. It omitted differently named objects
attached to a journal table. That did not satisfy the documented exact-family
contract. The author corrected discovery to include both names and attached
table identities, including the automatic indexes. Expected metadata comes
only from the trusted local DDL in a separate in-memory database. Ordinary
extra-index and benign-trigger regressions now refuse the changed family
without modifying it. The family has 37 objects: seven tables, 21 guards and
nine automatic indexes.

The scratch reference connection now closes deterministically with
`contextlib.closing`. Python's [connection context-manager documentation](https://docs.python.org/3/library/sqlite3.html#how-to-use-the-connection-context-manager)
distinguishes transaction management from closing a connection. This cleanup
does not change the accepted schema fingerprint or journal behavior.

No application file was edited by this reviewer. The review commit adds this
report and two ordinary authenticated API regressions.

## Reviewed behavior

The API uses the server-selected authenticated account/workspace and existing
write intent, origin, body-size and release-admission checks. The new feature
requires both offline execution and an explicit default-off journal flag.
Disabled routes do not initialize the family; retained history survives
disabling the feature.

The source context retains exact supplying identity, inputs, parent/hash and
unverified provenance. A new context does not replace a prior job's binding.
The fixed local source imports the original bounded response sequence; the
request cannot choose a callable, model, credential, account or provenance
grant. Stored source text and structurally valid claims remain unreviewed.

Each intent commits before its callback. Responses bind the exact intent and
original input bytes; assessments commit before a correction can start. A
saved intent without a response remains uncertain. Revalidation can consume
an existing response without repeating its callback. Unknown responses remain
uncertain even before assessment commit. Concurrent replay preserves the
original in-flight attempt instead of cancelling or duplicating it.

Exact request replay resolves the original record. A current terminal result
is reconstructed from immutable inputs and receipts and compared with the
saved result. Changed validation policy yields a hold; original evidence
remains available without being presented as a current acceptance. Context
lineage, attempts, JSON shape and stored resource counts are bounded. The
history route returns identifiers and timestamps rather than materializing
all private prompt/response documents at once.

An accepted draft binds to the same authenticated offline compilation as the
ordinary preview API. It creates no run, capacity reservation or spending
authority. Complete paid feasibility, actual measured timing, factual source
review, provider output quality and production qualification remain held.

The review read the actual callback/observer boundary, API/integration wiring,
schema and transaction checks, context/request identity, deterministic result
reconstruction, concurrency, failure and process-boundary tests. Reads of an
existing job do not create attempts, responses, assessments or results. Fresh
enabled service construction may initialize its absent additive family; this
is not claimed to make every constructor a read-only operation.

## Independent execution

At `b81394b`, the complete focused group passed **76 tests in 24.834 seconds**:

```sh
PYTHONPATH=tests python -m unittest test_v3_director_journal \
  test_v3_director test_v3_api test_v3_routes -q
```

That includes real WSGI, temporary SQLite, ordinary process-exit boundaries,
the twelve authored planning cases and actual local route/media regressions.
The only subsequent runtime change was deterministic closure of the temporary
schema-reference connection. Its source was inspected; the author's final
30-journal-test result was retained separately, not represented as another
independent execution of the 76-test suite.

At final `f36681f`, two new independent tests passed **2 tests in 0.153 seconds**:

```sh
PYTHONPATH=tests python -m unittest test_v3_director_journal_review -v
```

| Additional ordinary boundary | Observed result |
|---|---|
| Repeated authenticated summary/evidence reads and explicit resume after an unmatched intent | State stays uncertain; no source invocation, response, assessment, result or financial/run row is added |
| Exact API replay after a policy change | Original job identity is retained, current result is held, historical evidence is readable, and no source invocation or admission occurs |

The fixture disables socket creation and uses disposable local stores. No
earlier forensic script, live provider, browser/proxy route, external account,
host operation or user-data migration was used. Whitespace checks passed.

## Remaining release and product scope

The separate host preflight allowance must independently recognize the exact
family and preserve existing spending, asset, review, queue and receipt
contracts. This runtime review does not approve that later host increment or
an arbitrary fallback image. Exact combined CI and staging promotion remain
integration gates.

Public responses are imported caller data. There is no actual model-response
quality result, factual-source approval, automatic paid correction, complete
quote/admission bridge or product-facing director editor in this increment.
Keep the broader #73/#71 cards open according to their own acceptance. The
user's production-verification and paid-call boundaries remain unchanged.
