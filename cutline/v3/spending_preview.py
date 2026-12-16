"""Read-only inspection for #77's original rounded-v1 synthetic plan only.

Do not return raw audit records: even opaque receipt references, identifiers,
actors and explanations are private. A hypothetical adjustment is not evidence.
"""
from collections import Counter

from cutline.db import Conflict
from .costing import BudgetLedger, canonical
from .execution import canonical as request_json, digest_json
from .plan_admission import COMPARISON_FIXTURE, PlanAdmission
from .store import _RECEIPT


def _receipt(graph, cx, nodes, purchase, row):
    """Require agreement between immutable ledger history and the fixture worker."""
    state, ref = row["state"], row["receipt_ref"]
    events = cx.execute(
        "SELECT action,evidence_ref,before_json,after_json FROM v3_spend_events "
        "WHERE attempt_id=? ORDER BY id LIMIT 5", (purchase.attempt,)).fetchall()
    actions = [e["action"] for e in events]
    if (actions[:1] != ["reserve"] or len(events) > 4 or
            actions[1:] not in ([], ["dispatch"], ["dispatch", "uncertain"], ["dispatch", "accepted"],
                                ["dispatch", "uncertain", "accepted"])):
        raise Conflict("Unexpected spending history.")
    prior = "{}"
    for event in events:
        action = event["action"]
        expected = {"reserve": "prepared", "dispatch": "dispatching"}.get(action, action)
        after = canonical({**BudgetLedger._public(row), "state": expected})
        if (event["before_json"] != prior or event["after_json"] != after
                or event["evidence_ref"] != (ref if action == "accepted" else None)):
            raise Conflict("The spending history does not match the hold.")
        prior = after
    if prior != canonical(BudgetLedger._public(row)):
        raise Conflict("The spending state changed.")
    attempts = cx.execute(
        "SELECT id,revision_id,claim_token,request_digest,request_json,receipt,state FROM v3_attempts WHERE run_id=? "
        "AND node_id=? AND transport='synthetic_offline' LIMIT 2",
        (row["run_id"], purchase.node_id)).fetchall()
    markers = cx.execute("SELECT count(*) FROM v3_events WHERE run_id=? AND node_id=? "
                         "AND kind='fixture_dispatch'", (row["run_id"], purchase.node_id)).fetchone()[0]
    if markers != len(attempts):
        raise Conflict("The original dispatch history does not match.")
    node = next(n for n in nodes if n["node_id"] == purchase.node_id)
    if state == "prepared":
        if attempts or ref is not None or node["state"] in ("dispatching", "accepted", "uncertain", "done"):
            raise Conflict("A prepared hold has conflicting transport evidence.")
        return "prepared"
    if len(attempts) != 1:
        raise Conflict("The original dispatch cannot be identified.")
    attempt = attempts[0]
    materialized = graph._materialize(cx, row, node, nodes)
    if (attempt["revision_id"] != row["revision_id"] or attempt["claim_token"] != node["claim_token"]
            or attempt["request_json"] != request_json(materialized)
            or attempt["request_digest"] != digest_json(materialized)
            or (attempt["receipt"] is not None and attempt["receipt"] != ref)):
        raise Conflict("The receipt is not bound to this request.")
    if ((attempt["state"] == "completed" and node["state"] != "done")
            or (attempt["state"] != "completed" and node["state"] != attempt["state"])):
        raise Conflict("The saved receipt has conflicting execution states.")
    if state != "accepted":
        if ref is not None or attempt["state"] not in ("dispatching", "uncertain"):
            raise Conflict("There is conflicting evidence of acceptance.")
        return state
    if (ref == "fixture:" + attempt["id"] and attempt["receipt"] is None
            and attempt["state"] in ("dispatching", "uncertain", "completed")):
        return "local_marker"
    if (isinstance(ref, str) and _RECEIPT.fullmatch(ref) and attempt["receipt"] == ref
            and attempt["state"] in ("accepted", "completed")):
        return "operation_receipt"
    # This includes a crash between booking acceptance and saving the graph
    # receipt. Never poll, repair it, or infer a release from this read.
    raise Conflict("The original receipt cannot be verified.")


def fixture_holds(graph, cx, run_id, unresolved):
    """Forecast one hold at a time, never project account headroom or a refund."""
    try:
        plan = PlanAdmission(graph, COMPARISON_FIXTURE)
        offer, rows, nodes = plan._saved_cohort(cx, run_id)
        if cx.execute("SELECT count(*) FROM v3_events WHERE run_id=? AND kind='plan_reserved'",
                      (run_id,)).fetchone()[0] != 1:
            raise Conflict("The original plan is ambiguous.")
        counts = Counter()
        receipts = set()
        for purchase in offer.purchases:
            row = rows[purchase.attempt]
            if row["receipt_ref"] is not None:
                if row["receipt_ref"] in receipts:
                    raise Conflict("A receipt is shared by multiple requests.")
                receipts.add(row["receipt_ref"])
            if row["disposition"] == "exposure":
                # No projection on a resolved attempt. Do not replay settlements
                # or treat their original authorization as a remaining hold.
                latest = cx.execute("SELECT after_json FROM v3_spend_events WHERE attempt_id=? "
                                    "ORDER BY id DESC LIMIT 1", (purchase.attempt,)).fetchone()
                if (row["state"] not in ("settled", "corrected", "released") or not latest
                        or latest[0] != canonical(BudgetLedger._public(row))):
                    raise Conflict("The settlement snapshot cannot be verified.")
                continue
            if (row["version"] != 0 or row["billing_at"] is not None
                    or cx.execute("SELECT 1 FROM v3_spend_evidence WHERE attempt_id=? LIMIT 1",
                                  (purchase.attempt,)).fetchone()):
                raise Conflict("This hold has conflicting settlement evidence.")
            reason = _receipt(graph, cx, nodes, purchase, row)
            kind = "narration" if purchase.model == "fixture-speech" else "motion"
            counts[kind, reason, row["ceiling"]] += 1
        if sum(cents * count for (_, _, cents), count in counts.items()) != unresolved:
            raise Conflict("The reserved total cannot be verified.")
    except (Conflict, ValueError, TypeError, KeyError, RecursionError):
        # Preserve the existing cost read for unsupported pins and archives.
        # An unavailable preview is distinct from a verified empty list.
        return None
    return {"schema_version": "cutline.fixture-holds.v1", "basis": "synthetic_fixture_only",
            "read_only": True, "groups": [
                {"kind": kind, "reason": reason, "count": count, "each_cents": cents,
                 "run_held_after_one_resolved_cents": unresolved - cents}
                for (kind, reason, cents), count in counts.items()]}
