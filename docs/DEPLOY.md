# Publish and deploy Cutline with GitHub

A successful **Verify ReelFurnace Studio** run from a push to main builds a Linux ARM64 image and publishes it to the private GHCR package. Pull requests do not publish or deploy. The deployment uses a registry digest, not a moving tag, checks the commit label, and skips older automatic runs if main has moved. To redeploy or roll back, dispatch **Deploy Cutline to node404** from main with the full SHA of a commit whose main verification passed.

## One-time production bootstrap

1. On node404, create a dedicated Cutline runner service account. Do not add it to the Docker or sudo groups and do not reuse the legacy ReelForge runner. Register it with the organization runner group **cutline-production** and label **cutline-node404**. Restrict the group to this private repository and the selected workflow `ReelFurnace/cutline-studio/.github/workflows/deploy.yml@refs/heads/main`. If workflow restrictions are unavailable, leave automatic deployment disabled.
2. A node404 administrator installs reviewed `deploy/node404/deploy-cutline` as root-owned mode 0755 at `/usr/local/sbin/deploy-cutline`. Allow only the Cutline runner account passwordless sudo for that exact executable with environment reset and no SETENV; no shell, general sudo, Docker socket, or reading the production environment file. The helper validates arguments and uses only Cutline’s image namespace, Compose project and volume.
3. Create root-owned `/opt/cutline-studio/production`, not writable to other users. Copy `compose.yaml` and `private-edge.yaml` from the current verified deployment. Confirm the existing volume and loopback/private bridge port mappings are preserved. Create `runtime.json` with the exact current string values for `CUTLINE_PUBLIC_SIGNUP`, `CUTLINE_PUBLIC_LIVE`, and `CUTLINE_ENABLE_TOPIC_SUGGESTIONS` from the active image override. Keep `/opt/cutline-studio/.env` as-is. Do not put production secrets in GitHub.
4. With production deployment still disabled, prepare the admission fence. As an administrator, verify the existing production tree, then make only the top-level `/opt/cutline-studio` directory and its new `production` directory root-owned and not group/world-writable; do not recursively chown releases, data, or change `.env`. Create `production/admission.lock` as a root-owned regular file (mode 0644). Never replace or delete that inode during ordinary releases. Mount it read-only from that absolute source to `/run/cutline-admission.lock` in the bootstrap override and set `CUTLINE_ADMISSION_LOCK=/run/cutline-admission.lock`. Compare the resolved named volume and both existing private/loopback port mappings with the known-good deployment before applying the override.
5. The running legacy image does not enforce the fence. Make the first upgrade a controlled maintenance operation: stop new Cutline requests at its ingress, drain existing ones and confirm no other caller can submit to the original container, then verify every workspace is idle before replacing it. Keep the known-good image and its original configuration available; do not run new or resumed Shorts as smoke tests. Check both loopback and public HTTPS, confirm that the mounted fence blocks both a local submission and worker admission in a disposable fixture, and confirm a saved Short still opens. Restore ingress only after the checks pass. Unattended deployment refuses to update from an unfenced container. Do not enable it until a fenced image is live.
6. Restrict the GitHub production environment to main. Verify the first non-deploying run created a private package with Actions access for this repo. Once the runner and helper are verified, set the repository Actions variable `CUTLINE_PRODUCTION_DEPLOY=enabled` and dispatch the current verified main.

The workflow uses only GitHub’s short-lived token for the private registry. The host stores no long-lived GitHub registry token. The app holds a shared lock while accepting a new/resumed/replacement Short or executing worker work. Deployment takes that same lock exclusively before inspecting the workspace queues and holds it through replacement and rollback. If a request or worker is active, or any Short is queued or running, deployment stops without restarting Cutline. New admissions receive a retryable 503 during rollout. If the new container fails readiness or the sign-in boundary check, the helper restores the prior image. Verify the health probe and the public hostname after the first deploy; publishing alone is not production deployment. No changes to the older ReelForge stack are required.


## First release with account-wide spending limits

Install the reviewed deployment helper on node404 before rolling out an image
with account-wide budgets. The GitHub deploy step requires its
`--require-account-budget-v1` protocol. An older helper refuses the request
before pulling or switching images. For the first transition, an administrator
must pause Cutline intake, drain queued/running work and in-flight requests,
start the previous release with video generation and topic suggestions disabled,
and verify it is paused before using the v1 helper. The helper refuses a paid
incompatible predecessor. Never run both old and new paid workers against the
data volume. The production override requires
the existing SQLite database and fails closed if it is missing.

Once account-level budgeting has been activated, an incompatible rollback must
keep paid video generation and topic suggestions paused. The rollback still
restores sign-in, review and export access; it is not a spending-policy
downgrade. Preserve account and workspace SQLite data (including WAL state),
the rollout marker, and the previous known-good image. Restore service from
that compatible baseline before turning paid calls back on. Never bypass the
paused fallback by restarting an older manual Compose configuration. Release
requires a full offline rollback drill and separately authorized host helper
installation. The feature-tier change gives all signed-in accounts the same
rules, but does not turn on the independent deployment master switches or start
a provider request.

## Future YouTube activation (separate from this deployment)

The application defaults to YouTube linking and periodic Google requests being
**off**. The repository Compose file exposes `CUTLINE_ENABLE_YOUTUBE_LINKING` for
local testing. node404 instead deploys from the protected, root-owned
`production/compose.yaml` snapshot; updating the source Compose file does not
change that host configuration. Do not add a YouTube flag to
`production/runtime.json`: the installed helper validates its exact three
existing rollout keys.

After the public domain, policy pages, mailbox, distinct OAuth client and
consent configuration have been verified, have the host administrator review a
separate update that sets/passes `CUTLINE_ENABLE_YOUTUBE_LINKING=1` and the required
credential settings in the protected production Compose/environment files. Keep
secrets out of GitHub and logs. Do not activate the link as part of an ordinary
image release; verify the actual deployed configuration before starting a live
read-only consent test. Manual video export does not depend on this feature.
