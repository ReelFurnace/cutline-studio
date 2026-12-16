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
