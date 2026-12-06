# Private node404 release gate

This is a first single-owner canary. Never point it at another application's
database, storage, provider key store, reverse-proxy route, or Docker network.

1. Obtain a fresh authenticated operator connection. Verify the saved node404
   host key. Read resource limits, free space, and the service listening on
   port 8078. The former application's settings, credentials and volumes are
   out of scope.
2. Fetch Cutline's exact CI-green SHA into a separate checkout. Authenticate
   to this repository only. Use the Cutline Compose project and named volume.
   Keep the provider switch off. Generate a fresh studio password on the host
   and deliver it only via a secure channel; don't print it in a log.
3. Start Cutline listening only on host loopback. Verify the database, worker,
   fixture export and unauthenticated rejection. Configure a new HTTPS hostname
   only after confirming that adding the route won't disrupt existing services.
   Validate the proxy config before a graceful reload. Verify that other sites
   still answer and that Cutline keeps the API and artifacts authenticated.
4. Provision dedicated Gemini and xAI keys securely. Verify pricing and
   supported model access before turning on live mode. Run one 30-second
   science explainer using the approved cap, take note of receipt statuses and
   estimated exposure, and inspect the saved MP4, captions, playback and sound.
   Stop on an ambiguous provider operation, a failed run, or a budget boundary.
5. Keep the launch private until backup restoration, resource limits, provider
   usage reconciliation, and restart recovery are tested on the host. To roll
   back, remove the Cutline proxy route and stop only the Cutline Compose
   project. Keep its volume intact so receipts remain available.

## Beyond the private release

Move the queue and spend journal to PostgreSQL before running multiple workers.
Use a transaction to claim a short lease with a fencing token, commit the
paid-dispatch marker before network I/O, and let one reconciler read saved
provider receipts. An expired lease is never evidence that a paid request was
not accepted by its provider. Keep immutable media in private object storage,
retain each artifact and billing reference independently of the queue, and
validate retention against incomplete paid runs.

Add a tenant-aware API and identity provider, separately encrypted tenant
credentials with per-run credential version pins, owner-reviewed recovery
actions, durable backups and alerts. Test crashes around each state transition
and concurrent reservation, and run a controlled real-provider canary before
inviting anyone. Use an outbox for optional analytics or queue notifications.
Add Kafka only if actual scale or several consumers require independent event
replay; it is not the source of truth for billing or provider acceptance.
