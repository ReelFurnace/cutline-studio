# Saved local preview: which planning rules admit it?

For a **new** request to `POST /api/v3/runs`, a saved generic V3 local preview
must still match the service-owned registry recorded when the preview was made.
The manifest must also validate under the current local resource and capability
profile and produce its original draft digest. This digest includes the
effective limits, output rate and billing increments for the selected profiles;
matching a profile name alone is insufficient.

If the policy changed, the API returns `409 PLAN_POLICY_CHANGED` before asking
the shared queue for capacity. Review a new local preview instead. A previously
admitted exact request still returns its original run ID, including after a
registry change; this does not reopen an old run for a new purchase. Historical
documents, registry pins and reservations are not rewritten.

This narrows [#71](https://github.com/ReelFurnace/cutline-studio/issues/71) for
generic **offline** admission only. Director and timing decisions keep their own
existing contracts. A valid synthetic plan, a video-output estimate, or a
matching digest is not a complete paid quote, a spending approval, an account
qualification or authorization to dispatch. Whole-plan pricing and its
per-purchase safeguards remain tracked in
[#77](https://github.com/ReelFurnace/cutline-studio/issues/77).
