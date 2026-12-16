# Managed suggestion spending (#79)

The existing authenticated `POST /api/topic-suggestion` remains the only entry
to request a paid suggestion. It still requires the existing confirmation and
cooldown. A managed credential binds the request to an existing credential
version, account/workspace, configured model, and a canonical fingerprint of
the logical text request (not a hash of provider wire bytes). The selected
workspace reserves one bounded local estimate in the existing shared ledger
before committing intent. No second request follows a timeout, read, or
settlement. The credential value and prompt are not stored in spending rows.

- Unknown transport outcome retains the original reservation across billing
  windows and restart. If post-response local bookkeeping fails, the prior
  durable intent conservatively retains its reservation.
- A definite synchronous response is estimated exposure, consistent with
  the previous accounting path, not settled billing. A usable redacted
  correlation ID can mark the response observed by a specific attempt; it is
  hashed and is neither a cloud invoice nor authoritative proof of non-charge.
- Historical account holds, and future calls through unbound legacy environment
  credentials, stay in the existing account suggestion table. The shared
  budget reads both sources once under its existing guard. Do not migrate,
  rename, release, or infer historic identifiers from their age or key state.
- The Create action **Check saved suggestion spending** uses the existing
  authenticated, scoped V3 spending read when available. It only shows a
  managed hold count and directs the user to their operator; it never posts,
  polls the provider, clears exposure, shows raw IDs, or edits their brief.
  An unavailable read does not imply no hold. It is not the separate draft
  recovery button.
- Disposable fixture receipts can reconcile a suggestion through the shared
  #78 service, using scope-matching ledger binding, signed preview and
  independently provisioned evidence. An explicit verified correction appends
  history. Generic reconciliation cannot settle suggestion attempts. Normal
  Studio has no new settlement route and production receipt custody is not
  enabled. Timeout with no authoritative evidence remains held.

The inherited bounded local reserve is still an estimate, not actual current
provider pricing, entitlement or caps. No production credential, invoice, or
provider dispatch was used for the acceptance tests. The CLI's fixture-only
mode is not authority to reconcile an actual Gemini account.

The canonical managed path requires the actual Studio startup flag that
enables the authenticated spending read. With V3 disabled, even a provisioned
key stays on the previous safe account-budget path; it does not create an
invisible managed attempt. No prior hold is dropped by either path. Toggling
the environment alone does not grant a capability already closed at startup.

In the disposable workflow, receipt-less timeout may be resolved only with
fresh typed, independent proof for the exact original account/workspace,
attempt, request digest and credential version. The proof kind and immutable
redacted source digest are bound to the signed versioned preview and committed
under the budget guard. The original receipt remains absent. Missing, stale,
foreign, malformed, expired or unbound proof does not release a hold. If
competing corrections use the same before-state, only one can append it.

## Interrupted-send ownership exercise

Only the direct, disposable fixture can install a synthetic authority and an attempt-local
file lock before writing dispatch intent. It remains held across the simulated
POST and outcome write; no request-time Studio integration accepts this authority,
chooses the fixture model, or routes its work to a provider. The account budget guard is not held during transport.
The private, separately provisioned, same-UID authority directory must sit
outside the account ledger directory. The file binds the immutable attempt,
scope, request, model, original pin, and SQLite device/inode. A matching inode is not proof against an in-place
restore; versions restored without changing the inode must be independently
attested or left held. On recovery the
operator must take the exact original nonblocking lock and match the original
dispatch-tail audit event under the account guard. A verified interrupted
sender changes only the local state to uncertain and records an audit; the
original reserved amount, absent receipt, credential, and request stay intact.
A separate verified late proof may then settle; the recovery never sends.

There is no automatic lease expiry, cleanup, replacement, retry, production
startup wiring, or normal Studio write endpoint. Active sender, missing or
corrupt authority, copied/replaced ledger, and ambiguous outcomes remain held.
The fixture does not attest a production storage generation or detect a
privileged replacement of both local state and independent authority. Until
ordinary Studio has an approved durable authority and a verified restore
ancestry contract, its crash-stranded dispatches remain held and are not
released through this fixture. The synthetic cross-process tests exercise
terminated senders before/after simulated transport, active-lock refusal,
and failed final bookkeeping without contacting a provider.
