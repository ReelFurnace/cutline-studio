# Isolated Director HTTPS client (#73 / #77)

**Not installed, enabled, or approved for live traffic.** This private library
adds no route, environment switch, issuer, CLI, account lookup, production
credential, retry, or settlement. The public Director remains disabled. The
offline operator and recovery child still reject sockets. The [public quote](prism-standard-quote.md)
has an unpriced line and cannot authorize this call.

## Host contract

`director_https.send_once` is a separate, supervised process boundary for a
single pre-reserved Director Prism request. It acquires the [same exclusive
launch](director-private-operator.md) **instead of** launching the offline
operator. Never launch both. Any previous nonce/request slot or interrupted
publication is terminal. As in the offline operator, use a pristine isolated
Linux interpreter, no arguments or environment, a dedicated single-threaded
host with no sensitive pre-fork state, external instance/boot/restore
enrollment, and a schedulable supervisor. A parent deadline kills and reaps
the child including a stalled lookup or response. This is not a guarantee
against blocked kernel I/O. The trusted host must restrict egress to the
reviewed endpoint, supply trustworthy system TLS roots and protect its
runtime, mounts, keys and clocks. Python callbacks are trusted local code,
not a sandbox.

* Enroll two distinct Ed25519 **public** keys independently, outside the
  mutable workspace. The reviewer must verify the running candidate, isolated
  host, original lease, current tier, project/Settings enrollment, terms,
  quota and spend evidence. The owner must separately approve the single
  exact purchase. No signer, host or authority is enrolled by this repo.
* Only a trusted child-side loader may reconstruct the journal, immutable
  source, scoped request, original approval, local revocation reader and
  separate Settings and receipt vault keys. Never supply them from web
  parameters or an environment. No key lookup by prefix or raw key URL.
  A project name is not proof that a key is billed to that project.
* The independent reader must return **nothing** on cancellation, changed
  host/launch/terms/ownership or lost freshness. It must retrieve existing
  signed evidence, not sign its input. The [review](director-sender-review.md)
  binds the candidate/tree, launch, version, encrypted Settings row, account,
  project, request, quote, scope, nonce, boot and original deadline. A
  separate account signature binds that review to the qualified all-in USD
  maximum in microdollars (including tax) and current available project cents.
  The exact quote maximum must match **before rounding**, and headroom must
  cover the reserved cents. The owner signature binds the qualified account,
  launch and exact approved cents to one POST without retry. All three must
  remain current and unchanged. The application does not independently prove
  the external facts or turn a quota/budget alert into an invoice cap.
* The child reloads only that workspace's exact sealed Settings version.
  The [attempt](director-attempt-authority.md) commits the ledger claim and
  opening. A fresh review must succeed in the same invocation. Then a
  no-replace, file- and directory-synced intent is published, followed by
  a final authenticated observation. No account or DB lock spans the POST.
  Revocation after the final check cannot recall an in-flight operation.
* The existing strict HTTPS transport sends the reviewed 18,521 bytes to
  the fixed Interactions endpoint with its pinned header credential, TLS
  validation, no proxy, redirect following, media, follow-up or automatic
  retry. A bounded HTTP 200 JSON-type body is quarantined in a separate
  AES-256-GCM slot with authenticated launch and intent. It never enters
  the offline fixture verifier's effect slot. Even `receipt-held` means
  **uncertain**: not provider provenance, a valid plan, creative acceptance,
  proof of charge or settlement. A crash, redirect, error or partial body
  retains exposure too. Use only offline `recover_only` with the original
  binding and no accepting verifier after interruption; never clear markers
  or send again. The protected ledger still forbids generic release.

## Reproduce offline

```sh
unshare -Urn env -i PATH="$PATH" PYTHONPATH=.:tests python3 -B -m unittest -v test_v3_director_https
```

The disposable host uses fictional signatures, an encrypted dummy Settings
row, and the existing fictional 21-cent quote. It rejects all Python socket
events and replaces only urllib's HTTPS handler with a synthetic peer.
It checks the TLS context and exact wire request, not a real TLS handshake.
It tests revocation, a one-microdollar mismatch, insufficient headroom, a
wrong signer/project/vault, timeouts, crashes, redirects, quarantine and
offline recovery. None of these verifies actual Gemini eligibility or billing.
