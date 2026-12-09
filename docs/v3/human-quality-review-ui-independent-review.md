# Independent review: authenticated human-review UI

Date: 2026-12-09. Scope: the default-disabled UI increment for #92, not closure of
the broader quality-review card or authorization to enable a deployed service.

## Reviewed identity and result

- Candidate commit: `147f05fa4ef62a2d691aa031c63fc6650767c0d3`.
- Candidate tree: `0e4b7cf4105c661979cbbbc7daed2f525f47838b`.
- Parent: `9fb3554`.
- Review took place in a separate worktree. Candidate application code was not
  changed. This review adds only this report and two independent regression
  tests.

**No blocking finding was identified for this explicit offline increment.** The
candidate is ready for the normal integrated review/CI process with the UI flag
still off. It is not a browser acceptance result, a real human video review, a
production-quality verdict, or a reason to close #92.

## Authority and privacy

The WSGI server resolves the authenticated owner/member and active workspace
before comparing request pins. Neither the workspace header nor the new account
and workspace review pin selects an account or changes authorization. The new
review pin protects the private-mode case in which the transport workspace pin
alone is only `default` for different accounts. Mismatched, empty and repeated
pins are rejected before a V3 read or mutation. Auth remains mandatory even when
an otherwise anonymous local studio has no configured password.

The new independent tests exercise a real owner run and two disposable verified
member identities, each with a workspace called `default`. After each account
switch, old pins fail for review pages, run reads, export paths and review-session
creation. Both JSON-header and native-media-query pins are exercised. A matching
new pin returns only the new account's empty run list; the owner's run remains
unreadable to that account. Response scope headers track the authenticated
identity. These tests inject a verified identity at the existing authentication
seam; they do not requalify Google/OIDC authentication.

The client checks response scope headers and session binding before rendering
review data. Existing ReviewService derives principal, run, immutable execution
and media hashes, current rubric, applicable dimensions and trusted context on
the server. The frontend cannot supply a human identity, source authority,
provider permission or production flag. The shared `owner` principal remains a
shared-account identity, not proof of a distinct person.

Protected pages and successful V3 JSON/media use `private, no-store`; error
responses retain `no-store`. Authenticated MP4, VTT and technical evidence were
tested using actual temporary artifacts and GET/HEAD/Range. Pins also accompany
native media and download URLs. HTML metadata/display names are escaped and
review data is placed in text nodes. Existing JSON intent, Origin, CSP and release
lock checks remain in force.

## Async state, recovery and immutable review history

Read/mutation generations and AbortController prevent delayed responses from
repopulating the page after an observed scope mismatch or navigation. The scope
hold hides account content, pauses media, removes its source and caption tracks,
and invokes the media element's `load()` operation. Failed state refresh holds
new edits and unloads media. Focus/visibility checks are read-only. The supplied
DOM regression exercises an account/workspace change while an older run read is
delayed; the old result cannot restore the player.

The complete mutation body and original request identifier are saved in tab
session storage before dispatch. A pending mutation locks further writes.
Refresh, reload, focus and playback do not automatically POST. Explicit retry
uses the original serialized body even after visible input changes; discovering
the same request identifier in history does not silently discard that body.

The supplied tests drop acknowledgements after actual service commits for both
an observation and a submitted review. Exact manual replay preserves one record.
They also exercise an actual local release lock refusal, pre-dispatch storage
failure, failed read recovery and actual service-clock expiry. Existing service
tests verify immutable-history replacement guards, original-report verdict
validation, stale/cancelled/foreign artifact holds and idempotency after restart.

Local notes survive a same-tab reload, including notes from an expired session.
Editable declarations are not restored as checked boxes, and a new session
receives no inherited viewing approval. A permanently held pending request
remains explicit instead of being silently rewritten or discarded. Session
storage is not a cross-device draft store; closing a tab or clearing storage may
lose unsent notes. The candidate documents that boundary.

## Explicit human input and accessible structure

No media event creates evidence. Observations require a manually selected kind,
bounded note, measured frame range and explicit self-attestation. Scores, results
and supporting observations start unselected. Per-dimension evidence and factual,
audio and caption rules remain checked by the server. A separate confirmation
requires a fresh declaration before submitting the final ratings. Escape and
cancel send no mutation and restore focus in the DOM tests.

The HTML includes labels, fieldsets/legends, a skip link, status/alert regions and
a labelled confirmation dialog. Source and DOM checks cover focus movement,
disabled states and the prohibition on automatic playback. The CSS includes
visible focus and reduced-motion treatment. These are useful structural checks,
not evidence of native keyboard/dialog behavior, screen-reader output, video
decoding, caption presentation or responsive visual layout in a real browser.

Technical, creative, factual, current-binding and production states remain
separate. Missing trusted source context, synthetic-only media and unavailable
production promotion remain visible holds. A stale saved decision is not
presented as acceptance of a new export. Test declarations are software fixtures
and are not human viewing or creative-quality evidence.

## Reproducible offline evidence

Run with installed project dependencies and `PYTHONPATH=tests`:

```sh
python -m unittest test_v3_review_ui test_v3_routes test_v3_review_service test_v3_quality_report -v
python -m unittest test_v3_review_ui_independent -v
node --check web/review.js
node --check tests/review-ui.cjs
git diff --check
```

Observed at the frozen candidate:

| Gate | Result |
| --- | --- |
| Supplied UI, routes, durable service and rubric tests | 63 passed in 101.189 seconds |
| Independent same-workspace account-switch and anonymous-pin tests | 2 passed in 0.167 seconds |
| Frontend and DOM-harness syntax | Passed |
| Whitespace/diff check | Passed |

The UI suite uses local FFmpeg media and the real WSGI/service persistence through
standard-input/output IPC. Its DOM, native dialog and video element are test
doubles. Socket creation is denied in the UI and new independent regressions.
No actual browser, alternate browser route, proxy, user session, cloud, provider,
paid operation, deployment or external write was used for this review.

## Remaining acceptance

`CUTLINE_V3_REVIEW_UI` and `CUTLINE_V3_OFFLINE` still default to `0`; this change
does not enable live provider work. Host schema/image compatibility for review
history, combined-branch CI and separately authorized staging validation remain
release gates. Actual browser layout, native playback/captions, authenticated
tab-switch behavior and assistive technology are unverified. Provider-output
human inspection, reviewer calibration, real creative/factual evidence and the
user's production verification remain outstanding parts of the product work.
Keep #92 active; do not mark the whole card done from these offline results.
