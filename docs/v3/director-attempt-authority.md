# One-use Director authority (#73/#77)

This is an **unregistered application primitive**, not a live dispatcher.
Neither the Studio route nor any worker constructs it. It has no opener,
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
  the binding atomically. The protected namespace rejects generic reservation,
  intent and outcome paths. The transport must use `issue` and `claim`,
  resolving the original Settings override between the two. Claim commits
  the single dispatch intent before the opener runs. An invalidated approval
  leaves a prepared hold and a permanent refusal; transient budget refusals
  roll back. A race loser, restart or missing acknowledgement cannot resend.
* Acceptance records only the digest of independently retained evidence,
  never a signature, secret or raw operation ID. Unknown and accepted outcomes
  retain the entire hold; neither proves the bill, a valid plan, creative
  quality or permission for media.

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
