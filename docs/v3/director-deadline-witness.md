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

The parent reaps the direct child on every stall. The launch fault is a
sleep **after fork, before setsid or exec**: there is no new group yet, so
the supervisor signals the unreaped PID. The startup fault is **post-exec**,
before application imports. It and the simulated resolver/read stalls use
process-group termination. This is not a bound on the OS creation call.

Additional crashes bracket the private mock receipt:

* Before custody, even receiving a complete response leaves uncertainty.
* Before ledger acknowledgement, a fresh interpreter can recover the exact
  synthetic effect. Only the test owner can read the 0600 file, synced before
  no-replace publication, then directory-synced. The reader compares all
  bytes: hand-authored control, status, scope, attempt, approval, request and
  response digests. A different approval cannot attest the same response.
* After ledger acknowledgement, another recovery preserves the accepted
  marker. The ledger contains only a redacted reference, not the response.

Recovery runs without a grant, credential or opener. Neither status codes
nor test progress markers prove a bill, a usable plan or creative quality.
Pre-claim failure latches invalidation. All outcomes keep the full fictional
hold. A second launch and another permit are refused after restart.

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
