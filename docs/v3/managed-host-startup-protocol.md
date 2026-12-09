# Managed native launch (candidate, inactive)

Host half of #76/#146's paired native startup. It must be reviewed and tested
with the app half. This is **not** a rollout instruction, activation, a new
supported data contract, or permission to run a paid worker. Nothing in the
checkout installs the helper, provisions policy, or modifies an existing host.

## What grants a launch

Only the installed root helper can grant a launch. With **none** of the four
managed configuration objects present, it retains legacy behavior. Presence of
any of `managed-reader`, `managed-images.json`, `managed-owner.lock` or
`managed-sessions` beneath protected production configuration (including a
broken symlink) mandates managed handling. Missing or malformed prerequisites
fail closed; same-image retries do not use the old HTTP-only shortcut.

The host inputs are separate from the data volume:

* Root-owned `managed-reader/reader-floor.json` is the existing bounded
  `cutline.reader-authority.v1` document.
* Independently provisioned `managed-images.json` has schema
  `cutline.managed-images.v1`, `authority_id`, `minimum_generation`,
  `minimum_contracts`, and `images`. Images are indexed by fully qualified
  GHCR immutable digest. Every entry has `source_sha256` and
  `supported_contracts`. Do not populate this from an image label or the
  floor itself. Only an independent review and qualification of a specific
  digest and *its* contracts justify a policy entry. The document and floor
  are bounded and must agree; restored database content cannot weaken them.
* `managed-owner.lock` is a separate root-owned regular, single-link file
  readable by the application. It is not the outer release mutex and is not
  the admission lock. Authority files, gate and owner must be readable in
  their read-only mounts, with no app-writable ancestor. Only data may be
  owned by UID 10001.
* The helper creates `managed-sessions/<random invocation>/` in protected
  configuration. It retains the ticket and socket inode for the entire
  candidate lifetime. A connected peer is not necessarily an authorized
  peer: socket mode 0622 permits connect by the nonroot container, but its
  protected directory prevents replacement. Both ends check `SO_PEERCRED`.

The qualified-image policy, floor and locks are **operator-owned**. Changes
must take the outer mutex, drain/stop existing service under admission fencing,
and preserve a monotonic out-of-volume floor. Existing budget and asset epochs
must already be active. A first transition also requires removing or disabling
legacy auto-start/out-of-band start paths before the floor is activated. This
helper is not proof against a privileged operator starting an old image by hand,
rolling back the helper/policy itself, or another uncoordinated Docker client.

## Transaction

1. Take the outer deployment mutex EX, validate the independent contracts,
   image digest/revision, and take admission EX. Check saved work/receipts
   under EX. Refuse unresolved/active work; never purchase or replay it.
2. Persist a fail-closed current override before stopping the predecessor.
   Stop and inspect it. Write a new, one-use ticket and listen on a protected
   Linux Unix-domain stream socket. Persist the guarded candidate override
   (no restart, paid features and public signup off). The expected mount
   source must already exist; Compose may not create it.
3. Compose **creates without starting**. Inspect the stopped container's exact
   immutable image, native command, working directory, UID, mount layout,
   restart/privilege settings and environment-name allowlist. Do not enumerate
   secret values. Start the inspected **container ID**, not a tag or shell.
4. Confirm the connecting PID is Docker's actual running container PID and its
   UID is 10001; the app must authenticate a root peer. The manifest binds
   source hash, image reference, invocation nonce, expiration, authority
   identity/generation/hash/exact contracts and device/inode/UID/mode pins for
   data, authority, both inner locks and control socket. Wire frames are
   bounded, LF-terminated JSON with exactly `schema`, `type`,
   `invocation_id` and `manifest_sha256` (`cutline.managed-control.v1`).
5. `CONTROL_READY` is accepted only with admission EX retained and the live
   actual peer. Recheck pins, release only the inner EX, explicitly send
   `START`. The candidate revalidates and takes SH through actual service
   construction before it sends `DATA_READY`. No ACK, a bare unlocked gate,
   stale traffic, or a successful HTTP response can authorize startup.
6. After `DATA_READY`, check the HTTP/data boundary and pins under outer EX.
   Before the container was started, pin its explicit Compose mapping for
   127.0.0.1:8078 to container 8078/tcp; refuse wildcards, dynamic ports,
   unexpected ports, and host/container network modes. Any additional
   same-port private-bridge addresses must match exactly. Verify the
   inspected CID's *effective* publication and PID before and after direct
   loopback HTTP, immediately before COMMIT, and after ACK. Explicitly
   disable environment proxies and do not follow redirects. An unrelated
   loopback service is not a substitute for a published, verified exact CID.
   Send the invocation-bound `COMMIT`, require its exact `COMMITTED` ACK and
   recheck process identity before reporting success. EOF before COMMIT cancels
   the candidate. Post-COMMIT disconnect is expected from the one-shot helper;
   per-operation leases and authority checks remain active.
7. On failure, disable restart, stop the captured ID and prove non-running,
   zero PID and no restart. Retire the failed ID and verify absence before
   trying a fallback. No verified stop, no fallback. An unsupported or
   historical fallback cannot reach container creation. An eligible fallback
   gets a fresh ticket, fresh EX/idle check, and the full protocol. Cancellation
   does not launch a fallback. Same-image failures are not automatically retried.
   A retired container can be repaired forward from an existing fail-closed
   managed configuration; no image is inferred from the data directory.

## Remaining qualification gates

Unit tests instrument the real helper's policy, create/start preflight and
transaction branches with scripted Docker metadata; they do **not** demonstrate
container behavior. A disposable user-namespace chroot separately tests actual
UID-0 file ownership, real kernel locks, and hard-link/writable-file rejection.
The separate AF_UNIX test uses two real processes when the runner permits it.
A skipped test is not a passing capability proof.

Before activating anything: run the host and native app together without
mocking AF_UNIX on a suitable Linux runner; prove PID/UID translation and
bind-mount inode identity on rootful Docker/Compose (including ARM64), default
runtime parity, crash/cancel and recover/restore from an old image; verify
that no pre-START open/creation of application data, listener, or worker occurs.
Confirm on the **exact release digest** every reader contract listed in policy.
No active image is qualified by this document. There is no permissive fallback
for rootless/user-mapped engines, unsupported PIDs, overlay/identity
mismatches, unexpected environment, or changed Compose semantics.
