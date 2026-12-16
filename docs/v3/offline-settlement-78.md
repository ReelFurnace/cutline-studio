# Offline reconciliation walkthrough (#78)

The supported local entry is the fixture console described below. Normal Studio
contains no settlement route or composition change.
A disposable authenticated operator harness provisions a fixed actor, a private
preview signing key and typed synthetic evidence. Only a matching immutable
attempt/request/quote/credential/receipt in the same workspace can use it.
The user cannot provide a settlement action, actor, amount, source evidence
body or billing timestamp. An evidence ID is a selector, not proof.

1. Inspect the existing spending read, then POST a verified fixture evidence ID
   to the attempt's offline settlement preview in the authenticated test harness. No money or audit events change.
2. Review the displayed before/proposed amount, action, reason and billing time.
   Commit the evidence ID, preview version and signed preview digest.
3. Reopen the authenticated redacted audit view and inspect the immutable
   before/after events. Identical commit replay does not make another event;
   another decision from a stale preview must be re-reviewed.
4. A verified synthetic conflict marks the existing attempt as an account hold
   without declaring any new charge or rewriting recorded exposure. Account
   admission shares the same guard and must honor the resulting hold.

Synthetic evidence supports proven-prepared non-dispatch, confirmed charge,
confirmed non-charge, continued hold and correction. Non-charge/charge against
a provider outcome require the retained receipt. The ledger keeps uncertain
exposure across billing windows. Loading an earlier snapshot does not invent a
settlement or make a release: production deployment would additionally need an
authoritative recovery checkpoint to identify events missing from that snapshot.

This increment does not grant a production operator role, discover/authenticate
real invoices, add a production operator UI, or write suggestion settlements.
An untracked real purchase cannot be attached to an arbitrary attempt; real
untracked-purchase detection, evidence authority, account binding, restore
qualification and alert routing need separate work. Generic protected Director
namespaces remain closed. No reconciliation command dispatches or retries a
provider call.


## Runnable local operator entry

Run `python -m tools.offline_settlement_fixture confirmed-charge` (or
`confirmed-non-charge` or `continued-hold`). The command creates a private
temporary database and synthetic evidence internally, prints inspection and
preview, and only writes the fixture decision after `APPLY FIXTURE` is typed.
It then displays the redacted audit. The CLI has no database, credentials,
provider, network, repository or evidence-file options. Leaving the prompt
or entering anything else stops without settling. Operator authority here is
only possession of that disposable local console; this is not a Studio role.

The CLI uses the same OfflineSettlement service and BudgetLedger transaction
as the authenticated WSGI test adapter; that adapter adds no Studio endpoint. The signed preview pins the exact accounting
snapshot in addition to the evidence, actor and operation. An exact committed
replay reports the current ledger state without another mutation. The evidence
catalog may supply a trusted minimum version to quarantine a restored older
attempt; a local database alone cannot prove that later records once existed.

## Durable synthetic authority and rollback exercise

`python -m tools.offline_settlement_durable provision` generates a private
disposable fixture handle in /tmp. Keep the generated authority directory
outside any backup or restore of its separate ledger directory. As the same
local OS user, run `... audit HANDLE`, `... settle HANDLE`, and optionally
`... admit HANDLE` to try an 11-cent synthetic reservation. Settlement
requires `APPLY FIXTURE`. The caller cannot supply actor, charge, receipt,
scope, evidence body, price, or a custom application database. The command
trusts the UID and the private provisioned authority. It does not defend
against control or rollback of that authority by the same trusted OS principal.
Use `provision --observe-untracked` to have the synthetic evidence source
produce a separate untracked observation. Provisioning immediately records an
immutable alert and actual account hold on a verified anchor without
inventing an amount for the missing provider operation. Subsequent fixture
admission refuses with no new reserve; there is no external alert delivery.

Every supported write checks the authority fingerprint of the complete
bounded fixture ledger, serializes on its external lock, and publishes a
durable pending marker before the database write. A clean external checkpoint
advances only after the accounting transaction succeeds. Interrupted commits,
missing/older/divergent snapshots and missing authority require held forensic
inspection; this command never repairs, releases or retries them. Admission
uses the same checkpoint and existing account budget guard. This is a
specific fixture property, not a rule for normal Studio workers, a production
account-recovery capability, or a way to discover unseen provider purchases.
