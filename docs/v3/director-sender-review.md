# Sender-side review of one open Director attempt (#73, #77)

**Offline only.** There is no registration, network opener, key reader, approval
issuer or live command. The public live job still refuses with
`409 DIRECTOR_LIVE_DISABLED`. A match is not permission to use Gemini. It does
not resolve the [public quote's missing terms](prism-standard-quote.md).

## Why a second check?

The [private operator](director-private-operator.md) cannot use sockets. A
separate sender must not trust a mailbox message, a file digest or a stale
dispatch row as a purchase order. This narrow check reconstructs the
[original attempt](director-attempt-authority.md) inside the account lock and
workspace transaction. Only an exact reservation, binding, dispatch and final
opening with **no subsequent event** qualifies. It rechecks the reviewed
request, stored source, model, budget, scope and local launch/restore state.
A prepared, merely claimed, recovered or uncertain attempt cannot match.

* The host must supply a pre-enrolled Ed25519 verification key **outside**
  mutable workspace and request data. The trusted, local, read-only
  `current_signature(cx)` must select independently authenticated evidence for
  this active launch and return nothing when revoked. It must not sign data
  supplied by the sender. The signer’s identity and reader freshness are
  external trust assumptions, **not proven by this repository**. No issuer
  or enrollment workflow is provided.
* The review-only signature covers the original launch binding (including
  nonce, instance, approval, request fingerprint), candidate and tree, exact
  workspace and enrolled project, Settings version and ciphertext hash, terms,
  exact quote and all-in USD cents, one-request limit, Linux boot and the
  original or shorter monotonic launch deadline. No plaintext key, key prefix,
  URL lookup or user-entered project ID establishes ownership. The issuer must
  verify project selection and key enrollment independently in isolated
  Settings, plus billing eligibility, all-in terms, headroom and explicit
  one-call owner consent. The test signer proves none of these.
* An exclusive lease must be active. Lock contention alone does not prove
  process identity or distinguish a restore or recovery. The independent
  reader must check the original supervisor is still live and not recovering.
  This is an observation, not an atomic recall of a future network operation.
* A matching review burns a distinct, durable, no-replace control marker
  before rechecking the signed observation. An interrupted publication or
  late revocation may leave a burned marker. Never clear it to retry.
  A refusal before publication has no send capability. Neither result changes
  the ledger, issues a permit, writes a receipt or releases the hold.

## Reproduce

```sh
PYTHONPATH=.:tests python3 -B -m unittest -v test_v3_director_sender
```

Disposable workspace only. One test observes the original Linux operator at
its blocked fake opener, then verifies timeout and recovery to uncertainty.
Other checks use the real ledger and synthetic authority. The test credential
is deliberately unusable and the 21-cent amount is fictional.

Before any future live operation, qualify trusted host enrollment, a revocable
issuer, actual account-specific terms, a separately supervised and bounded
one-shot transport, encrypted custody and a real independent receipt verifier.
No generic worker or WSGI route should acquire that capability. The signed
review-only schema must never be accepted as a network permit.
