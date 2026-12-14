# External one-shot Prism coordination (#73, #77)

**Offline integration primitive only.** No signing daemon, signing key,
authority enrollment, attestation, network access, activation or payment is
provided. The sender is unchanged. Never install `operators/` in the
[private sender](private-prism-launch.md), Studio, or a public service.
Never copy fixture signers, signatures or accounts to a host.

## Why two windows

* **Prior decision:** nominate one UTC interval of at most **600 seconds**,
  not one day. `Quote` allows a day but `NetworkPermit` does not. The two
  signed prior decisions can be reviewed before the nominated interval.
  They specify the entire offer including its exact start and expiry;
  changes, including to the last microdollar, require fresh decisions.
* **Live release:** only during that interval can two independent services
  release the sender's exact proofs for **one** original monotonic deadline
  on the enrolled Linux boot. The authority and sender must share a trusted
  boot, time namespace and clocks, not a process, keys, permissions or UID.
  Allow margin for publication and launch. Never suspend or clone this host.

## Integration for an independently trusted supervisor

1. Each service must obtain the two distinct Ed25519 **public** key pins
   directly from its own trusted enrollment, never from a request, sender,
   or self-issued host file. Independently validate the reviewed build,
   instance, restore and supervisor state, exact Settings version and
   project association, qualified all-in terms pack and budget headroom.
   The owner authorizes exactly one POST without retries; the reviewer
   qualifies host and account. Neither an estimate nor a top-up is proof.
   If any element is missing, do not issue a prior decision.
2. Use `operators.prism_issuer.Enrollment(reviewer, owner, host, offer,
   sealed_sha256, intent_sha256)`: two pinned raw 32-byte public keys,
   two independently verified canonical ASCII records as bytes per the
   [launcher contract](private-prism-launch.md), SHA-256 hex of the sealed
   Settings row's ASCII ciphertext (not the API key), and SHA-256 hex of
   the independently verified saved Director intent. Provide digests only,
   never ciphertext, secrets, a vault, or database access. The issuer
   reconstructs the fixed POST and pin from the reviewed local fixture.
   The project field is a GCP project ID or number, **not** a display name.
3. Each role derives `plan = enrollment.derive()` locally. Review and
   authenticate the full `plan.prior("reviewer")` and `plan.prior("owner")`
   records respectively; persist their two detached 64-byte signatures
   outside the workspace. They are domain-separated and **cannot** satisfy
   the actual sender. Pin the prior grant itself and authenticate its origin;
   structural checks and nonempty digests do not prove external facts.
4. The trusted supervisor grants **one** window with, for example,
   `deadline_ns = time.monotonic_ns() + 50_000_000_000`, wholly before UTC
   expiry. The local revocable policy reader in each service returns the
   authenticated `plan.window(deadline_ns)` bytes only while this exact
   launch, account, evidence and supervisor are current, otherwise nothing.
   Never derive this return value by echoing the caller's proposed window.
   Terminal cancellation must also withdraw the sender's mounted grant
   immediately and permanently, including after issuance. A revoked,
   failed, expired or interrupted window cannot be extended or retried.
5. Each independently controlled process calls
   `release(enrollment, deadline_ns, reviewer_prior=..., owner_prior=...,
   current=..., slots=..., role=..., ...)` once. Supply **only** trusted
   process-local dependencies: the zero-argument policy reader above, a
   private absolute 0700 durable non-rollback directory unique to that
   service, and (signers only) a local opaque signing operation from its
   own custody. No request-selected callbacks, key export, arbitrary signing
   RPC, environment configuration or peer-provided slot directories.
   Preserve private slot directories across deployment and recovery, and
   enforce one issuing instance per role without alternate replicas.
   * Reviewer: `role="reviewer", sign=...` returns a pair of byte signatures.
   * Owner: `role="owner", reviewed=pair, sign=...` checks the reviewer
     pair and returns the 64-byte final consent.
   * Publisher: `role="publisher", reviewed=pair, consent=signature` checks
     all signatures and returns canonical `proof.json` and `launch.json`
     bytes in that order. No signing capability. Publish using synchronized,
     atomic, no-replace writes to the original authority mount; revalidate
     the grant and publish launch **last**. Invoke the supervised unchanged
     CLI once. Do not pass signer state to it. All errors are terminal;
     protect sensitive records from logs and exception reporters.
6. Preserve every authority and sender marker. Local no-replace slots
   stop duplicate issuance on the same trusted volume, not malicious
   operator rollback. The sender independently rechecks its revocation
   mount, proofs, account and launch slots. A call already in flight
   cannot be recalled. A quarantined reply is not acceptance or settlement.

## Rehearsal only

```sh
unshare -Urn env -i PATH="$PATH" PYTHONPATH=.:tests python3 -B -m unittest -v \
  test_prism_issuer test_private_prism_launch
```

The fake issuers exercise the role sequence in one test process, not OS
separation. The actual launcher runs in its own process with sockets denied
and a fake HTTPS handler. No real authorities, eligibility, live transport,
prices, invoices, creative quality or host policy are tested.
