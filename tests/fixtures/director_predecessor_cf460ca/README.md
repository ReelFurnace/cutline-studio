# Director journal predecessor compatibility fixture

`api.py` and `integration.py` are exact committed source bytes from
`cf460ca6fecb66b89ab6065f825752e204fa2328`, the composed application immediately
before the durable director journal. They are inert regression fixtures, not
alternate application entrypoints or an executable deployment image.

`sha256.json` identifies those copies and the ten unchanged shared dependencies
used by the compatibility tests. Tests fail if any dependency changes; do not
refresh a hash to describe changed source as the old reader. Retain the original
dependency or explicitly review a new compatibility boundary instead.

The tests import the old API and worker bridge under isolated module names. They
open only disposable SQLite workspaces produced by the current service, retain
all journal rows and guards, refuse old API requests for journal resources, and
run the actual shared worker against an interrupted local journal intent. No
graph or legacy run is admitted, no journal callback is repeated, and no
spending record is created. The test fixture denies network sockets.

This establishes the tested Python reader/worker behavior for the pinned
predecessor. It is not a complete container rollback, host-helper installation,
authenticated browser, backup/restore rehearsal or permission to run an image
that fails the existing asset-history and spending capabilities.
