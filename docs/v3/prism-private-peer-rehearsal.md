# Private Director: one-shot handoff rehearsal (#73, #77)

This is a test-only protocol rehearsal, not the egress protocol, a process
sandbox, trusted host enrollment, or a way to call Gemini. The existing
private runner still prohibits network and subprocess calls in its child.
The product, public route, credential resolution, and dispatch limits are
unchanged.

`tests/director_fake_peer.py` runs in a separate process started by the test
supervisor, not by the Director child. It reads only the exact method, fixed
destination, request-body size/digest, and launch binding from a private
temporary directory. It does not receive the request bytes or provider key.
At most one handoff is accepted. A response must be bounded and correlated
to the same launch; the real runner still verifies and retains the synthetic
effect and records its existing ledger outcome. The fixture's proof is a
correlation check, not an authenticated protocol for production.

Test once with a response, with a response lost after the peer observed
the handoff, and with a changed request digest. The last two intentionally
leave original exposure unresolved; neither can be replayed. The first
retains the effect without settling the charge, and recovery does not call
the peer.

```sh
unshare -Urn env -i PATH="$PATH" PYTHONPATH=.:tests python3 -B -m unittest -v \
  test_v3_prism_quote test_v3_director_runner test_v3_director_attempt
```

## Remaining live design

Keep execution and recovery network-denied. A separately enrolled private
sender would have to obtain a durable, one-use handoff from the existing
approved claim, independently re-check exact request bytes, destination,
account, Settings key version, price/limit and current authority, and send
only the bound POST. The sender, not the planner, holds the provider secret;
no secret, route choice, URL override, redirect, polling, cache, or retry
belongs in this handoff. Record durable send intent before opening network
I/O; missing or unverifiable evidence after that boundary remains held.
Use authenticated receipt custody and a deadline that also covers DNS/TLS,
without sending from recovery or reusing uncertain effects.

Do not install or activate that sender from this rehearsal. A real canary
still needs isolated host/restore authority, exact Settings project binding,
a qualified account tariff and quote, independent review and separately
recorded approval of the one request. INR console estimates are not the
ledger's USD-cent authorization.
