# Inspector reflow and keyboard Refresh: reproduced browser fixes

Base: exact merged development `6eda05f4247bee7dd5a20584d6119269194edc4b`.
Isolated relevant-source snapshot, original blobs verified. No remote write,
production account/data, provider call, new product route or auth/transport change.

## Confirmed defects

1. **Reflow (high usability):** a legitimate long literal example.test source URL
   and a long unbroken research identifier in the brief exceeded the viewport.
   The source URL/brief paragraphs sit outside the old li-only wrap rule.
   At 320/390 CSS px document.scrollWidth was 12,282 px; desktop1280 was12,374.
   Reproduced on the actual authenticated WSGI inspector, not synthetic HTML.
   Fix: inherited overflow-wrap:anywhere and min-width:0 scoped to the inspector
   root. Text is retained exactly, not truncated or converted into a fetched link.
2. **Keyboard completion (medium usability):** Tab x6 then Enter on Refresh
   removed keyboard focus when the control became natively disabled. After
   successful delayed GET focus was BODY, with no success live-region text.
   Fix: keep the busy control focusable, expose aria-disabled/aria-busy, and guard
   repeat activation synchronously. Keep native disabled on terminal scope hold.
   A stable polite status region reports loading, pause and successful load.
   Moving focus elsewhere while pending is respected; no forced refocus.
3. Self-review reproduced a new local-guard edge after pagehide/abort. Releasing
   the guard in the existing pause handler fixes that trap; the regression fails
   before that correction and passes afterward. No read transport is changed.

Product diff is only PlanInspector.tsx and inspector.css. Existing generation
tokens, cancel/late-result handling and scope-invalidating alert focus remain.

## Actual observed browser results

Runtime: Playwright1.62.1 + headless Chromium158.0.8127.0, fresh browser contexts,
deviceScaleFactor1, CSS viewports320x844 /390x844 /1280x900.
This is NOT physical mobile, screen-reader speech, or cross-browser testing.

| Check | Baseline | Final candidate |
|---|---|---|
| document.scrollWidth at320 | 12282 | 320 |
| document.scrollWidth at390 | 12282 | 390 |
| document.scrollWidth at1280 | 12374 | 1280 |
| Focus after delayed Refresh | BODY at all widths | Refresh BUTTON at all widths |
| Completion status | None | Saved evidence loaded. |
| Busy repeated Enter | One GET | One GET |
| Old story during scope check | Hidden | Hidden |
| Real scoped409 response | Story removed; alert focused | Same |
| Page external requests / mutation requests / errors | 0 /0 /0 | 0 /0 /0 |

Same-origin review GETs were delayed0.9s by the isolated wrapper. It then changed
only the request's scope pin so the REAL server returned409 WORKSPACE_CHANGED.
This verifies fail-closed display behavior, not an actual Google sign-out or
account-switch journey. The browser's page network log contains no POST or
external URL fetch. Fixture teardown measured0 provider attempts,0 v3_runs and
0 budget records. No worker/supervisor was started.

The test fixture seeds a caller-supplied four-shot offline director plan through
the existing service, then serves the actual Studio page/API and built assets.
It uses disposable databases and explicit fake Basic-auth credentials. All
fixture HTTP mutations are denied; provider transports and external sockets
are blocked. Browser credentials are origin-scoped to an explicitly validated
127.0.0.1 URL, and fresh contexts do not use any user's browser profile.

## Verification and retained evidence

- `npm run typecheck`: passed.
- Focused `PlanInspector.refresh`, existing `PlanInspector`, and `PlanStory`
  suites:33 tests passed. Includes five new refresh regressions.
- `npm run build`: passed, same single entrypoint and unchanged npm lock.
- Final three-viewport real-browser run: passed all geometry/focus/read-count/
  scope assertions. A320 screenshot shows preserved Refresh focus; another
  shows the wrapped literal supplied URL. Both contain synthetic fixture data.
- `git diff --check`: passed at freeze.

Evidence under the isolated workspace's `evidence/`:
`baseline-browser.json`, `candidate-final-browser.json`,
`baseline-320.png`, `candidate-final-320.png`,
`candidate-final-source-320.png`. Final JSON includes fixture teardown counts.
Exact hashes accompany the handoff; captures are not product source files.

The system Chromium path was absent and official Playwright CDN download
returned403. Cloud CUA could not reach the executor's separate loopback namespace.
An isolated test-only @sparticuz/chromium158.0.1 package from the registry supplied
the observed browser. Its npm integrity was
sha512-Dke+49EVhHZTFiaNV65V7+U0WCQMvQp1cDSs14zy5lSPu5hQgkv0Z13L9JOCfTKMGImHEhN9R/BlOugLE+G5Vw==.
No project dependency or system installation changed.

## Re-run (no application/provider credentials required)

Use an already available isolated Playwright installation and compatible browser.
From repository root, after the existing pinned frontend build:
```sh
CUTLINE_PLAYWRIGHT_MODULE=/absolute/playwright \
CUTLINE_BROWSER_EXECUTABLE=/absolute/headless-browser \
CUTLINE_FIXTURE_PYTHON=/absolute/pinned-venv/bin/python \
node tools/inspector_browser_check.cjs candidate
```
The runner starts/stops its own loopback fixture. It validates the generated
URL before origin-scoped fake authentication. It refuses external/mutation page
requests and asserts the real scoped rejection and zero-spend teardown.

No complete media/image suite, broad app acceptance, physical-device testing,
manual screen-reader work or production deployment was performed. This evidence
is limited to the named #149/#151 browser cases, not closure of all release gates.
