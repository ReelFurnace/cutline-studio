# #149 pure PlanStory extraction and actual fixture coverage

## Source and boundary

Base: published #153 `36cdcef11df5f07f38c00726178f96d90203db67`.
Isolated relevant-source snapshot, with original files verified by Git blob SHA.
No change to #148's frozen foundations, transport, runtime contract parser, effects,
authentication, entry point, Vite config, server, API, worker or provider path.

The old private Story already rendered real variable placements, continuity and
separate audio. This work extracts that implementation instead of replacing it.
`PlanStory.tsx` is pure and receives only the existing validated Manifest
projection. `PlanInspector.tsx` composes it in the existing authenticated review
path and imports the same 30-fps duration formatter. Existing loading/scope/error
ownership remains in the inspector.

Added visible identities:
- Complete event array with actual event IDs and descriptions.
- Scene IDs and each scene's actual declared event references.
- Shot/source and placement IDs, scene association, purpose and prompt.
- Audio/source and placement IDs with the original independent intervals.

No shot-to-event association is invented: the current projection does not expose
shot.event_ids. Scene associations and shot.scene are the available authority.
Placements retain the existing parser's chronological ordering. Source objects
are not mutated or reordered. Text remains escaped React text, not fetched URLs
or markup. No links or active media are added.

## Actual-service fixtures, not fabricated UI successes

New `tests/plan_story_fixture.py` reuses the existing DirectorJournalTests fixture,
which uses a disposable SQLite tree, denies sockets, disables live generation
and supplies hand-authored imported responses. Existing frontend_fixture.py and
its six-row history are unchanged.

Cases are saved through the actual director service and read through the real
scoped review GET:
- Unequal two shots: silent_window_15, durations 210/240 frames, one real scene,
  one 450-frame intentional-silence placement; no narration is invented.
- Four shots: science_prism_30, durations 180/240/210/270, one real scene.
- Seven shots: science_water_cycle_30, durations 120/120/120/120/120/150/150,
  four real scenes. Audio spans visual cuts independently.
- Explicit character transformation and intentional return/motif retained.
- Null versus 450-frame optional minimum, distinct target and maximum.
- Literal markup in saved scene/event/purpose fields.
- Actually empty history, queued/incomplete, rejected, uncertain callback and
  changed-policy hold. The policy-hold GET is captured while the policy mismatch
  remains active; no successful response is relabelled in TypeScript.

Each capture checks no database row-count change on GET, no generated run and no
budget record. The fixture neither claims a model generated these stories nor
evaluates factual accuracy, visual identity, retention or creative quality.
Actual scene counts are 1/1/4 for the 2/4/7-shot cases, NOT 2/4/7 invented scenes.

## Checks

Pinned Node24.22.3/npm11.21.3, unchanged package lock Git blob
eae9b186f7eee3ccabd51193276363941c9dce8f (SHA256
ed1d807e39b9a2a8626c578487d5b4d4b0885b2f9ada1d525b7abbe23ac5488d).
Fixture Python3.12.16 with cryptography51.0.1 from the isolated existing venv.

Executed from frontend/:
- `npm run typecheck`: passed.
- `PATH=/absolute/pinned-venv/bin:$PATH npm test -- tests/PlanStory.test.tsx tests/PlanInspector.test.tsx`:
  28 tests passed in two files, including existing scope invalidation, late result,
  inactive-page clearing, untrusted-source text, StrictMode and GET-only tests.
- `npm run build`: passed, same single allowlisted entry point.
- `git diff --check`: passed at review freeze.

Retained actual captured output: `evidence/plan-story-wsgi.json` in the isolated
review workspace, not a product file. It includes only synthetic fixture data.

Before/after build, same dependencies/config:
- Baseline JS 234,167 bytes, gzip shown by Vite 73.48 kB, 16 modules.
- Candidate JS 235,345 bytes (+1,178 bytes), gzip 73.76 kB, 17 modules.
- CSS unchanged at 215 bytes.
These are size observations, not a performance/development-speed improvement.
Single-run build times are not a benchmark.

## Remaining acceptance

No real-browser keyboard/focus/responsive/manual-accessibility qualification was
performed. DOM/component tests are not that evidence. No complete server/media,
provider, container/image or paid quality suite was run for this bounded slice.
The current source's saved maximum policy is only displayed; this extraction
does not impose any new video-duration cap or reinterpret user settings.

#149 remains open pending independent review and the remaining browser/release
qualification. This does not close #147, #148, #150 or broader product cards.
No remote write, merge, deployment, production data access or provider call.
