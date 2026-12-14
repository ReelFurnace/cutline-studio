# Owner-only Prism launch adapter (#73 / #77)

**Uninstalled.** This is a separate Linux operator, never a Studio command,
web request, worker, CI launch or permission to spend. Production images do
not include these tools. The only rehearsal uses a throwaway vault and
fictional authority. Do not copy rehearsal values to a real host.

## Rehearse the installed layout without a provider

```sh
unshare -Urn env -i PATH="$PATH" PYTHONPATH=.:tests python3 -B -m unittest -v \
  test_private_prism_launch test_v3_director_https test_v3_director_sender \
  test_v3_director_attempt test_v3_prism_quote
```

The new integration test installs the CLI pair in private temporary folders.
It runs preparation in an empty-environment isolated interpreter, invokes the
launch script with only urllib's HTTPS handler substituted and socket creation
denied, and verifies ledger history, one exact synthetic POST, receipt
decryption and replay denial. Without an isolated network namespace the
prep CLI must refuse; the test then uses the same journal function on a
throwaway account. It also exercises revocation, wrong owner signature and a
replaced receipt vault before any reservation.

## Provisioning boundary

* Use the dedicated account and [operator isolation contract](director-private-operator.md).
  Root of the immutable installation is a private directory containing
  `runtime/{cutline,tools,tests/fixtures/v3_director}` from one qualified tree,
  `enrollment/host.json`, and an independently published `authority/` mount.
  Exclude bytecode, links and unrelated files. Only the fixtures, not the
  test harness, are deployed. Trust the interpreter, dependencies, CA store
  and read-only mounts independently. Restrict network egress to the reviewed
  endpoint. The local bundle digest is a drift check, not authentication of a
  compromised interpreter or mount.
* Outside the installation, prepare a private isolated root with #220's
  `workspace/` and a sibling `controls/` **outside workspace snapshots**.
  The restore supervisor provisions a private empty `admission.lock` and
  `epoch` (64 lowercase hex bytes with no newline). Preserve both through
  launch and recovery. Keep the #220 `settings.fernet` and the independent
  32-byte AES-256 `receipt.aes` in two separate, non-nested private vault
  folders. Directories 0700, records 0600, single-link regular files, all
  owned by the dedicated operator UID. Expose enrollment and authority to
  this UID as read-only; only the independent host authority may update them.
* From that isolated root, in a network namespace with only loopback,
  run the absolute installed interpreter with an empty environment and
  `-I -B -S /absolute/installation/runtime/tools/private_prism_prepare.py`.
  This **writes once** to a fresh Settings workspace. It saves the
  hand-authored offline Prism control, not a model result. Its output is
  only a job ID and instance inventory digest. An independent verifier must
  validate these, never enroll automatically. Preserve any partial state.
* No signing keys belong on this sender. An external, revocable issuer must
  correlate the active supervisor and restore state, project-to-Settings
  enrollment, qualified invoice terms, headroom and exact owner decision.
  Never blindly sign caller-provided payloads. Publish the following records
  atomically using the repository's canonical ASCII JSON, no trailing newline.
  Keep all files and private identifiers off GitHub. Withhold the launch
  record until the set is complete. On cancellation or drift invalidate
  the grant on that mount (e.g. a permanent `REVOKED` entry) immediately.

## Exact record fields, no defaults

1. `enrollment/host.json`: `candidate`, `tree` (40-hex reviewed commit and
   tree), `runtime` (bundle SHA-256 from the separately verified artifact),
   `instance` (verified instance digest), `workspace`, `controls`, `settings`,
   `receipt` (four distinct absolute nonoverlapping directory paths),
   `settings_sha256`, `receipt_sha256` (private file digests), and
   `reviewer`, `owner` (distinct, independently pinned 32-byte Ed25519
   public keys, lowercase hex). A configuration file alone is not enrollment.
2. `authority/offer.json`: `job`, `project`, `version`, `nonce` (one-time
   SHA-256), `issued`, `expires` (UTC epoch seconds, within qualified tariff
   window, no more than 600 seconds apart), `terms_sha256` (digest of the independently
   reviewed evidence bundle), `invoice_max_microusd` (positive, tax-inclusive
   **upper bound**, not an estimate), `approved_cents` (ceiling of that number
   divided by 10,000), `project_available_cents` (independently supported).
   The reviewer must first bound input and generation including thought,
   minimums, granularity, extra fees, SKU/time scope, FX, tax and rounding.
   If not bounded there is no qualified offer. Never use the intentionally
   incomplete [public scenario](prism-standard-quote.md) as that offer.
3. `authority/launch.json`: `approval` (DirectorApproval fingerprint),
   `nonce`, `request` (scoped transport fingerprint), `deadline_ns`
   (original boot's monotonic deadline, positive remaining time of at most
   60 seconds entirely inside quote validity). Derivation is in
   `private_prism_launch.reconstruct`: the signed terms digest covers the
   entire enrollment and offer. The POST is fixed to the exact Prism wire,
   60-second timeout, 524288-byte response limit and no redirects.
4. `authority/proof.json`: `review`, `account`, `owner` (each a 64-byte
   Ed25519 signature, lowercase hex). Independently reproduce the canonical
   three statements in [sender review](../../cutline/v3/director_sender.py)
   and [HTTPS proof](../../cutline/v3/director_https.py). The reviewer signs
   both the sealed-version review and the qualified account statement.
   The separate owner signs only the exact one-POST/no-retry purchase tied to
   them. No in-process signer, prompt, raw secret or environment override.

## One invocation, never a retry

Only after all gates pass, the trusted single-threaded supervisor runs its
absolute isolated interpreter with empty environment, no arguments after
`-I -B -S /absolute/installation/runtime/tools/private_prism_launch.py`.
No automatic restart. The supervised child takes the existing one-use lease
path, verifies the three proofs again under account guard, checks the separate
vaults, and reserves under the actual Director transaction before the stock
sender can claim. An interruption can consume slots even before a reservation.
A redacted `receipt-held` means an encrypted quarantined response **only**.
No response is published, billed as settled, or accepted as a plan here.
Any other result also requires offline inspection with the original binding;
never clear markers, release the hold, replace the attempt or resend.
This adapter does not create an external trust service, issue authority, prove
actual tariffs or provide a provider-receipt verifier. See
[the sender contract](director-https.md) for residual host assumptions.

See [external one-shot coordination](prism-issuance.md) for the separate
offline role primitive. It is not an enrolled service or a launch grant.
