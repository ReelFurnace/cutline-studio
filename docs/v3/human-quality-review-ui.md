# Authenticated human quality review interface — #92

## Scope and activation

This increment provides a review interface for an **existing completed V3 run**, using the real durable [ReviewService](durable-quality-review-service.md). It introduces no generator, critic model, provider transport, repair action, production approval or paid operation.

The page requires both `CUTLINE_V3_OFFLINE=1` and the new **`CUTLINE_V3_REVIEW_UI=1`**. Both default to `0` in Compose. The existing V3 API retains its existing enablement rules; disabling the UI hides its entry link and returns 404 for `/reviews` and `/reviews/{run_id}`. Authentication is required even in an otherwise anonymous local development configuration. Public deployments retain their sign-in/onboarding redirects.

Source availability is not production activation. Enabling this page must use an image and host preflight compatible with the immutable review-history family described in [the deployment contract](review-history-deployment-contract.md). The UI performs no migration, schema repair, grant of provider authority or credential lookup. Its new Compose flag does not enable paid work. No deployed configuration was changed to validate this increment.

## Reviewer journey

The Runs page links to **Review saved videos** when the UI flag is enabled. `/reviews` lists the authenticated workspace's V3 videos. The detail page links an existing video to its review sessions and retained results. Queued, running or held runs cannot start a review.

An authenticated reviewer can:

1. Play the protected saved MP4 with native controls, select the protected caption track, and download the same saved video, captions and technical evidence. Scene notes expose the saved storyboard purpose. Playing, seeking or reaching the end creates no observation and starts no review automatically.
2. Explicitly start a session for the exact completed export. The service binds the account, workspace, run, execution revision, rubric, measured artifacts and hashes. Starting a session makes no claim that the reviewer watched anything.
3. Record an observation after choosing whole-video viewing, a timed excerpt, full sound playback or full caption comparison. Every observation requires the reviewer's own visible note and explicit personal viewing declaration. Excerpts use the product's integer 30 fps timebase and bounded start/end frames. Caption comparison is unavailable when the server says captions are not applicable or complete. A jump control seeks to the saved time and focuses the player without starting playback.
4. Rate each applicable quality dimension separately. No passing result, score or observation selection is prefilled. Each rated dimension requires a result and a reason. Pass/fail results also require a score and explicitly selected saved observations. A pass requires 4 or 5, a linked whole-video observation, and full sound/caption observations where the rubric requires them. A high-score failure requires an explicitly selected critical defect. Inconclusive results remain unscored. The server supplies applicability; a genuinely inapplicable dimension is recorded as not required, without inventing a human rating.
5. Review a summary, then explicitly declare that these are their own ratings before saving permanently. The native confirmation dialog supports Escape and “Keep editing”; both return focus without sending a request. The saved decision becomes read-only. Starting another session retains the earlier record.

The interface distinguishes **technical checks**, **creative review**, **factual support**, current export binding, and production release. A technical pass is not displayed as creative acceptance. Factual pass is unavailable while trusted source context is missing. Synthetic offline media and production-promotion holds remain visible regardless of scores. A stale record retains its recorded result but does not establish a current result or substitute a newer export in the old session's player.

The owner account may be shared. The UI explicitly states that its declarations neither independently identify a distinct person nor prove playback occurred. The tests' declarations are labelled software fixtures and make no claim of real human review.

## Authentication and scope

Scope is resolved by existing server authentication and the active-workspace cookie **before** any supplied review pin is considered. The server embeds the authenticated account/workspace and transport scope into escaped HTML metadata. Workspace display names are HTML-escaped; notes and review data are rendered with text nodes, never untrusted HTML.

Every review JSON request supplies both the existing `X-Cutline-Workspace` and the new `X-Cutline-Review-Scope` (`account_id/workspace_id`). The second pin includes account identity even in private mode, whose legacy transport pin only contains workspace identity. Native video, caption, download and review-session links supply corresponding `workspace_scope` and `review_scope` query pins. Pins only **compare** against the server-selected scope; they cannot select a workspace or authorize another account. A supplied wrong, blank or repeated pin fails with `WORKSPACE_CHANGED` before the V3 API reads or writes that scope.

Successful V3 responses include both scope headers. The client checks them and checks review-session binding identity before using results. Existing clients may omit the optional read pin; review UI requests always include it. Existing authenticated V3 POST scope, JSON intent, Origin and release-lock protections remain in force. Review pages and successful V3 JSON/media responses use `Cache-Control: private, no-store`, alongside the existing CSP, no-referrer and nosniff protections. No inline script is added to the page.

On an observed authentication/scope mismatch, the page aborts pending reads, ignores stale completions, hides account-scoped content, pauses the player, removes its source and caption tracks, and invokes `load()` to discard its current media selection. Focus/visibility checks use the same scoped authenticated API. A failed state refresh unloads media and holds new edits until a successful refresh. A background old response cannot repopulate a page after a scope mismatch or navigation.

## Notes, ambiguous writes and immutable retries

Unfinished notes and exact pending requests are retained in **session storage, keyed by full account/workspace/run identity**. They survive a reload of the same tab. They are not a durable cross-device draft service; closing the tab or clearing browser storage can remove them. Durable submitted observations and decisions remain on the server.

Before any mutation, the client saves the complete JSON body and original request identifier. Once a save is pending, new mutations are held. A network error, malformed response or actual release-fence refusal retains both notes and the exact body. There is no automatic POST on refresh, reload, focus, workspace switch or media event. “Retry the same save” sends the retained body, not a reconstruction from changed fields. The server's existing immutable replay contract determines whether it is the same request.

Even when a refresh finds a matching request ID in saved review history, it does not silently discard an ambiguous pending body. An explicit identical replay resolves that save. This avoids treating an identifier alone as proof of matching content. Observation and rating declarations are never restored as checked boxes in an editable form; a pending body already contains the declaration made when its original save was requested and is retried only by an explicit action.

If session storage fails before sending, the mutation is held and visible input remains. If persistence fails after a server acknowledgement, further mutations are held; the older retained request may still be retried from a later reload. A held/expired session's local notes are readable in **Notes retained in this tab**. Starting a new session requires new observations/declarations and does not copy those old approvals.

An unresolved save is intentionally not silently discarded or rewritten. If its session remains held or expired, the original tab retains it; the page offers a separate-tab link to inspect durable history before explicitly starting another review. This is not automatic reconciliation or automatic resubmission. Cross-device draft recovery, a shared draft service and administrative reconciliation of a permanently unavailable review history remain outside this increment.

## Acceptance and evidence map

| Criterion | Implementation and evidence | Limit |
| --- | --- | --- |
| Reachable authenticated review flow | Gated Runs link, list/detail routes; actual WSGI authentication, flags, escaping and private-cache tests | Not enabled on a deployed host |
| Exact saved media and protected captions/evidence | Current exported asset IDs, scoped native sources and protected links; actual MP4/VTT/evidence GET/HEAD/Range tests | Browser decoding, caption rendering and playback controls need visual acceptance |
| Explicit human observations and ratings | Real ReviewService calls, per-dimension reasons/evidence, manual declarations; DOM input/keyboard tests | Test declarations are synthetic software evidence, not human viewing |
| Immutable saved review and history | Service result/read-only display; real saved records and explicit replay tests | Review service schema compatibility remains a separate host gate |
| Ambiguous-save recovery | Lost observation acknowledgement and lost submitted-review acknowledgement are injected **after actual service commits**; exact bodies replay once with one retained record | Session storage is tab-local; permanent history problems remain held |
| Operational refusal | Actual server admission/release lock rejects a save; notes/request survive and exact replay succeeds after the local fence is released | No deployed operational acceptance is claimed |
| Account/workspace/navigation isolation | Server comparison-only pins, client binding checks, scope-switch with a delayed old response, native-media unload | Actual authenticated browser tab-switch testing remains unverified |
| Expiry and recoverable failure | Real service clock expiry, new session with blank declarations, visible retained notes; failed refresh/storage handling | No silent transfer of old evidence to a new session |
| Honest status and release limits | Separate technical/creative/factual results; synthetic/source/production holds; no generation/release controls | #92 cannot be closed as production-qualified from these tests alone |

`tests/test_v3_review_ui.py` generates actual local narrated/silent fixtures using the established media harness. It denies socket creation. `tests/review-ui.cjs` runs the real frontend in the repository's DOM-test style and sends API requests over standard-input/output pipes to the real WSGI application. It does not initialize a browser, reuse a user session, start a local web server or simulate a successful API save. The DOM, native dialog rendering and video decoding are test doubles; the persisted service records and media files are real temporary test data.

The meaningful focused command is:

```sh
python -m unittest test_v3_review_ui test_v3_routes test_v3_review_service test_v3_quality_report -v
```

Use `PYTHONPATH=tests` with project dependencies installed. CI's normal unittest discovery includes these tests, and the syntax gate also checks `web/review.js`. Actual browser layout, assistive-technology behavior, native media playback and visual acceptance are **unverified**. No alternate access route was attempted after the earlier browser/local-connection denial. Independent source review, current CI, authorized staging validation, provider-output human review and the user's production verification remain distinct gates.
