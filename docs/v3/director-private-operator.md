# Private Director operator boundary (#73, #77)

This application API is **unregistered and offline**. There is no CLI that
accepts user parameters, installed operator, provider opener, environment
switch or public dispatch path. Neither the worker nor WSGI imports it.
An explicit live job still returns `409 DIRECTOR_LIVE_DISABLED`.

## What the operator does

- `run_once(pin, load=..., transport=..., limit=...)` consumes one external
  launch of an **already prepared** [Director attempt](director-attempt-authority.md).
  It neither creates an approval nor reserves a replacement. The operator
  must be a dedicated single-threaded Linux interpreter started isolated
  (`-I -B -S`) with an empty environment, no arguments and no sensitive
  pre-fork state. This is a fork, not an exec: the operator itself must be
  trusted and contain no request, key, account data or open connections.
- The caller must supply a trusted pre-enrolled instance digest outside the
  workspace **and outside the mutable controls**. It binds the physical
  default workspace, database, account-budget lock, private controls, epoch
  and restore lock. Never self-enroll at startup. Keep the separate controls
  directory (0700) and files (0600) outside backups of the workspace. Every
  restore must take the same exclusive admission lock, hold the instance,
  advance the trusted external epoch and preserve the one-use records.
  In-place rollbacks of both the external authority and workspace cannot be
  detected locally. This is not a deployable restore protocol.
- Under a dedicated nonblocking instance lease, publish no-replace,
  file- and directory-synced nonce and request markers before fork.
  A pending record, conflicting marker, changed resource, restore hold or
  missing lease prevents dispatch. Never delete markers to retry.
- A parent monotonic deadline starts before admission and fork. It covers
  child initialization, authority checks, transport and custody. The child
  sets Linux parent-death SIGKILL, checks its parent, starts its own session,
  discards inherited descriptors except the lease, disables core dumps and
  rejects Python socket and subprocess operations. The parent kills the
  group (direct PID before setsid) and reaps a stalled child. This assumes a
  schedulable host: it cannot bound blocked kernel fork, parent filesystem
  operations, uninterruptible I/O or reaping. Python audit hooks are
  defense in depth, not a sandbox for malicious native code.
- Only the child calls the trusted local input factory. Re-observe the
  instance and independent approval through #213 at its existing cutoffs.
  No workspace transaction or account-budget lock spans the exchange.
  The transport factory has no default and is never supplied on recovery.
  No request, key, raw response or private exception travels through
  command arguments, environment, output or parent result pipes.
- Keep the exact bounded HTTP 200 JSON response in private AES-256-GCM
  custody using a separate child-only local vault key, random nonce and
  associated data binding the instance, approval, nonce, scoped request and
  response kind. The original #213 approval and transport digests bind the
  workspace, project, credential version, request and intent. Local integrity
  is **not** provider provenance. Only a trusted offline verifier returning
  literal True for the authenticated body allows a redacted digest in the
  ledger. No response leaves custody to generate media.
- `recover_only(pin, load=..., limit=...)` needs neither a transport nor a
  provider pin. It can invalidate a stranded prepared attempt, retain
  uncertainty or record the exact authenticated effect after a crash. A
  failed record can stay dispatching; the committed claim remains consumed.
  Results `refused`, `deadline` and `held` never imply permission to retry.
  `retained` means the child observed the accepted ledger marker, not that
  a plan passed review. Inspect the ledger under the original binding.
  **All outcomes retain the full reservation.**

## Offline verification

`PYTHONPATH=.:tests python3 -B -m unittest -v test_v3_director_runner`

A disposable host invokes the actual operator in fresh processes using
fictional terms, a test-only vault key, unusable Settings data, fake HTTP
responses and a hand-authored signed-step fixture. It exercises successful
custody, timeout/reap, crashes on each side of custody, tamper, replay,
restore holds, lease contention, redaction and the public WSGI refusal.

No host is enrolled or qualified here. Separate evidence remains required
for a trusted launcher/restore service, process and network isolation,
credential and vault provisioning, real receipt verification, account
billing and quota terms, maximum approved spend, consent and the #35 gate.
No production, staging, paid, model-quality or creative acceptance claim.
