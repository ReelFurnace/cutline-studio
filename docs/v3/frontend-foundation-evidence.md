# Frontend foundation candidate evidence — 9 December 2026

Scope: #147 under #145, with a minimal read-only consumer from #149. This is an
implementation candidate; independent review, hosted image qualification and
broader product/browser acceptance are separate gates.

## Source and preserved boundaries

The candidate starts from `77edfb89dc496938911832a2448d1bb76dd455ba`, the reviewed
source-bound director composition. Its new source is isolated in `frontend/`,
`cutline/frontend_assets.py`, `cutline/frontend_preflight.py`, a separate shell,
small inspector routes, and focused build/test integration. `web/director.js`,
domain modules, journal pins, Store transactions and production HTTP entry point
are unchanged. Root records the final commit/tree in the PR after independent
review; this file does not guess its own containing commit hash.

## Executed local qualification

| Check | Observed result |
|---|---|
| Clean `npm ci --ignore-scripts` | Succeeded with Node 24.22.3 / npm 11.21.3 |
| `npm run typecheck` | Strict typecheck passed |
| `npm test` | 20 tests passed, actual saved WSGI fixture responses |
| New asset/route tests plus existing director UI suite | Final combined gate: 17 tests passed in 13.919 seconds |
| Production build | One 234,081-byte JS entry, one 215-byte CSS output, 206-byte manifest |
| Consecutive rebuild inventory | Identical JS/CSS/manifest names, bytes and SHA-256 values |
| Built-entry preflight | Actual Studio WSGI shell/assets, auth, scope, headers, HEAD and feature hold passed; zero new runs/spending |

The JS gzip size reported by Vite was approximately 73.44 kB. This describes the
initial build; it is not a performance benchmark. Build timing is host-dependent
and is not a release claim.

The final local gate repeated a clean locked install, strict types, all 20
component/read tests, both builds and their real-WSGI inventory comparison, the
17 Python/legacy-UI checks, and Python compilation. The combined log SHA-256 is
`7823cda93b25dbf2dd1dbaccf177355a4b96a124c11381d4dceba5595b4ec964`;
the JSON build/WSGI inventory SHA-256 is
`9e47a92bd7955d7d562dc486c0bd0230eba69375a6d15810b23ae98d377fa13b`.
The workflow YAML and its 18 shell run blocks also parsed successfully.

Direct versions are React/React DOM 19.3.1, TypeScript 7.0.2, Vite 8.4.2,
Vitest 5.1.2, plugin-react 6.3.1, jsdom 31.0.1 and Testing Library React 16.3.3.
The lockfile includes resolved registry URLs and integrity values for all
resolved packages; its SHA-256 is
`ed1d807e39b9a2a8626c578487d5b4d4b0885b2f9ada1d525b7abbe23ac5488d`.

| Output | SHA-256 |
|---|---|
| `.vite/manifest.json` | `4d293a2e56c504d2506aba8c76025a170adcb526fac3fb2b0cf5747a916fcc6c` |
| `assets/plan-inspector-VsgrJMJm.js` | `3248b4d88e5ca5d04cadff6f50b6b1bb1ae517b281536fa9d3934d17d3e5f447` |
| `assets/plan-inspector-CqjfAoWR.css` | `d680e36db9f9aae61daf871c3670de68943c15b950612b001c44c41d74032c73` |

The tests check unsupported/malformed display records, changed account/workspace
headers, response byte limits, cancellation, late responses, StrictMode/remount
GET-only behavior, no pending-storage writes, source markup treated as text,
actual unequal two/seven-shot coverage, narration crossing cuts and explicit
silence. A real rejected journal response exposed an initial wrong finding-field
name (`remediation` versus actual `action`); the parser was corrected and the
retained rejection now renders. A test harness URL transformation and a mock
typing issue were also corrected before these passing results.

The filesystem tests cover duplicate manifest keys, invalid Unicode, unknown
entries, traversal/external URLs, unsupported imports, file size bounds,
symlinks, hardlinks and FIFO rejection. WSGI tests preserve private/no-store,
same-origin CSP, nosniff, auth and HEAD behavior. Missing/bad builds hold only
the new route. The unchanged director UI suite checks its existing save/retry
identity and measured-edit recovery behavior through real WSGI.

## Remaining evidence

No local Docker daemon or real browser was used for this candidate. Hosted
offline and native ARM64 image jobs must validate the new builder and runtime
check. They preserve every existing media/image gate. #151 retains actual
browser keyboard, responsive-layout, focus and accessibility acceptance.
The React Testing Library/jsdom checks are component evidence only.

This candidate does not complete #149 or migrate write controls. Unknown
transition schema versions hold rather than being displayed as supported.
No supplied source has become verified; no paid provider call, cloud change,
deployment, user-volume migration or production promotion occurred.
