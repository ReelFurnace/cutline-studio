# Isolated browser verification for saved-run recovery and workspace names

## Current evidence and limitation

`tools/legacy_browser_fixture.py` serves the actual `Studio` application on a loopback-only address with disposable databases and known fake credentials. Product API and page responses are not replaced with successful mock responses. No generation worker starts. Provider entry points, provider HTTP transport and non-loopback socket connections are blocked inside the fixture process. Google and YouTube configuration is absent.

The fixture and HTTP behavior were verified on 9 December 2026 against source parent `f55007f7ab51b98ec9d8206ea581c32190b925d1`. The report includes individual production-file hashes so its scope can be compared with a later candidate. Three targeted tests passed in 1.431 seconds. The tests verify disposable data cleanup and environment restoration, original-pin behavior, actual replacement consent/stale-quote endpoints, and the provider/socket denial guards.

**Real-browser and screen-reader checks remain unrun.** Python Playwright is installed in the execution environment, but the discovered `/usr/bin/chromium` launcher points to an absent `/usr/lib/chromium/chromium` binary. No Playwright browser executable was cached. The normal Chromium installer returned HTTP 403 from its download service, so installation was stopped. The HTTP and DOM-harness evidence must not be relabeled as a real-browser pass.

Observed, redacted HTTP evidence is stored in [legacy-recovery-http-2026-12-09.json](evidence/legacy-recovery-http-2026-12-09.json):

| Scenario | Observed result |
| --- | --- |
| Current key removed after accepted fixture operation | Original-pin polling remains eligible. Receipt and pin identity hashes stay the same. Exposure remains 74 cents before and after removal. |
| Original pin missing while a new current key exists | Recovery is ineligible with `ORIGINAL_PIN_UNAVAILABLE`. |
| All required purchased outputs retained | The offered action is local rebuild. |
| Global live setting disabled | Paid replacement is ineligible with `LIVE_PAUSED`. |
| Isolated replacement-dialog fixture enabled | A current replacement quote exists. The focused test verifies refused unconfirmed/stale quotes, then one explicitly confirmed local queue mutation without another provider request. |

No report contains a real credential or raw original provider receipt. Saved media files are labeled identity fixtures, not playable exports or creative-quality evidence.

## Run the default fixture

From the repository root, with the normal Python dependencies installed:

```sh
python tools/legacy_browser_fixture.py --serve --report /tmp/cutline-browser-http.json
```

The command prints its actual ephemeral URL, scenario URLs and a fixture-only Basic-auth login. The fixed login is `owner` with password `offline-browser-fixture-only`. These credentials grant access only to disposable local test data. The command has no option to use production data or a real provider key. Stop it with Ctrl+C; its temporary data is deleted.

The default fixture sets `CUTLINE_ENABLE_LIVE=0` only inside its own process. Omit `--serve` for a short HTTP verification run that exits immediately. The report always says `browser_status: not_run`; a later browser session needs its own observed evidence record.

Use a fresh isolated test browser/profile or the documented browser-control interface. Do not attach this harness to a signed-in user browser, inspect user profiles, or reuse an external account session. An automated browser runner should allow only the printed fixture origin and block external requests. If the available browser cannot reach the loopback fixture, keep the UI acceptance item open and use an appropriately connected test environment.

## Keyboard, recovery and status walkthrough

Record candidate file hashes, browser/version, URL, observed accessibility roles, keyboard sequence, before/after API state and screenshots. A browser accessibility-tree inspection can verify roles and names but must not be described as a human screen-reader speech test.

1. Open the printed `accepted` run. Reach **Check accepted request** using Tab. Confirm the control is enabled even though global live generation is disabled. Keep that tab open.
2. In Settings, use the keyboard to activate **Remove stored key**. Check the native dialog's accessible name and focus. Escape/cancel must close it without changing the key; focus should return to its invoking control. Reopen, confirm removal, then revisit the run.
3. Confirm the original poll action and its explanation remain available. Check focus preservation while the run polls unchanged state. The current key does not determine this action. Activating it may queue the fixture's original receipt check, but the fixture has no worker and cannot contact the provider.
4. Open `missing_pin`. Confirm the unavailable status is exposed in the accessibility tree and explains restoration of the original pin. There must be no enabled recovery control that silently borrows the latest key.
5. Open `local`. Verify the separate local-rebuild wording and keyboard action. This only queues temporary local work; no worker executes it.
6. Verify links from Create and Runs lead to the same saved-run detail flow. Library contains completed runs; do not fabricate a completed export or claim media playback from the retained identity fixtures.

Capture the run detail and scoped API snapshots after each meaningful action. Do not count transport-blocking test probes as real provider calls; the guard test raises before external I/O.

## Isolated replacement-dialog phase

The actual product intentionally hides paid replacement when global live generation is disabled. To exercise its real quote dialog in a separate disposable process:

```sh
python tools/legacy_browser_fixture.py --replacement-dialog --serve --report /tmp/cutline-dialog-http.json
```

This changes the live setting only inside that fixture process. It still uses fake credentials, never starts a worker and blocks provider transports/external socket connections. Confirming a quote may mutate the temporary local queue and archive the original exposure; it cannot execute the purchase.

1. Open the printed `replacement` run and use Tab/Enter to open **Retry script…**. Verify the native dialog name, quoted amount, retained-exposure explanation and confirmation wording.
2. Cancel with the keyboard, then Escape on a second attempt. Check focus returns to the invoking control and the run/exposure are unchanged. Opening a dialog alone must produce no replacement POST.
3. To invalidate an open quote, send an authenticated POST to `/__fixture/stale-replacement` with `X-Cutline-Fixture: cutline-offline-browser-v1`. This route exists only in the CLI wrapper, not in the product application. It changes the fixture's stored failure reason; it does not mock a product response.
4. Confirm the old quote. The actual product API must return 409, retain the held run and original exposure, and expose useful feedback. Check focus and status when the dialog closes, including the case where normal background refresh replaced the original button.
5. Reopen after the new quote is displayed. Confirm it explicitly. Verify the queue transition, retained prior exposure and unchanged original pin. A second confirmation of that quote must fail.

The stale-quote control requires the fixture Basic-auth credential, the special header and POST; an unmarked request is refused. It accepts no arbitrary run ID, SQL, file path or credentials.

## Workspace rename walkthrough

Use a fresh default fixture so recovery mutations do not distract from the name assertions.

1. In Settings, rename **Browser original** to a decomposed/whitespace variant such as `  Café  Stories  ` and submit with the keyboard. The response, form and active-workspace picker should show **Café Stories**.
2. Reload Settings and compare the form, picker and `/api/workspaces` list. The default workspace ID remains `default`; its runs remain reachable under the same IDs.
3. Try creating `CAFÉ STORIES`. Expect useful duplicate feedback; the active workspace must not change.
4. Create a new workspace named **Browser original**. The prior name is reusable; the new workspace has a different immutable ID. Test the create/switch dialog's keyboard behavior and focus.
5. Switch back, check a case-only rename and reload again. Capture authoritative responses, observed UI names and unchanged original run/pin/asset references. The process-termination and migration tests provide separate durable-storage evidence.

Attach the completed browser record to #66/#69 with the reviewed candidate and CI links. Until that happens, the fixture is preparation and HTTP evidence; it is not closure of those browser acceptance requirements.
