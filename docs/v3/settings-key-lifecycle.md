# Settings: provider key changes

The account default and workspace override are different objects. Settings uses one
operation controller for both, “Use account default,” and the provider model form that
shares their snapshot. The server remains authoritative. No provider call is needed
to edit a key; these actions do not change credentials pinned to existing runs.

| Transition | Rule |
| --- | --- |
| Enter or refresh | Enable controls only after scoped Settings and provider reads agree. One snapshot drives the effective source, masks, available actions and permissions. A refresh overlapping a write cannot replace its newer readback. |
| Save / inherit | Admit a single action from a verified view. Freeze its scope before sending, clear the accepted key input, and lock competing provider actions. A disabled form cannot submit or discard another draft. |
| Remove | Bind confirmation to the exact source control, verified scope and view generation. Cancel or Escape makes no request. A changed workspace or detached page disarms old consent. |
| Accepted write | After a positive acknowledgement, re-read Settings and provider state. Silently clear a previous outcome when its displayed assertion no longer holds. Present success only when authenticated scope and the expected configured/source/policy disposition agree. A masked key or configured flag cannot identify a particular secret during concurrent rotations. |
| Rejected vs unknown | A documented validation rejection is correctable. A lost or malformed receipt, or a server error after transmission, is an **unknown outcome**. Never dispatch the action again automatically. Keep the reason and read-only refresh button together; restore the logical origin after an owned keyboard refresh. Never take focus from another control. A positive receipt followed by missing, incompatible, or wrong-scope readback is **accepted, not verified**. |
| Navigation | Invalidate the old operation before showing another workspace. Clear workspace drafts, confirmation, and feedback; preserve account-level feedback only within one account. On page detach clear both drafts; a persisted restore must refresh permissions and state before editing. Old callbacks cannot control the new view. |
| Completion feedback | If Settings displaced focus, restore a surviving origin or the corresponding key field, with the visible result attached as its accessible description before focus. Preserve other descriptions and the accessible name. If the user moved on, stay put and use one passive live announcement. Remove only the temporary association on blur, editing or a new action. |

## Independent checks

- The offline fixture-backed JS tests exercise real Studio reads and writes, failed
  readback, superseded scope, hidden documents, refused focus and safe fallback.
- The native browser workflow uses disposable local workspaces and real keyboard
  actions. It checks all five key actions; reversed old/new read delivery; lost,
  malformed and rejected acknowledgements; unresolved A results after B displays;
  and draft/confirmation invalidation. A persisted DOM-event test exercises restore
  policy; it does not claim that a browser actually admitted this page to BFCache.
  At 320/390 px it also checks accessible names, descriptions, focus ownership,
  single writes and unchanged saved-run receipts, exposure and key pin.
- A DOM value, an accessibility tree or even a processed live event does **not**
  prove an announcement was audible. Use the [separate native Orca
  gate](qa66-speech-probe.md) on the exact candidate. Record its outcome separately
  from the general Verify workflow and any creative review of video narration.
