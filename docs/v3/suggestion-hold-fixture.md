# Unconfirmed suggestion: offline support walkthrough (#79)

This is a diagnostic fixture, not a production reconciliation procedure.
No API key, provider request, or database from a real account is needed.

1. Run the suggestion tests against a disposable workspace:
   `PYTHONPATH=tests python -m unittest -v test_suggestions`.
   The timeout case makes one fake Gemini call, returns HTTP 503, and leaves
   one existing suggestion reservation untouched. An immediate second click
   returns the existing cooldown error without another call.
2. Reopen the fixture. The saved maximum remains reserved; the account's
   daily and monthly checks include a reserved row even in later periods.
   Do not count the rate-limit rows as purchases. The account suggestion
   ledger contains an opaque ID, ceiling (USD cents), disposition and
   creation time, not a workspace binding, provider receipt, or billing decision.
3. The **Suggestion charges** disclosure on Create is static and can be
   opened without sending anything. A lost browser response is distinct from
   a server-confirmed hold: the former cannot establish whether a reservation
   exists. **Check saved suggestion**, when shown, rechecks the workspace
   for a draft the tab already received. It neither settles a hold nor buys
   another suggestion.

A reserved maximum is not a confirmed charge. A row marked `exposure`
also is not a verified provider bill. An in-flight hold is not distinguishable
from a timed-out one from these fields alone. Do not release a hold because
of age, a missing result or a blank billing report. Never ask for the Gemini
key, raw prompt, or a full billing statement.

There is no verified billing-support mailbox or operator settlement UI in
this slice. A per-attempt history, evidence-based reconciliation, correction,
and scoped operator view still depend on #78. Do not create a second ledger.
