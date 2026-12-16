# Read-only plan inspector

This is the first React/TypeScript entry for #147, under the architecture
decision in #145. It consumes saved, authenticated director review responses.
It does not create a director job, decision, run, provider request or replacement.
The original `/director` UI and its pending-command storage remain separate.

## Reproducible local checks

Use Node **24.22.3** and npm **11.21.3**, with the existing Python requirements
installed from the repository root. `package.json`, `.node-version`, `.npmrc`
and `package-lock.json` record the toolchain, exact direct dependencies, registry,
integrities and install policy. Lifecycle install scripts are disabled.

From this directory:

```sh
npm ci --ignore-scripts
npm run typecheck
npm test
npm run build
```

The component tests invoke `python ../tests/frontend_fixture.py` through the
repository root. That isolated fixture saves caller-supplied plans through the
real journal and captures actual authenticated WSGI review/history responses.
It denies sockets. React tests consume those responses, including a real
rejected response; a test helper does not invent a successful save.

The build emits `web/plan-inspector-build/.vite/manifest.json`, one JS entry and
one stylesheet. Generated output and `node_modules` are ignored by Git and the
Docker build context. From the repository root, exercise the actual built files
through the real Studio routes and compare a second build:

```sh
python -m cutline.frontend_preflight --inventory /tmp/inspector-build.json
npm --prefix frontend run build
python -m cutline.frontend_preflight --compare /tmp/inspector-build.json
```

The inventory path must be new; the command refuses to overwrite an existing
file. The preflight creates only a fresh temporary workspace, starts no worker
or listener, denies sockets, tests shell/asset/auth/scope/feature holds, and
checks that reads create no run or spending record. It is not a browser test.

## Runtime integration

`/plan-inspector` and `/plan-inspector/director_job_<32 hex characters>` require
authentication and the existing offline/director-journal feature gate. Both
features remain off unless enabled by the application configuration. Scoped
links compare with the authenticated active account/workspace; they do not
select or authorize a different workspace.

`cutline.frontend_assets` accepts a closed single-entry manifest structure and
bounded local asset names. Descriptor-relative reads reject symlinks, hardlinks,
special files, oversize data and files changed during a read. The route serves
only the two manifest-selected outputs. Missing or incompatible builds hold the
inspector with a 503 while `/director` remains available. Asset hashes in the
qualification inventory bind the build evidence; the filename is not a promise
of cryptographic content verification against an attacker controlling the image.

The Python runtime serves static assets. The Node/npm build stage and its source,
tests and dependencies are not copied into the final image. Existing Python base,
user, capability labels, command and media gates remain unchanged by this slice.
An image qualification command also requires `node` and `npm` to be unavailable
on the runtime PATH.

The minimal consumer displays variable saved shot coverage, independent audio
placements, silence, optional minimum/preferred/maximum duration, source claims
and retained findings. Imported source text/URLs remain text and are never
fetched. The read client allows only two fixed GET shapes, checks both scope
headers and the response envelope, bounds JSON bytes, and supports cancellation.
Page inactivity hides evidence; return/focus checks scope again. React effects
may read saved evidence but cannot mutate anything or allocate request IDs.

## Current limits and follow-up

The display parser supports the existing `cutline.v3` draft / director-journal
contract at 30 fps. Unsupported versions hold with a link to the original review;
this slice does not claim the upcoming transition schema is display-qualified.
The two/seven-shot examples are caller-supplied fixtures, not model output or
creative-quality evidence. Full inspector acceptance remains #149, shared
command/recovery state is #148, write migration is #150, and real browser,
keyboard, layout and assistive-technology qualification is #151. No runtime
speed or development-productivity improvement has been measured yet.

CI adds locked install, strict types, component tests and two-build comparison.
The existing offline/native ARM64 jobs additionally exercise the built inspector
in the isolated, non-root, read-only Python image. Those hosted image results and
independent review must pass before this candidate can be accepted for staging.
