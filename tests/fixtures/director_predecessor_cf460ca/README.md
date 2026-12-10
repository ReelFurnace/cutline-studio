# Director journal predecessor compatibility fixture

`api.py`, `costing.py`, `execution.py`, `integration.py`, `store.py` and `timeline.py` are exact committed source bytes from
`cf460ca6fecb66b89ab6065f825752e204fa2328`, the composed application immediately
before the durable director journal. They are inert regression fixtures, not
alternate application entrypoints or an executable deployment image.

`sha256.json` identifies those copies and the remaining unchanged shared dependencies
used by the compatibility tests. Tests fail if any dependency changes; do not
refresh a hash to describe changed source as the old reader. Retain the original
dependency or explicitly review a new compatibility boundary instead.

The current compiler binds caption text to the pinned transcript; the
predecessor did not. Its retained `timeline.py` is the original dependency
(SHA-256 `907ce42a6638e1f3b00ddf52ed3f0b1c9b00cbba750f94498399cb645b1dd344`),
recovered from the identical blob in development commit
`da5daf2e9cab59117173eeb7daf9e979367faca8`. The historical renderer and
reviewer are reloaded against this copy, not the installed compiler.

The historical compiler admitted nonzero narration source offsets; the current
offline compiler rejects them at preview, while the worker still checks old
graphs at measured assembly. The preserved compiler uses its own trusted scope
and revision types throughout the historical fixture, not current classes.

The timing integration retains `store.py` at its original SHA-256
`32b10e83669c3851ee89cb61a26b715c1bc23fe09020c7c06aa0e8b6f1fdd847`.
The new trusted admission precondition is not described as historical behavior.
The additional renderer/compiler/measurement dependency hashes are taken from
the same predecessor commit, not inferred from the current source identity.

The tests import the old Store, API and worker bridge under isolated module
names. The bounded loader also reloads the unchanged review/worker modules while
the old Store is bound, including dynamic artifact imports, and restores every
module binding on exit. It checks class identity and source location. They
open only disposable SQLite workspaces produced by the current service, retain
all journal rows and guards, refuse old API requests for journal resources, and
run the actual shared worker against an interrupted local journal intent. No
graph or legacy run is admitted, no journal callback is repeated, and no
spending record is created. The test fixture denies network sockets.

Timing compatibility tests retain a real measured, explicitly authored local
proposal. The old API omits its routes and the old worker does not admit it.
An explicitly admitted revision uses the pre-existing V3 execution contract:
the old worker renders a 15-second silent calibration export while reusing all
original video assets, preserving the parent/proposal and creating no provider
dispatch or spend reservation. Host preflight still refuses an image switch
while that ordinary execution queue is active.

This establishes the tested Python reader/worker behavior for the pinned
predecessor. It is not a complete container rollback, host-helper installation,
authenticated browser, backup/restore rehearsal or permission to run an image
that fails the existing asset-history and spending capabilities.
