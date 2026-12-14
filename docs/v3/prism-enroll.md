# Public pin ceremony for external Prism authorities

This optional Linux CLI processes **public data only**. It does not install
authority or sign anything. Never give it private key files, Gemini keys,
vaults, personal records or settings. The sender does not import it.

## Independent custody

Prefer two separately controlled, non-exportable Ed25519 signing devices
with local restricted agents. A software fallback is an owner-run encrypted
PKCS#8 key on the owner's private device and an independently created key
elsewhere under reviewer custody. Neither party should create, escrow or
unlock the other's key. Use a trusted offline shell and a new private
directory per custodian. For a software key only, the custodian can run:

```sh
umask 077
mkdir -m 700 prism-identity && cd prism-identity || exit 1
openssl genpkey -algorithm ED25519 -aes-256-cbc -out identity.pem
openssl pkey -in identity.pem -pubout -outform DER -out public.der
sha256sum public.der
```

Use OpenSSL's hidden interactive passphrase prompts, never command flags,
logs, chat, redirects from shell history, environment variables or files for
passwords. Never send `identity.pem` anywhere. Disclose only `public.der`
and separately authenticate the full 64-hex SHA-256 of those DER bytes
over a known channel. Confirm each custodian's identity and role separately.
Do not derive the trusted fingerprints from the enrollment folder.

## Proof of possession

On the trusted offline coordinator use a fresh 0700 directory containing
only `owner.der` and `reviewer.der`, regular 0600 public files. Run from
this directory with a reviewed absolute Python installation, source tree
and dependencies. Both fingerprints are public, owner first. Use
`python3 -I -B -S /absolute/reviewed/operators/prism_enroll.py prepare "$OWNER_FP" "$REVIEWER_FP"`.
Keep this directory under trusted exclusive control, outside backups and
the sender. Authenticate the two challenge files to their named custodians.

Each custodian must independently check the exact canonical JSON bytes:
schema `cutline.prism.proof-of-possession.v1`, only
`prove-key-only:no-spend:no-send`, correct role, both raw public keys
(not DER digests), unique shared challenge and no other fields. Confirm
the challenge and identities with both custodians. Do not sign any other
message. For the software option the owner can run, from the custody
directory, with a fresh output path:

```sh
openssl pkeyutl -sign -rawin -inkey identity.pem -in owner.json -out owner.sig
```

The reviewer uses only their own identity and `reviewer.json` / `reviewer.sig`.
Use detached raw 64-byte Ed25519 proofs, not SSHSIG. Return proofs only.
Place both 0600 proofs in the original coordinator directory. Run
`python3 -I -B -S /absolute/reviewed/operators/prism_enroll.py verify "$OWNER_FP" "$REVIEWER_FP"`.
Preserve the unique ceremony records, refuse replay and do not restore
earlier state. `pins.json` contains inventory, not a purchase permit.
Do not enroll from an arbitrary inventory file; verify its authenticated
origin and pin both raw public keys independently in each role's trusted
configuration and the sender's enrollment.

## What is still external

[Release](prism-issuance.md) requires distinct role services, each using
trusted current-grant policy, non-rollback slots and an opaque local
signing operation. The publisher cannot sign. Software identities at rest
alone are **not** a timed service. Never place a software private key on
the sender or let a sender request arbitrary signatures. For separate
devices, keep the policy readers on the same enrolled Linux boot/time
namespace as the sender with isolated role UIDs; a trusted local hardware
bridge can supply custody without exporting keys. Separate-device clocks
cannot stand in for the enrolled boot's monotonic deadline. No prior
review, live authorization, attestation, billing, reservation or one-shot
launch is established by this ceremony.

Offline test (ephemeral fake identities, isolated CLI):
`unshare -Urn env -i PATH="$PATH" PYTHONPATH=.:tests python3 -B -m unittest -v test_prism_enroll`.
