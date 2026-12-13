# One-attempt Director deadline: offline Linux witness (#73, #77)

Run `PYTHONPATH=.:tests python3 -B -m unittest -v test_v3_director_supervisor`.
This only tests the unregistered Director authority. It does not add a route,
change account settings, buy a request, or attest a real host.

The single-threaded test parent reserves the existing disposable Prism fixture,
starts a monotonic deadline before fork, and grants one launch in that fixture.
A new session execs an isolated interpreter with closed inherited descriptors,
no inherited environment, no core dump, no standard streams carrying data,
and no request or credential arguments. The child reconstructs the POST from
its local test journal, generates a synthetic pin in memory and uses the
unchanged `DirectorAttempt.exchange` and `provider_http.secure_opener`.
It injects a connection below urllib; sockets, exec and descendants are denied
by a test audit hook. No live HTTPS, DNS, Settings decrypt or provider callback.
The checks concern the exact POST route, proxy exclusion, no second request
on redirect and TLS context policy, **not** a negotiated TLS session.

The parent kills the process group on a stall, reaps the child, then reads
the ledger. Exit status and files marking test progress never approve a plan
or a charge. A pre-claim interruption latches invalidation; a consumed claim
without retained evidence becomes uncertain. A lost acknowledgement cannot
downgrade a durably accepted receipt. All hold the entire fictional amount.
A second launch is refused. A new isolated interpreter reconstructing the
same job with the original approval cannot mint another permit.

## No-go for live use

The launch marker and PID/clock lease are disposable test controls, **not**
authenticated startup or restore fencing. The test uses ordinary schedulable
Linux processes; it does not bound a hung kernel, filesystem, parent failure,
or reaping in uninterruptible I/O. The synthetic receipt reader recognizes
only the exact hand-authored control. Its digest is not provider custody.
Before a real attempt, separately qualify an installed isolated supervisor
with parent-death containment, a non-replayable restore epoch/lease, trusted
no-proxy/no-redirect transport and full wall-time budget, child-only Settings
resolution, authenticated durable receipt recovery, actual account terms,
the exact approved cap and explicit consent. The S1 gate stays closed.
