# Saved-run compatibility (#72)

Keep the original execution namespace. Opening an archive is not an upgrade,
new generation, quote authorization or permission to use a current key.

| Saved record | Display / local export | What may execute |
| --- | --- | --- |
| Completed positional legacy (`runs` table) | Original scoped MP4, VTT and any already generated captioned copy. Storyboard is an allowlisted projection; the source prompt, model and key are not sent to the browser. | Approve or prepare a captioned derivative using the existing local export. Neither action authorizes generation. |
| Supported four-beat historical edit, original complete stage receipts | The legacy GET adds `api_version=cutline.api.legacy.v1`, `execution_schema=cutline.execution.positional.v1` and the existing persisted run UUID as `execution_revision_id`. This ID identifies the original execution, not a hash of its mutable progress. | Existing pin, cap and eligibility rules apply. Accepted polling and local rebuilding do not authorize a new purchase; replacement still requires the current quote, explicit confirmation and matching previous exposure. |
| Historical compact positional item with original model, seconds and ceiling but no edit | Existing output remains downloadable if already completed. The missing original edit is not fabricated. | Only a scoped, unambiguous already-accepted operation that matches the original shot, model and ceiling may be polled, with its actual original credential (including verified fingerprint pins). No script, narration, submission, download, render or replacement; retain receipt and exposure. Restore a complete compatible edit to go further. |
| No saved edit yet | Legacy display, no guessed shot plan. | New runs can plan normally. A missing edit **after** a shot was dispatched or purchased is a recovery hold, not permission to plan again. Unknown shapes/fields, uncertain work or absent original key remain held. |
| Supported V3 manifest and worker | `cutline.api.v3`, `cutline.execution.v1`, persisted execution revision ID and digest. Scene, shot and audio IDs are named; do not cast a V3 run into legacy slots. | The worker uses the scoped, identity-verified immutable graph for both recovery and claim, before changing an attempt. Accepted/reconciliation and existing local handlers retain their own gates. |
| Unsupported V3 revision | The scoped API returns an explicit versioned compatibility error for a verified unsupported revision. Unknown/corrupt identities do not establish a trusted future document. | No mutation of verified future nodes, attempts, receipt, run or spending even during restart. Do not downgrade; restore a compatible reader. |

Legacy action requests: echo `action_version=cutline.saved-action.v1` from eligibility;
for replacement also echo `quote_version=cutline.replacement-quote.v1` and the
original quote ID. Old clients may omit both. A present null, future version,
mismatched pair, unknown action field or duplicate field does not authorize
anything. Failures expose an actionable message; contract failures carry
`error_version=cutline.saved-action-error.v1`. The legacy success response shape
is unchanged. Reading an archive does not rewrite historical rows to add IDs;
V3 records already persist their explicit revision and scope.

## Reproducible offline evidence

* `tests/test_saved_run_versions.py`: populate a disposable store through the pinned
  7d4911 legacy Store, read a saved run, upgrade the reader, and fetch actual WSGI
  downloads. Compare paid file SHA-256s, storyboard, retained steps and ledger;
  inspect the real approve/caption routes with old, current and unsupported payloads.
  Other fixtures use one fake, original compact receipt, and compare preserved
  rows across unsupported V3 worker recovery and claim.
* `tests/test_run_actions.py`, `test_provider_settings.py`, `test_caption_export.py`:
  original pin and account isolation, uncertain work, confirmation, real local caption
  export and existing output. `tests/test_v3_api.py` and `test_v3_routes.py`:
  scoped artifact denial, round-trip, named graphs and explicit version refusals.
* `tests/fixtures/native_predecessor_b7dcab67/README.md`: exact historical
  inventories and their separate evidence. No ARM64 deployment, release startup
  or rollback rehearsal is implied. These are separate #76/#146 gates.
* A live canary, paid result, factual/creative assessment and production
  qualification are not part of this evidence. #66 owns broader recovery UX.
