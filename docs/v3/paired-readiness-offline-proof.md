# Paired two-phase readiness: bounded offline proof (#76 / #146)

## Composition and publication boundary

Base development is exactly `da5daf2e9cab59117173eeb7daf9e979367faca8`, tree
`448c14c422ad54f748a93a9bdcf07886447968ac`. The default server/helper remain
unchanged. This proof adds only:

- `tools/v3_paired_readiness_fixture.py`: an inert disposable pipe candidate;
- `tests/test_paired_readiness_fixture.py`: the paired host/child harness;
- this document.

The following prerequisites are copied **byte-for-byte from reviewed #164
`5968acb6cbbb0ecc172c5e46d9ff98fc4dba398a`**, not implemented/replaced here:

| File | SHA256 |
|---|---|
| `cutline/reader_authority.py` | `ee8df5e865e5ddb6ee09141467358246b8d08d1f2347f78d5d658c125d5994fc` |
| `tools/v3_lifecycle_handshake_fixture.py` | `8e2673930cae34dead04dbea91bff241bf4544bb3d75704c2b8282cfd35c82c5` |
| `cutline/lifecycle_services.py` | `d5fa2db11c2976e5c205955a4f48b4cf28e289d3e09a3c5e249b1f83a0e44247` |
| `tests/test_lifecycle_services.py` | `8c7aa0d017e2b0c2faffec9a18b410fe4d5c251c5a034beca83af36292158a99` |

The new candidate verifies all four digests before use. It reuses that exact
`FixtureBinding` and real-service factory; it does not substitute another mock
Store/startup implementation. The inherited fixture checker/handshake originated
in #161 `de94311621ddffebf8654536f731013f42ce7204`, stacked on #158
`7ca55e513bc3b13724626b8260c91d7e37d9b92e`.

For regression comparison only, `tests/test_native_lifecycle_boundary.py` from
#167 `08938497bc7b65f16fb3dd2d6ff9772edd3669b0` is also overlaid unchanged:
SHA256 `d79f2ed582dcaf96dde8ac861f0bf2050501de51a5b6c849a3d466287147667f`.
All five overlays are excluded from this three-file patch. This is not a
standalone publishable patch against bare development: compose the exact reviewed
dependencies first and reverify the resulting tree. Do not silently overwrite
another lane's dependencies or claim this is a development merge of #164.

## Actually executed paired path

The host is an explicit test driver, **not** the installed deployment helper.
It owns real kernel EX locks for an outer release mutex and inner admission file.
The candidate runs in a distinct Python subprocess communicating over private
stdin/stdout pipes. Every fixture has an exact marker, canonical root, one session,
a fresh attempt, and bound device/inode/owner/mode/link-count identities for all
three protocol locks (outer/admission/lifecycle-owner).

1. Host sends a bounded ticket naming the exact reviewed candidate source,
   fixture root/session/attempt, policy identity, expected authority identity,
   generation/document digest, lock identities and monotonic issue/expiry times.
2. Candidate validates ticket/root/time/locks and observes held outer EX from its
   own process. It acquires the inherited lifetime owner and reads the actual
   authority checker. It emits control-ready while host admission EX is held.
   Instrumented actual Store, SQLite and recovery entry counts must all be zero.
3. Host validates exact ticket, candidate PID, phase and typed zero counts. Only
   after accepting that ACK does it release the inner EX and send explicit START.
   A denied/stale ACK or merely disappearing EX is never permission to bootstrap.
4. Candidate revalidates ticket/lock/time, then calls the existing service factory.
   The inherited binding acquires real SH, validates authority, and the paired
   callback revalidates the control-phase token **inside that SH** before invoking
   real Store/Studio/Supervisor/admission bootstrap. Store observation checks held
   outer EX and release exclusion plus the inherited active startup lease.
5. Candidate emits data-ready with actual service readiness and measured Store /
   SQLite entries. It starts no listener, worker loop or maintenance scheduler.
6. Host requires session-bound stopped/cleaned evidence, actual child exit and a
   free lifecycle-owner lock before a successor. Outer ownership remains held
   across control, bootstrap, cleanup failure, abort and successor readiness, as
   checked by separate competing Python processes.

Candidate identity here is a pinned source/dependency contract, **not immutable
Docker image attestation**. Monotonic deadlines share the local kernel's clock;
this does not define a remote-host clock protocol. The authority policy is a
trusted synthetic fixture choice, not an environment-selected production policy.

## Negative coverage

- Wrong/missing/stale ACK, wrong candidate/policy, typed-count mismatch, duplicate
  ACK and a previous attempt's ACK on a same-source successor.
- Host drops EX after rejecting ACK, but a surviving child still reports zero
  Store/SQLite/recovery and no data readiness until a valid explicit START.
- Host pipe EOF before ticket and after control ACK; bounded host read timeout;
  explicit cancellation before bootstrap. No Store is opened on those paths.
- Missing/incompatible authority before control; authority generation/document
  change after ACK rejected under startup SH before Store.
- Replaced admission inode after ACK rejected before host drops its old EX.
- A competing candidate process cannot acquire ownership or send control-ready.
- Injected failure of the real worker-fence cleanup retains both worker lock and
  lifecycle ownership. Host refuses completion; a competing fallback process
  cannot reach control or Store. Repaired real cleanup plus observed exit precedes
  successor readiness. An unsupported-authority successor is refused while host
  EX and paid-off settings remain held; only a freshly valid candidate proceeds.

The retained database row is explicitly synthetic, not a provider receipt or
financial exposure proof. Final row preservation is checked without claiming real
receipt/reservation recovery. The existing #167 negative tests still demonstrate
that **native** startup is unqualified; this fixture does not change that result.

## Safety and reproducibility

Each subprocess gets a cleared environment with paid/public features off and the
same exact fixture admission path. Candidate audit hooks reject sockets and
additional subprocess/exec operations. Parent socket calls are denied. Pipe
messages are bounded, duplicate keys/nonfinite constants rejected, and every
read/child wait has a finite timeout. Normal synchronization uses messages and
kernel locks, not sleeps. Test cleanup terminates only its own bounded disposable
children if graceful closure fails; such emergency termination is not a financial
recovery or production drain guarantee.

Run the new suite and unchanged comparison suites:

```sh
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p test_paired_readiness_fixture.py -v
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p test_lifecycle_services.py -v
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p test_native_lifecycle_boundary.py -v
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p test_worker_supervisor.py -v
```

Execution counts/times, exact composed-tree and logs are frozen in the sibling
evidence manifest. These are focused offline tests, not complete-suite/CI evidence.

## Residual mandatory gates

No imports from active entrypoint/helper, activation flag, native host/health
change, Docker invocation, installed mount, restore acceptance, old-reader fence,
Gunicorn or live deployment is delivered. The fixture's host methods are not a
replacement for the actual helper transition.

Remaining paired integration must preserve the current outer release and budget /
queue / receipt / asset guards while installing a protected candidate-bound
control channel, trusted image/policy/mount provenance and a production lifecycle
binding. It must qualify real container admission inode identity, all native
Store/recovery paths, active streaming/drain with close, TERM/KILL during startup
and in-flight work, ambiguous provider outcomes, incompatible historical images,
data-only restore and exact financial ledgers. This slice tests normal idle
cleanup plus injected fence failure, **not** the entire active-request/forced-exit
matrix. The original #164 stream/drain tests are retained, but this interprocess
slice does not convert them into native process-manager acceptance.

#76/#146, staging and production activation remain gated. No remote write, merge,
deployment, real host/production data access or paid provider call is included.

## Historical-source isolation after the managed adapter change

The pipe fixture is still evidence for the four reviewed inputs above, not
the present native managed server or Docker. Once the reviewed adapter changed
the canonical lifecycle factory, its new bytes correctly failed the historical
manifest. The old digest was **not** updated. For this historical fixture
only, the source identified as `cutline/lifecycle_services.py` is preserved
at `tests/fixtures/paired_5968acb6/lifecycle_services.py.fixture`, exactly
as returned by Git object
`5968acb6cbbb0ecc172c5e46d9ff98fc4dba398a:cutline/lifecycle_services.py`
(blob `e55538dfe4ec1ccda69477b07ab3280daeb6b2c7`). The SHA256 remains
`d5fa2db11c2976e5c205955a4f48b4cf28e289d3e09a3c5e249b1f83a0e44247`.

The pipe candidate compiles those verified source bytes and the original
verified reference binding, ensuring their imports select the same old
factory. Missing/modified inputs fail; there is no current-code fallback.
Normal application imports continue to resolve to the current module. The
original 11 parent/child cases and their real Store/SQLite,
control/cleanup/lease assertions are retained unchanged. Three other source
pins retain their original paths and digests. These checks do not replace
current app/native peer transport, Docker image, or production qualification.
