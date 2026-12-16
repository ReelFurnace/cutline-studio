"""Concrete request prices. No model, HTTP body or caller-provided price is authority."""
from dataclasses import dataclass
from types import MappingProxyType

from cutline.db import Conflict
from .costing import BudgetLedger, Charge, Tariff
from .motion_capabilities import (
    MODEL as OMNI_MODEL, PURCHASED_UNIT, REVISION as MOTION_REVISION, TEXT_OUTPUT_MICROUSD_PER_MILLION,
    VIDEO_INPUT_MICROUSD_PER_MILLION, VIDEO_OUTPUT_MICROUSD_PER_MILLION, offline_rejection, source_seconds,
)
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
    "video": (_per_million(OMNI_MODEL, "input", VIDEO_INPUT_MICROUSD_PER_MILLION),
              _per_million(OMNI_MODEL, "video", VIDEO_OUTPUT_MICROUSD_PER_MILLION)),
    "video_text": _per_million(OMNI_MODEL, "text", TEXT_OUTPUT_MICROUSD_PER_MILLION),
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
    seconds = source_seconds(generation["duration_frames"])
    error = offline_rejection(mode=generation["mode"], duration_seconds=seconds,
                              width=generation["width"], height=generation["height"],
                              references=len(generation["reference_asset_ids"]))
    if error is not None:
        raise Conflict("This motion request has no supported concrete price.")
    return seconds  # generation duration, never the edited placement


def _exposure(cx, scope, run_id):
    settled, unresolved, authorized = cx.execute(
        "SELECT coalesce(sum(CASE WHEN disposition='exposure' THEN ceiling ELSE 0 END),0),"
        "coalesce(sum(CASE WHEN disposition='reserved' THEN ceiling ELSE 0 END),0),"
        "coalesce(sum(authorized_cents),0) FROM v3_spend_reservations WHERE scope=? AND run_id=?",
        (scope, run_id)).fetchone()
    return {"settled_cents": settled, "unresolved_cents": unresolved,
            "historical_authorizations_cents": authorized}


def bound_edit_projection(service, plan_id):
    """A verified all-source edit has no *additional* purchases.

    Read the real TimingService record: never authorize an edit from a submitted
    source list or assume all past charges were free. Re-probe original sources
    and recompile first, then recheck parent and inventories in the ledger read.
    """
    from .timing_revisions import TimingError

    value = service.get(plan_id)
    if not value["current_binding"]:
        raise TimingError(409, "COST_BINDING_HELD",
                          "The saved timing sources are not current. Restore them before checking cost.")
    parent = value["parent"]
    rid = parent["run_id"]
    scope = f"{service.scope.account_id}/{service.scope.workspace_id}"
    with service._tx() as cx:
        row, doc = service._record(cx, plan_id)
        revision, assets = service._parent(cx, rid, parent["execution_digest"])
        service.store._verified_graph_rows(cx, rid)
        purchases = [n for n in doc["execution"]["nodes"] if n["kind"] in ("audio", "video")]
        if (row["document_sha256"] != value["proposal_digest"]
                or revision.revision_id != parent["execution_revision_id"]
                or service._inventory(assets) != doc["sources"]
                or not purchases or {n["asset_id"] for n in purchases} != set(assets)
                or any(n["request"].get("source_revision_id") != assets[n["asset_id"]].revision_id
                       for n in purchases)):
            raise TimingError(409, "COST_BINDING_HELD", "The original source binding changed. Recheck this edit.")
        history = _exposure(cx, scope, rid)
        held = service.store._plan_barrier(cx, rid) is not None
        # The first media probe can be separated from this ledger snapshot
        # by a restore or file replacement. Re-bind the original bytes, not
        # just their unchanged database hashes, before quoting zero additions.
        try:
            for asset in {a.revision_id: a for a in assets.values()}.values():
                service.assets.path(asset, verify=True)
        except (Conflict, OSError):
            raise TimingError(409, "COST_BINDING_HELD", "An original source changed. Restore it before checking cost.") from None
    return {"schema_version": "cutline.bound-edit-cost.v1", "mode": "offline",
            "plan_id": plan_id, "proposal_digest": value["proposal_digest"],
            "parent_run_id": rid, "parent_revision_id": revision.revision_id,
            "reused_sources": len(purchases), "parent_exposure": history,
            "exposure_scope": "selected_parent_run_only",
            "parent_requote_required": held, "new_provider_requests": 0,
            "incremental_provider_cents": 0, "local_resource_cost": "not_metered",
            "is_paid_quote": False, "provider_dispatch_authorized": False}


def documented_projection(graph, run_id):
    """Authenticated display data only. No reservations, secrets, prompts or receipts."""
    scope = f"{graph.scope.account_id}/{graph.scope.workspace_id}"
    with graph.tx(False) as cx:
        revision = graph._read_revision(cx, run_id)
        graph._verified_graph_rows(cx, run_id)
        history = _exposure(cx, scope, run_id)
        held = graph._plan_barrier(cx, run_id) is not None
        if BudgetLedger._has_plan(cx, run_id):
            # The optional simulator must see exactly the aggregate's snapshot.
            # No writer, admission lock or transport belongs on this path.
            from .spending_preview import fixture_holds
            cx.execute("PRAGMA query_only=ON")
            history["fixture_holds"] = fixture_holds(graph, cx, run_id, history["unresolved_cents"])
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
            "motion_contract_revision": MOTION_REVISION, "purchase_unit": PURCHASED_UNIT,
            "minimum_frames": revision.manifest["duration_policy"]["minimum_frames"],
            "lower_bound_microusd": subtotal if "unsupported_motion_or_reuse" not in missing else None,
            "estimated_microusd": None, "maximum_microusd": None,
            "missing": sorted(missing), **history, "requote_required": held,
            "provider_dispatch_authorized": False}
