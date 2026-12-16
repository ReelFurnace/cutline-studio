# Saved-run recovery (#66)

Create and Library link recently held runs to **one** recovery surface: run detail.
The lists use the existing scoped recent-runs response, capped at 30 recent runs,
and do not query each run’s ledger, speculate about its eligibility, or perform
a mutation. Library's paginated finished shelf remains separate. Going directly
to an older saved run uses the same authority. Current Gemini availability is
relevant to **new** submissions, not permission to recover an old one.

| Control | Authority and scope |
|---|---|
| Create Short | Original new-run consent, configured current key, account/workspace admission and budget. Never used to recover an existing receipt. |
| Check accepted request | Server `actions.resume`, intent `poll`, original credential and receipt. Recovery-only fence stops before the next purchase. |
| Rebuild saved export | Intent `local`: required purchased artifacts present. Reuses original files, without a new provider submission. |
| Continue saved run | Intent `continue`: compatible saved contract, original pin, no uncertain operation, admission and remaining spending authority. May authorize the next new purchase, as stated on the page. |
| Paid replacement | Independent server `actions.replace` eligibility, reason, exact versioned quote and explicit confirmation. Revalidated at POST. Never implied by Resume. |
| Clean download / captions / approval | Finished-run controls; local export, download and review are not provider recovery. The #72 action-version and account/workspace boundaries are unchanged. |

The UI reads per-run eligibility from authenticated `GET /api/runs/:id`; the
server reevaluates it on mutation. A workspace switch is not permission to act
on the old workspace. No original receipt, artifact identity or exposure is
rewritten when removing the current key.

## Redacted disposable fixture observation

Observed with `tools.legacy_browser_fixture.running_fixture().check()` (no
worker and zero provider transport attempts). These are reserved **fixture**
cents, not billed usage. Account, receipt and credential identifiers are omitted.

| State | Current key | Original pin | Retained receipt count | Exposure | Decision |
|---|---|---|---:|---:|---|
| Before removing current workspace key | Yes | Available | 1 | 74¢ | Original-receipt poll eligible |
| After removal | No | Same pin digest | 1, same receipt digest | 74¢ | Same poll and action revision |
| Later current key exists, historical pin missing | Yes | Missing | 1 | 74¢ | ORIGINAL_PIN_UNAVAILABLE; no fallback |

The same fixture returned local rebuild eligible and paused new replacement
(`LIVE_PAUSED`). In a separate explicitly enabled fake replacement fixture the
consent route retains 10¢ of prior exposure; an unconfirmed or stale quote cannot
queue replacement. Media fixtures are not a creative-quality assessment.

The Node DOM tests run shipped client handlers; the Settings removal and
storyboard tests use actual local WSGI responses. They do **not** prove a real
screen reader spoke the update, native keyboard behavior, or a deployment.
