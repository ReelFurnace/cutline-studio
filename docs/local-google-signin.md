# Test Google sign-in locally

This launcher uses real Google sign-in and a temporary ReelFurnace database.
It listens only on loopback over HTTPS and uses the same secure session
cookies, OAuth callback code, and onboarding screens as production. It does
not start a generation worker or enable paid providers or YouTube. Nothing
from your production environment or database is needed.

## One-time setup

1. In a **development-only** Google Cloud project, configure Google Auth
   Platform for testing and create a **Web application** OAuth client. Register
   exactly `https://localhost:8443/auth/google/callback` as a redirect URI. Use
   separate credentials from the live website. If the client's audience setup
   requests test users, add your local testing accounts. Don't grant YouTube
   or Gemini scopes for sign-in; the app requests only `openid email`.
2. Install [mkcert](https://github.com/FiloSottile/mkcert). Trust its local CA
   in your browser and create a certificate for `localhost` on the machine
   running the browser. Keep the key private and outside the repository:

   ```sh
   umask 077
   mkdir -p "$HOME/.config/reelfurnace/dev"
   mkcert -install
   mkcert -cert-file "$HOME/.config/reelfurnace/dev/localhost.pem" \
     -key-file "$HOME/.config/reelfurnace/dev/localhost-key.pem" localhost
   ```

## Run the smoke test

Install the repo's Python dependencies. From the repo root in Bash, enter
the **development** credentials without echoing or recording the secret:

```sh
read -r -p 'Development Google OAuth client ID: ' REELFURNACE_DEV_GOOGLE_CLIENT_ID
read -rs -p 'Development Google OAuth client secret: ' REELFURNACE_DEV_GOOGLE_CLIENT_SECRET
printf '\n'
read -r -p 'Intended local owner Google email: ' REELFURNACE_DEV_OWNER_EMAIL
export REELFURNACE_DEV_GOOGLE_CLIENT_ID REELFURNACE_DEV_GOOGLE_CLIENT_SECRET REELFURNACE_DEV_OWNER_EMAIL
python -m tools.dev_google_signin \
  --cert "$HOME/.config/reelfurnace/dev/localhost.pem" \
  --key "$HOME/.config/reelfurnace/dev/localhost-key.pem"
unset REELFURNACE_DEV_GOOGLE_CLIENT_ID REELFURNACE_DEV_GOOGLE_CLIENT_SECRET REELFURNACE_DEV_OWNER_EMAIL
```

Open <https://localhost:8443/sign-in> (not the IP address). The first Google
sign-in checks the intended owner's verified email and derives the stable
owner ID from Google's trusted response. It does not print the ID or tokens.
After that, use **Sign in with Google** again to verify the normal owner flow.
Use a separate browser profile or private window with another authorized
test account to verify the member flow: finish workspace setup, skip the
Gemini key, and confirm that the Create screen asks for a key. The dev
launcher never sends a video-generation request, even if a key is entered.

Stop the launcher with Ctrl+C to discard its workspaces, sessions and owner
pin. If you use a different port, register its exact HTTPS callback in the
development OAuth client and pass the matching `--port`. Do not bypass
certificate warnings or forward this development listener to the internet.
