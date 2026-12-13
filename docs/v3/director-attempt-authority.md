# One-use Director authority (#73/#77)

This is an **unregistered application primitive**, not a live dispatcher.
Neither the Studio route nor any worker constructs it. It has no configured opener,
credential reader, approval issuer, settlement action or live flag. The
negative route test still expects `409 DIRECTOR_LIVE_DISABLED`.

## Boundary

* The only accepted operation is the reviewed [sourced Prism projection](../../tests/fixtures/v3_director/prism-interactions-projection-v1.json).
  Revalidate the saved offline job and its single intent, including source
  context, request, current journal policy and import provenance. The import
  remains unverified and never grants permission. An exact approved quote
  binds the saved intent digest as revision and the **whole transport
  fingerprint**, not just the POST body. The latter includes the authenticated
  workspace, project, original credential version and I/O limits.
* The required trusted local reader must independently reconstruct a current
  owner decision from authenticated, revocable evidence inside the transaction.
  It must refuse a changed candidate/tree, request, account, terms, key, cap,
  consent, safety lease or cancellation; return no approval for revocation.
  Its nonce is single-use in this workspace. No real issuer exists here.
  A digest alone, a budget alert and public price arithmetic are not approval.
* Existing account lock + SQLite write transaction: reserve once and append
  the binding atomically. Both attempt and run belong to the protected
  namespace. All generic mutation paths, including exact reservation replay,
  intent, outcome, release, corrections and other reconciliation, refuse it.
  No protected settlement path exists. Ordinary ledger behavior is unchanged.
* `exchange(request, transport=...)` requires an explicitly enabled, same-scope
  `ControlledHTTPTransport` with an injected opener and pin resolver, but no
  outside permit callbacks. The Director uses these two dependencies in a
  fresh transport with private issue, claim and final-observation callbacks,
  never a fallback opener. The shared HTTP library and historical checks
  are unchanged. Resolve the original Settings override between issue and
  claim. Invalidation before claim leaves a prepared
  hold and a permanent refusal. Temporary budget refusal rolls back.
  A race loser, restart or missing acknowledgement cannot resend.
* After the dispatch intent commits, the Director-only opener requires a final local
  observation. A revocation or expiry observed here denies opening and
  records uncertainty. The irreversible **local cutoff** is this observation
  committing and releasing the locks. No network runs under these locks.
  A later change cannot atomically recall an HTTP request. The opening
  marker is not evidence that bytes left. Time spent observing authority
  reduces the remaining timeout. A post-claim error records uncertainty;
  interruption or a failed write can leave a consumed dispatching hold.
* `record()` accepts no evidence argument. Only a trusted adapter installed
  at construction may attest an independently retained, authenticated
  provider effect for this attempt, request and approval. Neither an intent
  nor an opaque digest qualifies. No such live adapter exists. Without
  evidence the only report is uncertainty. Accepted outcomes require the
  opening marker and store only a receipt digest, not a signature, raw ID or
  secret. Both outcomes retain the full hold; neither proves the bill,
  a valid plan, creative quality or permission for media.
* Private reader errors are never returned, logged or attached as exception
  chains by this boundary. A failed approval read before reservation creates
  no hold. A failed or malformed receipt read after intent records uncertainty
  and refuses acceptance. If that write is unavailable, the original
  consumed claim remains the fence: inspect it, never resend.

## Evidence and limits

`PYTHONPATH=.:tests python3 -B -m unittest -v test_v3_director_attempt`

Tests use disposable SQLite, fictional 21-cent arithmetic, an unusable
Settings version, test-only approval and pin callbacks, denied sockets and
an injected response. They exercise two processes against one database,
not protection against an operator cloning or restoring the database.

Before any paid request, #35 still requires S1 offline completion and
independent review. A separate isolated operator path must attest startup,
restore epoch, candidate, capacity, explicit Settings credential and project
eligibility/quota; verify complete current billable terms and exact owner consent;
provide a killable wall-time limit including DNS, durable private evidence
custody and a real response validator. No production routes, generic worker,
legacy key fallback, retries, corrections or media dispatch are covered.
