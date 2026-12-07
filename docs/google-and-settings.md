# Private studio settings, sign-in and publishing rehearsal

## Workspace and Gemini

A single owner can create or switch between isolated workspaces. Runs, media,
settings and scheduling each use that workspace's storage. The original data
directory stays the default workspace without moving files. Only the default
workspace can generate with live Gemini until studio-wide spend accounting is
shared across workspaces. Others can run offline demos and rehearsals.

Save a name, default brief, audience, tone, guardrails, voice and default budget.
The English Short pipeline pins creative preferences on each new run and still
requires explicit spend approval. Changing defaults does not change queued or
completed runs. The current model picker lists only Gemini models with a tested
request format and reservation price; arbitrary or unpriced models are rejected.

Set `CUTLINE_STORAGE_ENCRYPTION_KEY` to a stable Fernet key in the hosting
secret store, never in Git, logs, or chat. Back it up independently of the
database. The Settings form writes the Gemini key once, never returns it, and
creates an immutable version for admitted runs. Removing the active key stops
new admissions; earlier encrypted versions remain only for pinned runs. A
never-managed installation can still use the original environment key. Once
the owner manages/removes a key in Settings, no fallback is attempted.
Legacy unpinned jobs may not be safely resumed after cutover; settle them first
without rotating the original provider key. The deployment-wide live switch
and run/day/month caps remain in force.

## Separate Google sign-in and YouTube connection

Configure the trusted HTTPS `CUTLINE_PUBLIC_ORIGIN`, a web application OAuth
client for Google identity, and a separate client/project for YouTube Data API
v3. Register each exact callback path on the approved staging hostname:

- Google sign-in: `/auth/google/callback`. Set `CUTLINE_GOOGLE_CLIENT_ID`,
  `CUTLINE_GOOGLE_CLIENT_SECRET` and the intended owner's verified
  `CUTLINE_GOOGLE_OWNER_SUB`. `CUTLINE_GOOGLE_OWNER_EMAIL` is an optional
  additional check. Existing owner-password access remains a fallback.
- YouTube: `/auth/youtube/callback`. Set `CUTLINE_YOUTUBE_CLIENT_ID` and
  `CUTLINE_YOUTUBE_CLIENT_SECRET`. OAuth consent requests only
  `youtube.readonly` and is separate from sign-in. Use the same stable
  database encryption key configured above. Encrypted refresh credentials let
  the owner check the connection; access tokens are not stored. Disconnect
  hides metadata and revokes at Google. An uncertain revocation stays pending
  for owner retry; it never appears connected. Connections are owner-wide,
  while runs and rehearsals are workspace-scoped.

Manage Google access at <https://myaccount.google.com/permissions>. Review the
privacy, test-user, consent and verified-origin requirements before enabling
OAuth for real accounts. See [Google OAuth](https://developers.google.com/identity/protocols/oauth2/web-server)
and [YouTube Developer Policies](https://developers.google.com/youtube/terms/developer-policies).
These features have offline tests; a live callback with the intended owner is
a separate staging gate. The app can list the owner's Google sessions, revoke
other sessions and sign out. Team invitations, member roles and tenant account
isolation are not implemented.

## Publishing

Approved saved MP4s can be scheduled, cancelled and rehearsed locally.
The database prevents duplicate schedules and records a simulation separately
from an actual publish. A rehearsal has no channel and never copies connected
YouTube account data into schedule history. No upload grant,
outbound upload, or public posting is implemented here.

Do not reuse read-only consent as approval to upload. Future live acceptance:
explicitly authorize one test upload, explicitly set private visibility and
no subscriber notifications, omit any publish time, and verify the remote
video remains private. Preserve legacy app, data, and credentials until the
new flow is staged and verified. See
[YouTube upload API](https://developers.google.com/youtube/data/reference/rest/v3/videos/insert).

## Individual accounts (public beta)

Default operation is still the private single-owner studio. In a staging deployment,
set `CUTLINE_PUBLIC_SIGNUP=1` only after configuring the HTTPS origin, external
Google OAuth Web client, immutable `CUTLINE_GOOGLE_OWNER_SUB`, and the existing
32-byte `CUTLINE_STORAGE_ENCRYPTION_KEY`. Add the exact
`https://YOUR_DOMAIN/auth/google/callback` redirect URI to the Web client. Use
`openid email` for sign-in and verify Google’s external consent requirements for
the chosen domain. Test with the verified existing owner and an unrelated account
before public rollout. Do not point the staging app at the production data volume.
When public signup is enabled, the shared Basic password is ignored; the pinned
owner's Google subject alone retains access to the existing owner studio. An email
address match never grants owner access. Require a separate backup and verify
public HTTPS plus unauthenticated API denial before removing the password.

New individual accounts must save a workspace name and non-empty channel brief
on the first sign-in. A user can skip the Gemini key and add it later in Settings;
Create shows a warning and does not enqueue a Short while their key is missing.
A member’s first workspace has a separate on-disk account root. Workspaces,
provider keys, usage ledgers, submissions, work queues, media, and rehearsed
schedules are restricted to the signed-in account. The old owner’s environment
key is never eligible for member work, even when their stored key is missing or
invalid. YouTube linking is owner-only during this beta; publishing stays simulated.

`CUTLINE_PUBLIC_LIVE=1` separately enables member live jobs when
`CUTLINE_ENABLE_LIVE=1`; member live mode is BYOK and available only on the
member’s default workspace until cross-workspace billing is implemented. Local
offline-demo generation is not exposed to member accounts. The preview caps this
instance at 25 member accounts, 3 workspaces per member, 24 retained runs per
member, one active run per member and six active member runs per host. There is no
automatic deletion of user videos. Before increasing those limits or opening
signup, provide user support/deletion processes, HTTPS edge rate limiting, and
monitor disk usage and queue latency. Use a privacy notice and contact appropriate
to the public beta.
