# Provider contracts and migration evidence — 9 December 2026

This increment follows the runtime in PR #128. It adds the offline provider
adapter and missing migration/crash tests; it does not enable a live transport
or remove the release gates in #63/#76/#109.

## Implemented and verified

The provider journal binds the original request, account, credential version,
execution revision and attempt to durable receipt and media evidence. It uses
the shared budget ledger rather than a second exposure total. Lost outcomes,
conflicting identities and incomplete billing remain held. Poll, cancel and
download limits persist across adapter restarts. Entirely local saved-media
recovery does not depend on the original credential remaining available;
actual provider reads still require its original pins.

The tests exercise 39 provider scenarios, including actual local three-second
720p/24-fps MP4 measurement and persistence. They use fixture transports only.
Six new admission tests cover populated legacy bootstrap, incomplete initial
bootstrap, durable marker/table interruption, post-confirmation lost ACK and
saved-payload/terminal-state contradictions. Three naming tests use actual
SIGKILL of a child writer at committed journal/cache boundaries and verify
original run/submission IDs, encrypted keys/model pins, receipts, budget records,
asset paths, hashes and inodes survive recovery and name-collision migration.

The combined local invocation of provider, costing, admission-migration and
name-crash modules passed **64 tests in 3.854 seconds** at local `b6a91b4`.
Independent review separately ran the provider/costing 55-test set on the
runtime and all nine new migration/crash cases. The two reproduced provider
defects—unbounded aggregate inline caching and a needless credential requirement
for local asset replay—were corrected and independently rechecked.

See [the provider review](provider-independent-review-2026-12-09.md),
[adapter contract](offline-provider-adapter-contract.md) and updated
[legacy acceptance audit](legacy-acceptance-audit-2026-12-09.md).

## Remaining gates

The adapter accepts only explicitly injected offline fixtures. HTTP transport,
graph dispatch binding, actual account/model access, complete applicable
pricing, conditioning modes and live quality remain incomplete. #80/#85/#88
remain open. #67 has its additional offline evidence; #66/#69 still need the
specified real-browser interaction evidence. A DOM mock is not browser proof.

A separate review reproduced a financial rollback defect: opening a V3 ledger
with the previous application can recreate an exposure view that omits V3.
This can also affect a current process reading that sibling ledger. The new
writer-contract/read-snapshot fence is being implemented separately for
#76/#109. This increment does not resolve that defect, and cannot justify
production promotion. No paid provider or production operation occurred.
