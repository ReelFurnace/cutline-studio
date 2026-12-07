# Private settings and Google integration

The Settings page saves the private studio's name, default brief, narrator, and
per-Short budget in SQLite. Create uses them as editable defaults. They do not
authorize any spend. Live mode still requires explicit confirmation and the
worker's existing daily/monthly limits. The Gemini key remains server-managed
and is never returned in settings.

## Google sign-in, independent from YouTube

The private studio is still single-owner. A Google session lets the allowed
owner sign in; it does not create users, approve uploads, or change API spend.
Existing Basic access remains an operator fallback. Protect the host with TLS,
request rate limits, and backups. Prefer an HTTPS domain you control for the
OAuth staging origin and verify it in Google Cloud when required. Bring the Google client secret to the hosting
secret store, not the repo, logs, browser, or chat.

1. For this deployment, create a **Web application** OAuth client for Google
   identity. Register `<studio HTTPS origin>/auth/google/callback` exactly.
2. Set `CUTLINE_PUBLIC_ORIGIN` to that HTTPS origin, without a path;
   `CUTLINE_GOOGLE_CLIENT_ID` and `CUTLINE_GOOGLE_CLIENT_SECRET` to this
   client's values; and `CUTLINE_GOOGLE_OWNER_SUB` to the intended owner's
   verified Google account subject from a trusted OpenID claims source. An
   optional `CUTLINE_GOOGLE_OWNER_EMAIL` adds an email check, not a replacement
   for the subject. Add the owner as a test user if your consent app is in testing.
3. With no credentials configured, the legacy operator sign-in still works and
   Google access stays off. Test on an isolated origin before production.

## YouTube read-only channel check

A separate consent screen requests only `youtube.readonly` for the signed-in
owner to identify their channel. Use a separate Google Cloud project/client
and register `<studio HTTPS origin>/auth/youtube/callback`. Enable YouTube
Data API v3 in that project. Configure the independent
`CUTLINE_YOUTUBE_CLIENT_ID` and `CUTLINE_YOUTUBE_CLIENT_SECRET` only after
checking the project's privacy and consent setup.

This first settings release shows a short-lived channel metadata snapshot, not
a durable connection. It does not retain a Google access/refresh token, modify
channel data, schedule, or publish. Removing saved channels deletes local metadata;
manage Google permissions at <https://myaccount.google.com/permissions>. Before
enabling a beta integration, finish and review the privacy policy, consent,
revoke, and authorized-data deletion flow against
[YouTube Developer Policies](https://developers.google.com/youtube/terms/developer-policies).
Do not claim the read-only check is production publishing support.

## Remaining parity

- Invite-only signup, separate accounts, workspace membership/isolation, theme,
  assets and channel brief management beyond Create defaults.
- Encrypted, write-only per-workspace Gemini credentials with version pins and
  safe rotation; keep current environment-hosted configuration separate.
- Durable YouTube connection with revocation, refresh/reconnect, account and
  channel selection, dry-run scheduling, and authorized private test upload
  after staging review.
- Discovery, automated editorial and performance feedback, configurable retry
  backlog and notifications; plan and validate independently.
- Leave the legacy data, videos, Google client and deployed services intact.
  Cutover and any future retirement are separate, reversible rollout decisions.

### Legacy settings checklist

| Old ReelFurnace section | New ReelFurnace in this branch | Still needed |
| --- | --- | --- |
| Provider keys and model settings | Read-only Gemini availability; no xAI | Encrypted key entry and rotation; validated Gemini model choices |
| Channel Brief | A saved workspace name and editable defaults for voice, brief and cap | Full channel brief, version history, references, guardrails, and per-workspace hard limits |
| YouTube connection | Separate read-only channel lookup and local snapshot removal | Durable OAuth grant, channel choice, reconnect, programmatic revocation and staging upload |
| Account | One invited owner via Google subject allowlist; password fallback for operator access | Multi-user accounts, profiles, invitations, workspace permissions, themes and account controls |
