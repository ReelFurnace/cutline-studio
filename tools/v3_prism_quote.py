"""Read-only Standard text scenarios for the sourced science_prism_30 POST.

python -B -m tools.v3_prism_quote
Neither public schedule is an account tariff, an approval or a dispatch cap.
"""
from dataclasses import replace
import time

from cutline.db import Conflict
from cutline.v3.costing import DIRECTOR_NAMESPACE, Charge, Quote, canonical
from cutline.v3.director import ModelRequest
from cutline.v3.director_journal import DirectorJournal
from cutline.v3.execution import digest_json
from cutline.v3.provider_adapters import INTERACTIONS, TransportRequest
from cutline.v3.provider_http import request_fingerprint
from cutline.v3.request_prices import DOCUMENTED, Units, request_charges
from tools import v3_prism_projection as prism
from tools.v3_prism_admission import BODY, WIRE, _wire


# Snapshot of Standard USD / million tokens (not Batch, Flex or Priority).
# Show both schedules. Do not pick a billing timezone from the host clock.
_DECEMBER = DOCUMENTED["text"]
_JANUARY = tuple(replace(t, revision="gemini-standard:from:2027-01-01", price_microusd=rate)
                 for t, rate in zip(_DECEMBER, (1_500_000, 7_500_000), strict=True))
_PERIODS = (("through:2026-12-31", _DECEMBER), ("from:2027-01-01", _JANUARY))
_EXCLUDED = (
    ("narration", "No speech generation."),
    ("references", "No reference purchase."),
    ("video", "No motion generation."),
    ("video_inputs", "No media inputs."),
    ("quality_review", "No critic call."),
    ("retry_headroom", "No retry, correction or follow-up."),
    ("rendering", "No rendering."),
    ("storage", "No requested storage or explicit cache creation."),
    ("export", "No export or publication."),
)
# This line makes *all* invoice totals unknown, even if a caller supplies a
# large budget. None is not a free tariff or evidence of no ancillary charges.
_UNPRICED = Charge("unverified-account-terms", "planning", None, None, None, None)


def _components():
    for period, rates in _PERIODS:
        # The whole input window is a conservative token scenario, not a count.
        # Generated text and thinking use one shared allowance, not two.
        charges = request_charges("text", rates, Units(0, None, 1_048_576),
                                  Units(0, None, prism.OUTPUT_LIMIT))
        yield period, (*charges, _UNPRICED)


def review(journal, job_id, request):
    """Two incomplete quotes bound to the existing #213/#215 request identity.

    No Settings lookup: the supplied project and credential version identify
    a projection, not proof that the key belongs to an eligible account.
    """
    if type(journal) is not DirectorJournal or type(request) is not TransportRequest:
        raise Conflict("A saved Director intent and reviewed POST are required.")
    scope = journal.store.scope
    fingerprint = request_fingerprint(request, scope)
    view = journal.view(job_id, include_evidence=True)
    if (view["scope"] != scope.to_dict() or view["state"] != "valid_draft"
            or view["response_source"] != "offline_import" or view["response_provenance"] != "caller_supplied"
            or view["provider_dispatch_authorized"] is not False or len(view["attempts"]) != 1):
        raise Conflict("Only the held single-attempt Director example is covered.")
    saved = view["attempts"][0]
    body = _wire(ModelRequest(**saved["intent"]["request"]))
    if (saved["intent_sha256"] != digest_json(saved["intent"])
            or (request.method, request.url, request.headers) != ("POST", INTERACTIONS, prism.HEADERS)
            or request.maximum_bytes > 524_288 or request.body_json != body.decode("utf-8")):
        raise Conflict("The saved intent and exact reviewed prism POST must match.")
    now = int(time.time())
    # A five-minute local comparison window, never a tariff validity promise.
    return tuple(Quote(f"{scope.account_id}/{scope.workspace_id}", DIRECTOR_NAMESPACE + job_id,
                       saved["intent_sha256"], fingerprint, "public-standard:" + period,
                       charges, _EXCLUDED, now, now + 300) for period, charges in _components())


def preview():
    """Rebuild the wire from the supplied control; do not open an account."""
    model_request, _ = prism.evaluate(prism.canonical(prism.prism()[1]))
    body = _wire(model_request)
    scenarios = []
    for period, (inputs, combined, _) in _components():
        in_cost = inputs.tariff.amount(inputs.maximum_quantity)
        out_cost = combined.tariff.amount(combined.maximum_quantity)
        scenarios.append({
            "publication_window": period,
            "input_microusd_per_million": inputs.tariff.price_microusd,
            "output_including_thinking_microusd_per_million": combined.tariff.price_microusd,
            "input_tokens_upper": inputs.maximum_quantity,
            "output_and_thinking_tokens_upper": combined.maximum_quantity,
            "input_microusd": in_cost, "output_including_thinking_microusd": out_cost,
            "conditional_token_subtotal_microusd": in_cost + out_cost,
        })
    return {
        "schema": "cutline.prism.standard-review.v1", "case": "science_prism_30",
        "model": prism.MODEL, "tier": "standard", "body_bytes": len(body),
        "body_sha256": BODY, "projection_sha256": WIRE, "request_count_limit": 1,
        "basis": "published_uncached_text_only", "scenarios": scenarios,
        "outside_this_request": dict(_EXCLUDED),
        "unverified": ["project_key_eligibility_and_quota", "account_rates_and_cutover",
                       "billed_input_coverage", "minimums_rounding_and_ancillary_charges",
                       "currency_and_tax", "available_run_and_account_budget", "exact_owner_consent"],
        "estimated_cents": None, "invoice_ceiling_cents": None, "available_budget_cents": None,
        "provider_hard_cap_cents": None, "authorized_cents": None, "settled_cents": None,
        "dispatch_authorized": False, "provider_requests": 0,
    }


if __name__ == "__main__":
    print(canonical(preview()))
