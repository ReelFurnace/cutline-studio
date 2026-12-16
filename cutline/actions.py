"""Per-run recovery decisions; current workspace settings are not credentials."""
import hashlib
import json

from . import saved_contract
from .db import Conflict, replacement_kind
from .provider_settings import ProviderSettingsError, load_for_run
from .providers import TEXT_CEILING, VOICE_CEILING


def revision(cx,rid):
    run=cx.execute("SELECT id,state,mode,cap,manifest,provider_key_version,provider_models,recovery_only FROM runs WHERE id=?",(rid,)).fetchone()
    steps=[dict(r) for r in cx.execute("SELECT name,state,provider,request_id,ceiling,artifact,reason FROM steps WHERE run_id=? ORDER BY ordinal,name",(rid,))]
    exposure=[dict(r) for r in cx.execute("SELECT step,ceiling,disposition,created FROM all_exposure WHERE run_id=? ORDER BY step,created,ceiling,disposition",(rid,))]
    body={"run":dict(run) if run else None,"steps":steps,"exposure":exposure}
    return hashlib.sha256(json.dumps(body,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()).hexdigest()


def original_pin(cx,run,*,allow_legacy):
    # Historical unpinned environment keys cannot establish who accepted work.
    if not run.get("provider_key_version") and not run.get("provider_models"):
        raise ProviderSettingsError("This run has no original Gemini credential pin.")
    return load_for_run(cx,run,allow_legacy=allow_legacy)


def decision(eligible,kind,code,message,**fields):
    return {"action_version":saved_contract.ACTION,"eligible":eligible,"kind":kind,"reason_code":code,"message":message,**fields}


def replacement_exposure(cx,run,candidate):
    completed={r[0] for r in cx.execute("SELECT name FROM steps WHERE run_id=? AND state='done'",(run["id"],))}
    try:
        manifest=json.loads(run["manifest"] or "[]")
        remaining=sum(s["ceiling"] for s in manifest if f"shot {s['beat']}" not in completed)
    except (TypeError,KeyError,ValueError):
        raise Conflict("The saved plan needs to be restored before replacing a step.") from None
    return max(candidate["ceiling"],remaining) if candidate["provider"]=="gemini_omni" else candidate["ceiling"]+remaining


def eligibility(store,rid,*,live_enabled,authenticated=True):
    unavailable=decision(False,"none","RUN_UNAVAILABLE","This saved run is unavailable in this workspace.")
    with store._budget_guard(),store.tx(False) as cx:
        row=cx.execute("SELECT * FROM runs WHERE id=?",(rid,)).fetchone()
        if row is None:
            return {"resume":unavailable,"replace":unavailable}
        run=dict(row)
        token=revision(cx,rid)
        def blocked(code,message,kind="none"):
            value=decision(False,kind,code,message,revision=token)
            return {"resume":value,"replace":{**value,"kind":"replacement"}}
        if not authenticated:
            return blocked("SIGN_IN_REQUIRED","Sign in to recover this saved run.")
        if run["mode"]!="live":
            return blocked("LEGACY_DEMO","This older demo cannot be resumed. Finished exports remain available.")
        if run["state"]!="hold":
            return blocked("NOT_HELD","Recovery actions are available when this run is on hold.")
        if store.retired_video(cx,rid):
            return blocked("RETIRED_PROVIDER","This provider is no longer supported. Saved outputs and prior exposure are retained.")
        steps=[dict(s) for s in cx.execute("SELECT * FROM steps WHERE run_id=? ORDER BY ordinal",(rid,))]
        states={s["state"] for s in steps}
        if states & {"uncertain","dispatching"}:
            return blocked("RECONCILIATION_REQUIRED","Gemini may already have accepted a request. Its original receipt and spending exposure must be reconciled before retrying.")
        shape, shots = saved_contract.contract(run["manifest"], live=True)
        if (shape == "unsupported" or (shape == "unplanned" and saved_contract.missing_paid_edit(cx,rid))
                or (shape == "compact" and not saved_contract.compact_receipt(cx,run,shots))):
            return blocked("UNSUPPORTED_SAVED_EXECUTION", saved_contract.UNSUPPORTED)
        accepted="accepted" in states
        expected={"script",*(f"narration {i}" for i in range(1,5)),*(f"shot {i}" for i in range(1,5))}
        done={s["name"] for s in steps if s["state"]=="done"}
        local=bool(run["manifest"]) and expected<=done
        missing=any(not s["artifact"] or not (store.root/rid/s["artifact"]).is_file()
                    for s in steps if s["provider"] and s["state"]=="done")
        if missing:
            return blocked("RESTORE_SAVED_OUTPUT","A purchased output is missing. Restore the saved file; recovery will not purchase it again.","local")
        kind="poll" if accepted else "local" if local else "continue"
        pin_ok=False
        try:
            original_pin(cx,run,allow_legacy=store.allow_legacy_key)
            pin_ok=True
        except ProviderSettingsError:
            pass
        if not pin_ok and not local:
            return blocked("ORIGINAL_PIN_UNAVAILABLE","The original Gemini credential for this run is unavailable. Restore that saved key version; a newly saved workspace key will not be substituted.",kind)
        resume=decision(False,kind,"REPLACEMENT_REQUIRED","This failed provider step needs a separate reviewed replacement quote.",revision=token)
        if "rejected" not in states:
            if kind=="continue" and not live_enabled:
                resume=decision(False,kind,"LIVE_PAUSED","New provider purchases are paused. Existing receipts and saved work are retained.",revision=token)
            else:
                estimate=0
                if kind=="continue":
                    unfinished=[s for s in steps if s["provider"] and s["state"]=="ready"]
                    estimate=unfinished[0]["ceiling"] if unfinished else TEXT_CEILING if "script" not in done else VOICE_CEILING
                try:
                    if estimate:
                        store.check_budget(cx,rid,run["cap"],estimate)
                except Conflict:
                    resume=decision(False,kind,"BUDGET_HELD","The next provider step exceeds available authorization or account budget. Earlier exposure remains accounted.",revision=token)
                else:
                    labels={"poll":"Check accepted request","local":"Rebuild saved export","continue":"Continue saved run"}
                    messages={"poll":"Checks the original accepted operation with its original credential. It stops before any new paid step.",
                              "local":"Reuses saved purchased outputs. No provider request will be submitted.",
                              "continue":"Reuses saved steps and may continue new provider purchases within the original authorization."}
                    resume=decision(True,kind,"ELIGIBLE",messages[kind],revision=token,label=labels[kind])
        replacement=decision(False,"replacement","NO_REPLACEMENT","No eligible failed step has a replacement quote.",revision=token)
        candidate=store.rejected_for_replacement(cx,rid)
        if accepted:
            replacement=decision(False,"replacement","ACCEPTED_OPERATION_PENDING","Check the saved accepted operation before requesting a replacement.",revision=token)
        elif candidate and not live_enabled:
            replacement=decision(False,"replacement","LIVE_PAUSED","New paid replacements are paused.",revision=token)
        elif candidate and not pin_ok:
            replacement=decision(False,"replacement","ORIGINAL_PIN_UNAVAILABLE","Restore the original credential before authorizing a paid replacement.",revision=token)
        elif candidate:
            try:
                store.check_budget(cx,rid,run["cap"],replacement_exposure(cx,run,candidate))
            except Conflict:
                replacement=decision(False,"replacement","BUDGET_HELD","The quoted replacement and remaining plan exceed available authorization or account budget.",revision=token)
            else:
                quote={"quote_version":saved_contract.QUOTE,"action_version":saved_contract.ACTION,"name":candidate["name"],"ceiling":candidate["ceiling"],"quote_id":token}
                if replacement_kind(candidate):
                    quote["kind"]=replacement_kind(candidate)
                replacement=decision(True,"replacement","CONFIRMATION_REQUIRED","A new provider purchase requires explicit confirmation of this exact saved-run quote.",revision=token,quote=quote)
        return {"resume":resume,"replace":replacement}


def require_action(store,rid,action,payload,*,live_enabled,authenticated=True):
    current=eligibility(store,rid,live_enabled=live_enabled,authenticated=authenticated)[action]
    if not current["eligible"]:
        raise Conflict(current["message"])
    token=payload.get("quote_id") if action=="replace" else payload.get("revision")
    if token!=current["revision"] or (action=="resume" and payload.get("intent")!=current["kind"]):
        raise Conflict("This saved-run action changed. Refresh it before confirming.")
    if action=="replace":
        quote=current["quote"]
        # Old clients omit the display name. An explicit field is a claim
        # about what was confirmed, never a hint to silently ignore.
        if (type(payload.get("ceiling")) is not int or payload["ceiling"]!=quote["ceiling"]
                or ("name" in payload and payload["name"]!=quote["name"])
                or ("kind" in payload)!=("kind" in quote) or payload.get("kind")!=quote.get("kind")):
            raise Conflict("This replacement quote changed. Refresh the run before confirming.")
    return current
