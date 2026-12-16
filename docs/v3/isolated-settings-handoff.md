# Offline owner-only workspace Settings handoff (#73 / #77)

**Not a Gemini test or deployment.** A trusted, owner-operated Linux terminal
can enroll one workspace override without using a public host or tunnel. No
real key belongs in chat, a ticket, a command, the environment, or a screenshot.
Do not give an agent access to a terminal while entering the key. Use a local
non-recorded terminal; disable history capture of pasted secrets. Never use
this in a shared or recorded terminal.

Prerequisites: an independently reviewed checkout containing
`tools/isolated_settings.py`, its pinned Python dependency from
`requirements.txt`, and Linux unprivileged user/network namespaces. Use a
trusted isolated Python installation in which `python3 -I -S` can locate
the approved site packages via `sysconfig`. Do not use a production host,
production data or a general-purpose Cutline workspace. The storage key file
is sensitive; keep its directory separate from all workspace backups and
under the owner's exclusive control.

1. In AI Studio check the intended project and select/create a key in that
   exact project. Independently record the association, eligibility and
   billing terms **without** recording the key. A prefix or a user-entered
   project name is not evidence. No code in this helper contacts Google.
2. From that checkout, use this once. The two example locations are for a
   private machine with encrypted local storage. Prefer a separate,
   owner-controlled vault mount for the second one. Both directories must
   be **new, private, empty**, outside the checkout and each other.

   ```sh
   (
     set -eu
     umask 077
     launcher="$(pwd -P)/tools/isolated_settings.py"
     python="$(command -v python3)"
     data="$HOME/cutline-s1-local"
     vault="$HOME/cutline-s1-vault"
     mkdir -m 700 "$data" "$vault"
     cd "$data"
     unshare -Urn env -i "$python" -I -B -S "$launcher" "$vault"
   )
   ```

3. Only after the **hidden** prompt appears, paste the Gemini key privately.
   As in the browser, leading and trailing whitespace is trimmed; internal
   characters are never removed. The helper checks both the application's
   own key format and the isolated HTTPS sender's supported syntax. This
   includes Google's `AQ.` authorization API keys, but not OAuth bearer
   tokens, arbitrary dotted strings, or shell assignments. Empty input, cancellation, unavailable hidden input and
   invalid format have distinct fixed messages before any vault write. Do
   not share the input, and do not repeat enrollment in the same folders.
   The app uses the same `POST /api/providers/key` action as Settings →
   Gemini and spending → Workspace override → Save override. It uses no
   listener and no worker. The helper sets only an ephemeral storage
   encryption key in-process, writes that storage key under the private
   vault as `settings.fernet` with mode 0600, and verifies the encrypted
   Settings row and absence of runs. The provider credential is *not* put
   into an environment variable. Preserve both folders privately. Don't
   upload, print, or copy the vault into the workspace.
4. Successful output says “Workspace override saved. No provider request.
   Not verified for sending.” Record the version and sealed-row digest
   privately for the authorized reviewer. The digest identifies the saved
   ciphertext, not a billing project. Never share the actual key or vault.
   If any condition fails, stop and inspect only the non-sensitive cause.
   An interrupted attempt can leave files. Do not delete or rerun in place.

Live use still requires independent project/credential and isolated host
enrollment, exact build/request evidence, current all-in invoice bound and
headroom, reservation, and separate one-shot send authorization. This helper
does not certify or issue any of them. The offline owner prompt is **not**
a public app login, payment authorization, or provider key validation.
