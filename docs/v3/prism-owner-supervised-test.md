# Separate owner-signed S1 Prism test (#73, #77)

**Draft, uninstalled, operator-only.** This is a specifically authorized
alternative test path for a single, already saved synthetic Prism planning
fixture. It is not available in the website, CI, worker or Docker image.
The existing dual-signature sender and production kill switch are unchanged.
Approval to build this CLI is not approval to run the live request.

## Trust boundaries and exact limits

- Install one reviewed immutable runtime, including this operator, the
  #221 launcher helpers and the exact saved Prism fixture. Pin the reviewed
  candidate/tree, helper/runtime digest and operator file SHA-256 in the
  owner-controlled enrollment. Use the **existing owner public pin**, not a
  key supplied with a request. The private signing key never belongs in the
  runtime, sender, Settings vault, repository, or test harness.
- Use the dedicated throwaway workspace from the #221 offline preparation:
  one Settings override, one valid offline Prism draft, no old jobs or
  spend reservations, no inherited or production key and no restore.
  Existing controls and receipt vault stay separate, private, and outside
  workspace restore. Do not copy or reset a used workspace.
- Operator must independently source and review the underlying rate,
  generation limit including thoughts, account tariff, taxes, rounding,
  ancillary exclusions and spend headroom. Put evidence in the private
  canonical `verified-terms.json` and bind its digest in the offer.
  The signed ceiling is a local authorization limit, not a Gemini hard cap
  or billing settlement. **No supplied evidence or uncertain maximum means
  no launch.** This alternative refuses every offer over **100 USD cents**
  and offers with expiry outside 600 seconds. A new exact owner signature
  is still required for any launch. The direct short credential smoke is
  not this fixture, quote or permission.
- Sender must be externally confined to the tested Gemini TLS relay with
  no default route, no ordinary proxy and no network outside its isolated
  namespace. The CLI also checks for loopback-only interfaces and exact
  FQDN-to-loopback mapping. Treat this as defense in depth, not a claim
  that inspecting interfaces authenticates external relay policy. Pin
  interpreter and CA store and use an empty environment. No redirects.
- One immutable signature binds purpose, instance, boot, monotonic
  deadline (at most 60 seconds remaining), request/body/scoped quote,
  candidate/tree, credential version and sealed row digest, tax-inclusive
  evidence, headroom and one-call intent. Verify it again during atomic
  reserve, claim, credential resolution and immediately before opening.
  A revocation marker blocks the send on the next observation. No
  authorization exists in a previously recorded intent.

## Local operator procedure

Use the #221 isolated Python startup, but install the operator outside
application packaging: `runtime/operators/prism_owner_test.py`. Create private
sibling mounts `owner-test-enrollment/` and `owner-test-authority/` instead of
the dual-signature directory. Do not overwrite the dual-signature controls.

- Enrollment `host.json` has fields `candidate tree runtime operator instance
  workspace controls settings receipt owner settings_sha256 receipt_sha256`.
  The format is the #221 host record without `reviewer` and with the exact
  `operator` SHA-256. The owner pin is raw Ed25519 public bytes in lower-case
  hex. Establish the source of this pin independently of the authority
  records. The test-specific install must be read-only to the sender.
- Authority `offer.json` uses the #221 offer fields; `verified-terms.json`
  is the complete reviewed evidence package matching its SHA-256.
  `window.json` contains only `deadline_ns` on the enrolled Linux boot.
  Pin all records separately from application input and make changes
  atomic. Abandon an expired, interrupted, or revoked launch; no restart.
- `env -i /absolute/python3 -I -B -S .../prism_owner_test.py describe`
  writes the exact ASCII bytes for the owner to review and sign in a
  separate trusted process. It opens the existing SQLite journal in read-only
  mode, verifies the existing ledger, execution, and Director schemas, and
  refuses missing or mismatched schemas without initializing or migrating them.
  SQLite may manage WAL read-side files; use only the dedicated private
  workspace, not a live application database. It does not open a socket or
  read vault keys.
  An authenticated owner decision for those exact bytes must precede
  creating private `approval.json` with only `signature`, the raw Ed25519
  signature in lower-case hex. Do not use an automatic arbitrary-sign
  callback. Cancellation writes `REVOKED`, including after signing.
- Prepare the offline Prism draft using the exact same reviewed runtime
  that will describe and launch the request. If the saved draft is on
  `policy_hold`, describe and send refuse before requesting a signature or
  consuming a slot, even if the POST bytes are unchanged. Do not modify the
  old draft's pins, clear any admission markers, or repurpose a used
  workspace. A later test requires a separately approved fresh enrollment,
  a valid offline draft under the exact runtime, and a new owner signature.
- Invoke `env -i /absolute/python3 -I -B -S .../prism_owner_test.py send`
  **once**, inside the approved isolated route. The launcher reconstructs
  the decision read-only and verifies the detached owner signature and
  expiry before acquiring the stock one-use lease. The child rechecks the
  decision and exact authority on every spending check. Invalid preflight
  does not consume a slot; a crash, expiry or authority change after
  acquisition can consume the slot without a POST. The lease refuses
  replays by request and nonce, and the stock ledger stores spending
  authorization before opening.
- `receipt-held` means HTTP 200 with an encrypted quarantined response
  under the original request, intent and receipt key. The packet's AAD
  is the original lease binding, LF, the signed owner intent, then
  `\nowner-test-quarantine-http-200-json`. Retain original local records for
  offline inspection. The ledger remains **uncertain/reserved** until
  genuine provider/usage evidence is reconciled; no accepted plan or
  charge is inferred. For any other result do not retry or clear slots.

Offline rehearsal (dummy keys; socket audit deny; fake HTTPS boundary):
`unshare -Urn env -i PATH="$PATH" PYTHONPATH=.:tests python3 -m unittest -v test_prism_owner_test`.

## One-time estimate exception, separate approval and authority

The standard `describe` and `send` commands above still require an attested
all-in bound. This exception applies only to the existing isolated Prism
fixture and authorizes no application route or follow-up purchase. It is not
evidence of #77 billing acceptance.

- Use `owner-test-estimate-authority/` separately. Its canonical `offer.json`
  uses the standard fields except `invoice_max_microusd`: replace that field
  with integer `estimate_microusd` and exact `risk_ack`:
  `One test POST; actual provider charge may exceed the estimate and local reserve.`
  `approved_cents` must be exactly 100 and evidenced available headroom must
  cover it. Put dated source pricing, taxes, account headroom and uncertainties
  in private `estimate-evidence.json`. Hash it in `terms_sha256`. The 100¢
  reserve enforces local admission only; it cannot cap or settle the invoice.
- Use `describe-estimate` to read the exact packet. The distinct schema
  labels the figure as an estimate and includes `invoice_max_verified: false`.
  A standard approval never authorizes exception mode. The owner must sign
  the exact new packet; permission to prepare this mode does not sign it.
- Only after reviewing and authorizing the exact cost risk, invoke
  `send-estimate` once on the same confined route. It uses the **same**
  workspace, request and nonce admission markers, checked before reserve and
  rechecked at egress. A standard or exception invocation cannot be used as
  a second attempt. Do not create an alternate workspace to work around a
  held or used slot. Preserve encrypted evidence and the full local reserve
  as uncertain until actual usage and billing reconcile. No public deploy,
  automatic acceptance, or additional requests.
