"""Concrete request prices. No model, HTTP body or caller-provided price is authority."""
from dataclasses import dataclass
from types import MappingProxyType

from cutline.db import Conflict
from .costing import Charge, Tariff, _integer
from .provider_adapters import AdapterError, ProviderIdentity, prepare_omni_request, pricing_inputs


# The documented rates are a dated calculation fixture, NOT a complete price book.
# docs/v3/provider-capabilities-2026-12-09.json: pricing (Standard, USD/M tokens).
# For the Dec/Jan boundary do not infer an account timezone. Never dispatch on
# these numbers: minima, invoice rounding and other necessary bounds are unknown.
DOCUMENT = "gemini-standard:2026-12-09"


def _per_million(model, lane, usd_micros):
    return Tariff(model + ":" + lane, DOCUMENT, "token", usd_micros, 1_000_000,
                  evidence_ref="gemini:pricing:2026-12-09")


DOCUMENTED = MappingProxyType({
    "text": (_per_million("gemini-3.8-flash", "input", 750_000),
             _per_million("gemini-3.8-flash", "output-thinking", 3_750_000)),
    "speech": (_per_million("gemini-3.8-flash-tts", "input", 500_000),
               _per_million("gemini-3.8-flash-tts", "audio", 9_000_000)),
    "video": (_per_million("gemini-omni-1.2-flash", "input", 1_500_000),
              _per_million("gemini-omni-1.2-flash", "video", 12_000_000)),
    "video_text": _per_million("gemini-omni-1.2-flash", "text", 9_000_000),
})
# Each pair is input and output, respectively. Reference generation and
# conditioning input are distinct purchases; neither is inferred as free.
_LANES = {
    "text": ("planning", "planning"),
    "speech": ("narration", "narration"),
    "video": ("video_inputs", "video"),
    "reference": ("references", "references"),
    "critic": ("quality_review", "quality_review"),
}


@dataclass(frozen=True)
class Units:
    minimum: int
    expected: int | None
    maximum: int | None

    @classmethod
    def exact(cls, n):
        return cls(n, n, n)


def request_charges(kind, rates, inputs, outputs, *, conditioning=None, text_output=None):
    """Return separately rounded components. Missing prices/bounds hold the quote.

    Quantities must use the pinned tariff's unit. Optional ancillary lanes use
    (tariff, Units); only omit a lane when it is absent from the actual request.
    """
    if kind not in _LANES or (kind != "video" and (conditioning or text_output)):
        raise Conflict("Unsupported request billing shape.")
    in_lane, out_lane = _LANES[kind]
    components = [("input", in_lane, rates[0], inputs), ("output", out_lane, rates[1], outputs)]
    if conditioning is not None:
        components.append(("conditioning", "video_inputs", *conditioning))
    if text_output is not None:
        components.append(("text_output", "video", *text_output))
    return tuple(Charge(name, category, price, units.minimum, units.expected, units.maximum)
                 for name, category, price, units in components)


def purchased_seconds(node):
    request = node.request
    if request.get("source_revision_id"):
        raise Conflict("Bound footage requires verified reuse evidence before pricing.")
    generation = request["shot"]["generation"]
    frames = _integer(generation["duration_frames"], "purchased video frames", minimum=90, maximum=450)
    if ((generation["width"], generation["height"]) != (720, 1280)
            or generation["mode"] != "text_to_video" or generation["reference_asset_ids"]
            or frames % 30):
        raise Conflict("This motion request has no supported concrete price.")
    return frames // 30  # generation duration, never the edited placement


def documented_projection(graph, run_id):
    """Authenticated display data only. No reservations, secrets, prompts or receipts."""
    scope = f"{graph.scope.account_id}/{graph.scope.workspace_id}"
    with graph.tx(False) as cx:
        revision = graph._read_revision(cx, run_id)
        graph._verified_graph_rows(cx, run_id)
        settled, unresolved, authorized = cx.execute(
            "SELECT coalesce(sum(CASE WHEN disposition='exposure' THEN ceiling ELSE 0 END),0),"
            "coalesce(sum(CASE WHEN disposition='reserved' THEN ceiling ELSE 0 END),0),"
            "coalesce(sum(authorized_cents),0) FROM v3_spend_reservations WHERE scope=? AND run_id=?",
            (scope, run_id)).fetchone()
        held = graph._plan_barrier(cx, run_id) is not None
    shots = []
    missing = {"input_token_bounds", "invoice_terms", "failed_or_cancelled_jobs", "polling",
               "video_text_output_bounds"}
    for node in revision.nodes:
        if node.kind == "audio":
            missing.add("speech_output_bounds")
        if node.kind != "video":
            continue
        try:
            seconds = purchased_seconds(node)
            shot = node.request["shot"]
            generation = shot["generation"]
            identity = ProviderIdentity(graph.scope, run_id, revision.revision_id, node.node_id,
                                        "projection-only", "unbound", "unbound")
            request = prepare_omni_request(
                {"mode": generation["mode"], "prompt": shot["prompt"], "duration_seconds": seconds,
                 "width": generation["width"], "height": generation["height"]}, identity=identity)
            info = pricing_inputs(request)
        except (Conflict, AdapterError):
            missing.add("unsupported_motion_or_reuse")
            continue
        shots.append({"node_id": node.node_id, "purchased_seconds": seconds,
                      "output_microusd": info["known_video_output_microusd"]})
    subtotal = sum(s["output_microusd"] for s in shots)
    return {"schema_version": "cutline.cost-projection.v1", "registry_revision": DOCUMENT,
            "run_id": run_id, "revision_id": revision.revision_id, "mode": "offline",
            "basis": "dated_720p_video_output_only", "shots": shots,
            "minimum_frames": revision.manifest["duration_policy"]["minimum_frames"],
            "lower_bound_microusd": subtotal if "unsupported_motion_or_reuse" not in missing else None,
            "estimated_microusd": None, "maximum_microusd": None,
            "missing": sorted(missing), "settled_cents": settled, "unresolved_cents": unresolved,
            "historical_authorizations_cents": authorized, "requote_required": held,
            "provider_dispatch_authorized": False}
