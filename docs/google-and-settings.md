# Accounts, workspaces, Gemini and YouTube

Google sign-in is the production account entry point. A verified Google subject
identifies its own account; matching email addresses do not join accounts or
transfer private data. All signed-in accounts have the same Studio features.
The original account's existing workspace and recordings stay mapped to its
verified Google identity. Public signup does not grant server permissions.

## Workspaces

Use the picker in Settings to create or switch workspaces. Each workspace has its
own genre, channel brief, audience, editorial guardrails, narrator, model
selection, per-Short cap, runs, and YouTube connection. Genre and other supported
creative settings are pinned when a Short is queued. Video generation currently
supports English narration; language notes are not a language switch.

## Gemini and spending

Save your account default Gemini key in Settings. Workspaces can inherit it or
save an override. Choosing **Use account default** replaces the override for
future requests. Removing an override pauses that workspace until another key is
saved or the account default is selected; removing the account default does not
remove workspace overrides. Only a mask and key source appear in Settings.
Account defaults never cross account boundaries. A run pins its encrypted key
version at admission; edits, rotation, and removal do not change an already
admitted run. A former server key does not authorize new public runs.

An enabled key and explicit authorization are required to create a live Short.
The estimated cap is not a provider quote. UTC day/month limits are shared
across all workspaces in an account, in addition to each per-run cap. Topic
suggestions use a separate rate limit and also count toward the same account
spending caps. A suggestion reserves its estimated text cost before contacting
Gemini. Uncertain submissions retain that reservation across UTC boundaries
until reconciled. Suggestions require an effective key and saved brief and
never launch a Short. The deployment master switch still controls paid video
generation for all accounts; enabling it is not a grant of server permissions.

## YouTube and export

Connect YouTube from Settings in the intended workspace, then review the public
connection terms and privacy notice before continuing to Google. You can connect a
different YouTube identity in each workspace. Authorizations are read-only;
ReelFurnace does not upload or schedule publication. Use Library to download and
upload in YouTube Studio. Switching accounts or workspaces before the Google
callback can require restarting the authorization, rather than connecting the
wrong workspace. Google can revoke a shared underlying grant when the same
YouTube identity was granted access in multiple workspaces.

Deployments configure separate Google sign-in and YouTube OAuth clients with
HTTPS callbacks and a protected storage encryption key. Leave
`CUTLINE_ENABLE_YOUTUBE_LINKING` disabled until the public domain, privacy and
terms URLs, support mailbox, Google OAuth client and consent configuration have
been verified. Set it to `1` explicitly to allow new connections and background
Google authorization checks and revocation retries. Existing YouTube
authorization for the original account remains on its default workspace only.
Do not place provider keys, OAuth secrets, or storage encryption keys in source,
logs, or URLs. Read-only channel access and provider limit behavior should be
verified after a real deployment without starting or publishing a Short.


Channel snapshots expire after 24 hours. The studio periodically prunes expired
rows, checks read-only authorization without fetching channel details, and retries
unconfirmed disconnects. A confirmed invalid grant clears its cached metadata and
encrypted authorization, while a temporary outage does not discard the grant.
