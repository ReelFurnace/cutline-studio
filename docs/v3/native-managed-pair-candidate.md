# Native paired startup candidate: local only, NOT rollout-qualified

Baseline: #164 `0ecae49626108ce76a4ad4c7dc3003180b37e773`.
This app-side increment is paired with a separately owned host candidate. No
host implementation is copied into these files. Newer development/staging UI
changes are not imported here and must be preserved in any later composition.

## Actual entrypoint

`python -m cutline.server --data /data` selects managed startup only with exact
`CUTLINE_LIFECYCLE_MODE=managed` and
`CUTLINE_MANAGED_LAUNCH=/run/cutline-managed/ticket.json`. Other reserved controls
refuse. Presence of `/run/cutline-managed` or `/run/cutline-reader` also prevents
legacy startup when controls are stripped. Complete absence preserves legacy
behavior, not a security floor for old images or hosts which omit these mounts.
A protected central host floor must refuse those bypasses.

The app requires all four paid/public/signup flags to be exactly `0`. This
candidate is not a means to authorize paid generation. It does not enable a live
host, Docker deployment or public ingress. The existing owner password/public
bind check remains in force.

## Trusted boundary, not an environment grant

Fixed root-owned protected paths: ticket and `control.sock` under
`/run/cutline-managed`; `/run/cutline-reader/reader-floor.json`;
`/run/cutline-admission.lock`; `/run/cutline-owner.lock`; and exact `/data`.
All policy ancestors must be root-owned, non-writable by group/other and free of
symlinks. Socket mode is deliberately root-owned `0622` so an unprivileged app
can connect, but protected parent, inode pins and `SO_PEERCRED` authenticate it.
Regular policy/lock files never permit group/world writes. Data may belong to
root for isolated tests or UID10001 for a qualified managed runtime.

Ticket `cutline.managed-launch.v1` has exact fields: `schema`, `invocation_id`,
`candidate_id`, `source_sha256`, `expires_at`, `authority_id`, `generation`,
`authority_sha256`, `contracts`, `pins`. Pins name data/release/owner/control/
authority and each bind `[device,inode,uid,mode]`; authority names the floor file.
Source SHA256 concatenates sorted recursive `cutline/**/*.py` paths relative to
`cutline/`, NUL, unsigned eight-byte big-endian byte length, then file bytes.
The host must independently approve that source and immutable image digest,
validate the actual image/process/UID, and sanitize Python injection settings.
A source digest is not attestation of loaded interpreter hooks or image mounts.

App validates peer root UID with `SO_PEERCRED`. The host must validate the
actual expected candidate peer PID and UID, not a PID supplied by the app. No
trusted-owner override is provided to native runtime. Local user-namespace UID0
is only namespace-root evidence, never proof of a production root/UID10001,
Docker namespace, mount mapping or historical-reader barrier.

## Protocol and lifecycle

Bounded 1024-byte newline JSON frames have exactly `schema`=
`cutline.managed-control.v1`, `type`, `invocation_id`, `manifest_sha256`.
Sequence: **CONTROL_READY → START → DATA_READY → COMMIT → COMMITTED**.

- App acquires a single lifetime owner, validates root policy and source, then
  connects to authenticated host. CONTROL_READY does not open Store or SQLite.
- Only exact, timely START allows a single nonblocking SH admission attempt.
  Host EX contention is terminal, never an implicit retry after EX disappears.
- Under SH, authority, ticket, data and lock pins are revalidated immediately
  before real Store/Studio/Supervisor/bootstrap. Factory retains worker fence.
- Listener creation and every WSGI dispatch/iteration/close, worker cycle and
  maintenance cycle use the same SH lease and current authority validation.
- DATA_READY permits the host's real health probe, not success or detach.
  Exact COMMIT is separately validated under a fresh SH lease. App marks committed before COMMITTED;
  host needs acknowledgement and the same live process before reporting success.
- EOF, timeout or invalid command before COMMIT drains/stops. After COMMITTED,
  the one-shot helper may disconnect but must preserve the ticket/socket inode,
  policy and lock mounts until this candidate stops. Operations remain leased.
- SIGTERM/SIGINT stop admission. Active operations drain before worker fence and
  lifetime owner release. Failed/timed-out cleanup holds ownership and requires
  conservative host termination/reconciliation, not fallback readiness.

No Docker FDs are inherited or represented as authority. No paid requests or
real recovery operations were executed by these tests.

## Evidence and current blocking condition

Existing offline native-refusal, reader, startup-boundary and supervisor suites
passed locally. The shared factory's invalid-keyword refusal regression was
caught and fixed, then its 21 tests passed.

Four additional actual CLI processes in a private user/mount/network namespace
and chroot verify missing ticket, unsafe ticket permissions, expired ticket and
stripped environment refuse before observed SQLite/data-listener access while
synthetic accepted/uncertain/budget rows remain unchanged.

The 12 positive/negative paired transport scenarios are implemented in
`tests/test_native_managed_pair.py` but **not qualified**: this executor rejects
`socket(AF_UNIX, SOCK_STREAM)` with EPERM even in the private namespace, before
the candidate launches. The exact failed log is preserved; none is reported as
passed. Tests deliberately fail instead of converting this into a green proof.

Independent QA must run these plus the actual host/app pair on an execution
environment supporting AF_UNIX. Native positive startup, health/COMMIT, EOF,
wrong/stale grant, duplicate owner, lock/authority replacement, shutdown and
fallback are still unverified here. The app source is a local candidate only;
no merge, production/staging change, provider calls or release approval follows.

## Review corrections and narrow state tests

Independent review caught normal early WSGI close incorrectly treating
GeneratorExit as a global failure; the exception is now cancellation only while
real delegate close failures remain fatal. Four state-only tests exercise the
real context/flock and factory with an explicitly stubbed authority validator;
they are not transport or root-policy qualification. Worker and maintenance
loops now always close admission on exit, including BaseException, and the real
generation thread is bound to the existing health-check worker field.

## Narrow invocation deadline revision

START and COMMIT no longer begin separate 30-second windows. One monotonic
anchor is captured before reading current wall time at initial ticket validation;
its lifetime is the original root ticket expiry minus that wall time (maximum
120 seconds). Connect/send/receive and pre-Store/pre-COMMIT checks use that same
deadline. A wall-clock jump forward may shorten it; a backward jump cannot extend
it. COMMIT cannot renew or revive an expired invocation. Once COMMITTED, ordinary
leased service operation does not expire merely because the boot ticket ages.
Four pure-clock regressions exercise remaining-budget clamp, stale/overlong
expiry, clock jumps and capture order. These are not socket qualification.
