# Independent review of frontend response cleanup

Reviewed candidate: `f54aef5a5a081067b4e5d08645a5da354e13586a`, tree
`8b6e06c95de1333fec1bd2137fa77b601d476d72`, relative to original author source
`a32425f202eb3a7dc3401e89987dbdb35b0027d2`. The candidate and its original
build evidence were left unchanged. This review covers the small root-authored
response-cleanup correction, its five early-exit regressions, and its added
account-isolation regression. It does not repeat or replace the wider source
review of #147.

**Verdict: no blocking finding in this correction.** Keeping the response in
the outer scope lets `finally` abort the internal request and cancel an unread
body even when authentication, response scope, type or declared-length checks
reject before the bounded reader acquires it. The bounded reader still releases
its lock before outer cleanup. Cancellation rejection is contained, so it cannot
replace the original `ScopeChanged` or other read failure. The caller's abort
controller remains independent. The closed GET-only paths, request headers,
response limits, parsing checks and lack of automatic retries are unchanged.

Three independent regression cases were added in this review branch:

- A successful real WSGI-fixture history response remains usable, releases its
  body lock and deadline, and aborts only the internal request signal.
- Asynchronous unread-body cancellation completes while retaining the original
  authentication/scope rejection and issuing exactly one request.
- A rejected cancellation promise does not mask the scope error or trigger an
  extra request.

The candidate's five early-exit cases cover unsupported content type, oversized
and malformed declared length, authentication failure and mismatched account.
Its separate server regression uses two deterministic authenticated identities
through actual Studio shell and API routes, with the same workspace name. A
saved account-A link is rejected under account B, B's shell retains B's scope,
and B cannot read A's saved plan. Both isolated stores retain zero runs and zero
budget records. The authentication identities are test fixtures; no external
account or service was accessed.

## Validation at the reviewed source

Run from the isolated review checkout using a local copy of the already pinned
Node dependencies; no package installation or network access was needed:

```text
npm test                                  28 tests passed, 4 files, 5.83 seconds
npm run typecheck                         passed
python -m unittest test_frontend_assets
  test_frontend_scope_review -v           8 tests passed, 0.262 seconds
```

The 28 frontend tests include the candidate's original 25 and the three
independent cases above. Python used the existing isolated dependency path and
`tests` module path. Counts overlap with candidate and subsequent CI gates and
must not be added as distinct product coverage. Only this review report and
independent tests are committed atop the frozen candidate.

The review did not rebuild or independently rehash the candidate's compiled
bundle, repeat wider director checks, use a browser, or establish layout,
playback or assistive-technology acceptance. Full hosted/image/native-ARM64
gates and those broader product checks remain separate. No mutation API,
provider request, paid action, cloud change, deployment or user-volume action
was performed.
