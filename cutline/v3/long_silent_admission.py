"""Normal private V3 plan admission for a version-pinned local render profile."""
import time
import uuid

from ..db import Conflict
from .api import APIError, API_VERSION, _PLAN, _REQUEST, fields, read_json
from .execution import canonical
from .long_silent_execution import LONG_SILENT_COMPILER, PROFILE, compile_long_silent
from .speech_execution import read_supported_revision

PLAN_PIN = "cutline.private-long-silent-plan.v1"


def describe():
    return {"profile": PROFILE, "minimum_frames": 1801, "maximum_profile_frames": 1830, "fps": 30,
            "required_shots": 5, "mode": "synthetic_offline", "full_silence": True, "minimum_only": True,
            "provider_dispatch_authorized": False}


def preview(api, data):
    if not api.long_silent_enabled:
        raise APIError(409, "LONG_SILENT_WORKER_UNAVAILABLE", "The compatible private offline long-render worker is not enabled.")
    fields(data, {"api_version", "mode", "manifest"})
    result = compile_long_silent(data["manifest"], scope=api.scope)
    if not result.valid:
        raise APIError(422, "LONG_SILENT_PROFILE", "This draft is outside the bounded private long-render profile.",
                       details=[issue.to_dict() for issue in result.issues])
    revision = result.revision
    plan, now = "plan_" + uuid.uuid4().hex, int(time.time())
    with api.store.tx() as cx:
        if cx.execute("SELECT count(*) FROM v3_api_plans WHERE scope=?", (api.scope_key,)).fetchone()[0] >= 256:
            raise APIError(429, "SAVED_PLAN_LIMIT", "This workspace reached its saved preview limit.")
        cx.execute("INSERT INTO v3_api_plans VALUES (?,?,?,?,?,?,?)", (plan, api.scope_key, PLAN_PIN, revision.digest,
                   canonical(revision.to_dict()), now, now + 900))
    return {"api_version": API_VERSION, "mode": "offline", "plan_id": plan, "digest": revision.digest,
            "revision_id": revision.revision_id, "expires_at": now + 900, "long_silent_render": describe(),
            "summary": {"duration_frames": revision.manifest["timeline"]["duration_frames"], "fps": 30,
                        "shots": len(revision.manifest["shots"])},
            "cost": {"provider_calls": 0, "provider_charge_cents": 0, "local_resource_cost": "not_metered",
                     "is_paid_quote": False}, "provider_dispatch_authorized": False, "production_qualified": False}


def candidate(api, data):
    if type(data) is not dict or type(data.get("plan_id")) is not str or not _PLAN.fullmatch(data["plan_id"]):
        return None
    with api.store.tx(False) as cx:
        return cx.execute("SELECT * FROM v3_api_plans WHERE id=? AND scope=? AND registry_revision=?",
                          (data["plan_id"], api.scope_key, PLAN_PIN)).fetchone()


def admit(api, data, saved):
    if not api.long_silent_enabled:
        raise APIError(409, "LONG_SILENT_WORKER_UNAVAILABLE", "The compatible private offline long-render worker is not enabled.")
    fields(data, {"api_version", "plan_id", "request_id", "confirmed_offline"})
    if data["confirmed_offline"] is not True:
        raise APIError(409, "OFFLINE_CONSENT", "Confirm the local synthetic run before queuing it.")
    if type(data["request_id"]) is not str or not _REQUEST.fullmatch(data["request_id"]):
        raise APIError(400, "REQUEST_ID", "Use the saved preview and a bounded submission identifier.")
    try:
        revision = read_supported_revision(read_json(saved["document"].encode()))
        if revision.compiler_version != LONG_SILENT_COMPILER or revision.scope != api.scope or revision.digest != saved["revision_digest"]:
            raise ValueError()
    except (APIError, TypeError, ValueError, KeyError):
        raise APIError(409, "PLAN_INTEGRITY", "The private long-render plan is unavailable or incompatible.") from None
    previous = api.store.lookup_request(data["request_id"])
    if previous:
        if previous["request_digest"] != revision.digest:
            raise APIError(409, "SUBMISSION_CONFLICT", "This submission identifier belongs to a different plan.")
        return {"api_version": API_VERSION, "id": previous["id"], "replayed": True}
    if int(time.time()) >= saved["expires"]:
        raise APIError(409, "PLAN_EXPIRED", "Preview the offline long-render draft again.")
    if api.admission is None:
        raise APIError(503, "ADMISSION_UNAVAILABLE", "The shared queue authority is unavailable; no run was queued.")
    with api.admission(data["request_id"], revision.digest, new_run=True) as ticket:
        try:
            rid = api.store.create(revision, request_id=data["request_id"])
        except Conflict:
            raise APIError(409, "PLAN_INTEGRITY", "The reviewed run could not be admitted.") from None
        ticket.confirm(run_id=rid, active=True)
    return {"api_version": API_VERSION, "id": rid, "replayed": False}
