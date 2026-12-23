"use strict";
const $ = id => document.getElementById(id);
const names = { queued:"Queued",running:"Generating",hold:"Needs attention",review:"Ready to review",approved:"Approved",
  ready:"Ready",dispatching:"Submitting",accepted:"Accepted by provider",done:"Saved",uncertain:"Reconciliation needed",
  retryable:"Can retry",rejected:"Failed at provider" };
let liveEnabled = false, defaultsRequested = false, pageWorkspace = null, pageScope = null, accountConnected = false;
const current = /^\/runs\/([0-9a-f-]+)$/.exec(location.pathname)?.[1] || null;
let previewCaptions = false, captionExport = null, captionContractKey = "", latestSavedRun = null;
let preview = null, locked = false, polling = false, submission = null, lastRunView = null;
let latestRuns=[], lastCollectionView=new WeakMap();
let libraryRuns=[], libraryBefore=null, libraryLoading=false;
let storyboardView=null;
const controls = new Set();
const validId = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const submissionScope = () => {
  // Public signup changes the owner request scope, not the owner workspace.
  // Keep the deliberate owner-only compatibility alias, never a member alias.
  return pageScope==="owner/"+pageWorkspace ? pageWorkspace : pageScope;
};
const submissionKey = () => {
  const scope=submissionScope();
  return "cutline.pending-create.v1"+(scope&&scope!=="default" ? ":"+scope : "");
};
const CREATE_WIRE_FORMAT="create-live-json-v1";
const digestHex=/^[0-9a-f]{64}$/;
const storageHeld="This tab can’t safely remember the request. Check saved Runs before starting another Short.";
let recoveryAvailable = true, pendingRaw = null;
const suggestionScope = data => data.workspace_scope || data.active || data.workspace_id;
let suggestionReady=false, suggesting=false, suggestedBrief=null, loadedBrief=null, workspaceChanged=false;
let pendingSuggestion=null;
let createHandoffWorkspace=null, createHandoffBusy=false, createHandoffProbe=false;
async function probeCreateHandoff() {
  if (!$("create-brief-handoff") || !accountConnected || !pageScope || pageScope!==pageWorkspace
      || liveEnabled || workspaceChanged || createHandoffProbe
      || !document.querySelector?.('#private-plan-review-entry a[href="/director"]')) return;
  const handoff=window.CutlinePlanHandoff, scope=pageScope;
  if (!handoff?.available()) return;
  createHandoffProbe=true;
  try {
    await handoff.verify(scope);
    if (!workspaceChanged && !liveEnabled && pageScope===scope && accountConnected) createHandoffWorkspace=scope;
  } catch (_) { createHandoffWorkspace=null; }
  finally { createHandoffProbe=false; createHandoffControls(); }
}
function canCarryBrief() {
  return createHandoffWorkspace && pageWorkspace===createHandoffWorkspace && pageScope===pageWorkspace
    && accountConnected && !liveEnabled && !locked && !suggesting && !submission && recoveryAvailable && !workspaceChanged;
}
function createHandoffControls() {
  const panel=$("create-brief-handoff");
  if (!panel) return;
  const handoff=window.CutlinePlanHandoff;
  panel.hidden=!(createHandoffWorkspace && pageWorkspace===createHandoffWorkspace && accountConnected
    && !liveEnabled && !workspaceChanged);
  const button=$("create-brief-handoff-start");
  if (button) button.disabled=!canCarryBrief()||createHandoffBusy||!handoff?.available();
  if (!panel.hidden && !handoff?.available())
    $("create-brief-handoff-status").textContent="This browser can’t transfer a brief safely. Open Plan Review and paste it there.";
}
$("create-brief-handoff-start")?.addEventListener("click",async () => {
  const handoff=window.CutlinePlanHandoff, status=$("create-brief-handoff-status");
  if (!canCarryBrief() || createHandoffBusy || !handoff?.available()) return;
  const before=$("topic").value, scope=pageScope;
  if (before.trim().length<4) {
    status.textContent="Enter a creative brief first.";
    $("topic").focus(); return;
  }
  createHandoffBusy=true; createHandoffControls();
  status.textContent="Checking the private workspace…";
  try {
    const link=await handoff.stage(scope,before,()=>canCarryBrief() && pageScope===scope && $("topic").value===before);
    if (!canCarryBrief() || pageScope!==scope || $("topic").value!==before) return;
    location.assign(link);
  } catch (_) {
    status.textContent="The brief wasn’t transferred. Check the current workspace and brief, then try again.";
  } finally { createHandoffBusy=false; createHandoffControls(); }
});
function suggestionControls() {
  createHandoffControls();
  if (!$("suggest-topic")) return;
  const button=$("suggest-topic");
  const label=pendingSuggestion?"Check saved suggestion":"✦ Suggest a topic";
  if(button.textContent!==label) button.textContent=label;
  button.disabled=(!suggestionReady&&!pendingSuggestion)||suggesting||locked||!!submission||workspaceChanged;
  $("apply-suggestion").disabled=suggesting||locked||!!submission||workspaceChanged;
  $("topic").disabled=suggesting;
  $("topic").setAttribute("aria-busy",String(suggesting));
  $("queue").disabled=locked||suggesting||!liveEnabled||workspaceChanged;
}
function requireSuggestionScope(data, scope) {
  if (!workspaceChanged&&suggestionScope(data)===scope) return;
  workspaceChanged=true;
  pendingSuggestion=null;
  throw Error("The active workspace changed. Reload this page to continue.");
}
function setSuggestedBrief(draft) {
  $("topic").value=draft.description;
  $("suggest-status").textContent=draft.signal
    ? "Trend-based prompt added. You can edit it before creating a Short."
    : "Original workspace prompt added. You can edit it before creating a Short.";
  $("apply-suggestion").hidden=true;
  $("suggest-preview").hidden=true;
}
function finishSuggestion(focusBefore, target) {
  suggesting=false;
  suggestionControls();
  // Disabling the active control may drop focus onto the document. Don't steal
  // it back if the user has already navigated elsewhere during the request.
  const active=document.activeElement;
  if (active===focusBefore||active===document.body||!active) target?.focus();
}
$("apply-suggestion")?.addEventListener("click",async () => {
  if (!suggestedBrief||locked||submission||suggesting||workspaceChanged) return;
  const before=$("topic").value, focusBefore=document.activeElement;
  let target=$("apply-suggestion");
  suggesting=true;
  suggestionControls();
  try {
    requireSuggestionScope(await req("/api/workspaces"),pageScope);
    if (!locked&&!submission&&!workspaceChanged&&$("topic").value===before) {
      setSuggestedBrief(suggestedBrief);
      target=$("topic");
    }
  } catch (err) {
    $("suggest-status").textContent=err.message||"Couldn’t apply the brief. Your text wasn’t changed.";
  } finally {
    finishSuggestion(focusBefore,target);
  }
});
$("suggest-topic")?.addEventListener("click",async () => {
  if (!pageWorkspace||(!suggestionReady&&!pendingSuggestion)||suggesting||locked||submission||workspaceChanged) return;
  const topic=$("topic"), focusBefore=document.activeElement;
  let target=$("suggest-topic");
  suggesting=true;
  suggestionControls();
  try {
    if (!pendingSuggestion) {
      const started=topic.value, scope=pageScope;
      suggestedBrief=null;
      $("apply-suggestion").hidden=true;
      $("suggest-evidence").hidden=true;
      $("suggest-preview").hidden=true;
      $("suggest-preview").textContent="";
      $("suggest-status").textContent="Writing a Short idea for this workspace…";
      let response;
      try { response=await req("/api/topic-suggestion",{confirmed:true}); }
      catch (err) {
        if (err.status) throw err;
        throw Error("The suggestion response was lost. Gemini may already have been called. Your brief wasn’t changed. Asking again can incur a separate charge. See Suggestion charges below.");
      }
      requireSuggestionScope(response,scope);
      if (!response.suggestion) {
        $("suggest-status").textContent="Gemini didn’t return a new usable idea. Your brief wasn’t changed.";
        return;
      }
      const draft=response.suggestion;
      let source;
      if (draft.source!==null || draft.signal!==null) {
        source=new URL(draft.source);
        if (!draft.signal||source.origin!=="https://trends.google.com"||source.pathname!=="/trending")
          throw Error("The trend source could not be verified.");
      }
      pendingSuggestion={draft,source,started,scope};
    }
    $("suggest-status").textContent="Checking that the suggestion belongs to this workspace…";
    const {draft,source,started,scope}=pendingSuggestion;
    requireSuggestionScope(await req("/api/workspaces"),scope);
    pendingSuggestion=null;
    if (locked||submission) {
      $("suggest-status").textContent="The draft was not applied while a Short submission was in progress.";
      return;
    }
    suggestedBrief=draft;
    if (source) {
      $("suggest-source").href=source.href;
      $("suggest-signal").textContent=draft.signal;
      $("suggest-evidence").hidden=false;
    }
    if (topic.value===started&&(!started.trim()||started===loadedBrief)) {
      setSuggestedBrief(draft);
      target=topic;
    } else {
      $("apply-suggestion").hidden=false;
      $("suggest-preview").textContent=draft.description;
      $("suggest-preview").hidden=false;
      $("suggest-status").textContent="Found a topic. Use the suggested brief to replace your existing text.";
      target=$("apply-suggestion");
    }
  } catch (err) {
    $("suggest-status").textContent=pendingSuggestion
      ? "Your idea was received, but we couldn’t verify the workspace. Check the saved suggestion in this tab without calling Gemini again."
      : err.message||"Couldn’t suggest a topic. Your brief wasn’t changed.";
  } finally {
    finishSuggestion(focusBefore,target);
  }
});

function restoreSubmission() {
  try {
    const raw=sessionStorage.getItem(submissionKey());
    if (raw===null) return;
    if (typeof raw!=="string"||raw.length>768) throw Error();
    const entry=JSON.parse(raw);
    if (!entry||typeof entry!=="object"||Array.isArray(entry)
        ||typeof entry.id!=="string"||!validId.test(entry.id)
        ||typeof entry.signature!=="string"||!digestHex.test(entry.signature)) throw Error();
    const keys=Object.keys(entry).sort().join(",");
    if (keys!=="id,signature") {
      if (keys!=="id,scope,signature,wire_format,wire_sha256"||entry.wire_format!==CREATE_WIRE_FORMAT
          ||typeof entry.scope!=="string"||entry.scope!==submissionScope()
          ||typeof entry.wire_sha256!=="string"||!digestHex.test(entry.wire_sha256)) throw Error();
    }
    submission=entry;
    pendingRaw=raw;
  } catch (_) { recoveryAvailable=false; }
}

function assertPendingStorage() {
  try {
    if (!recoveryAvailable||sessionStorage.getItem(submissionKey())!==pendingRaw) throw Error();
  } catch (_) { recoveryAvailable=false;throw Error(storageHeld); }
}

function rememberSubmission(entry) {
  assertPendingStorage();
  const key=submissionKey();
  const raw=entry ? JSON.stringify(entry) : null;
  try {
    if (entry) sessionStorage.setItem(key,raw);
    else sessionStorage.removeItem(key);
    if (sessionStorage.getItem(key)!==raw) throw Error();
  } catch (_) { recoveryAvailable=false;throw Error(storageHeld); }
  submission=entry;
  pendingRaw=raw;
}

async function digestText(text) {
  const input = new TextEncoder().encode(text);
  const digest = await crypto.subtle.digest("SHA-256",input);
  return Array.from(new Uint8Array(digest),x=>x.toString(16).padStart(2,"0")).join("");
}

function recovery(message) {
  $("submission-recovery").hidden=!message;
  $("submission-status").textContent=message||"";
}
const maybeQueued="The last request may already be queued. Check it here, or submit the same settings to retry without creating a second run.";
const legacyPending="This older saved request may already be queued. Check it here; this tab cannot verify its original submission bytes for retry.";
const restoredPending="The last request may already be queued. The brief text wasn’t saved. Choose Check saved submission, or re-enter the same brief and settings to retry without creating a second run.";
const pendingHint=(entry,restored=false)=>entry?.wire_format===CREATE_WIRE_FORMAT ? (restored?restoredPending:maybeQueued) : legacyPending;
const el = (tag,text,cls) => {
  const x=document.createElement(tag);
  if (text != null) x.textContent=text;
  if (cls) x.className=cls;
  return x;
};
function updateText(node,text) { if(node.textContent!==text) node.textContent=text; }
function error(message) {
  updateText($("error"),message||"");
  $("error").hidden=!message;
}
async function req(url,data) {
  const result=await fetch(url,data===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json","X-Cutline-Intent":"studio","X-Cutline-Workspace":pageScope||pageWorkspace||"default"},body:JSON.stringify(data)});
  return requestResult(result);
}
async function sendCreateWire(wire,scope) {
  const result=await fetch("/api/runs",{method:"POST",headers:{"Content-Type":"application/json",
    "X-Cutline-Intent":"studio","X-Cutline-Workspace":scope},body:wire});
  return requestResult(result);
}
async function requestResult(result) {
  const response=await result.json();
  if (!result.ok) {
    const failure=Error(response.error||"The studio could not complete the request.");
    failure.status=result.status;
    failure.response=response;
    throw failure;
  }
  return response;
}
// A read-only check; never submit, retry, or settle a provider operation here.
$("suggest-spend-check")?.addEventListener("click", async () => {
  const button=$("suggest-spend-check"), status=$("suggest-spend-status"), scope=pageScope;
  if (!scope || workspaceChanged || button.disabled) return;
  button.disabled=true; status.textContent="Checking saved spending…";
  try {
    const response=await fetch("/api/v3/spending",{
      cache:"no-store", headers:{"X-Cutline-Workspace":scope}
    });
    if (!response.ok || response.headers.get("X-Cutline-Workspace")!==scope)
      throw Error("Unavailable");
    const data=await response.json();
    requireSuggestionScope(await req("/api/workspaces"),scope);
    if (pageScope!==scope || !Array.isArray(data.attempts)) throw Error("Unavailable");
    const held=data.attempts.filter(item=> typeof item?.attempt_id==="string" &&
      item.attempt_id.startsWith("suggestion:") && item.disposition==="reserved");
    status.textContent=held.length
      ? `${held.length} saved suggestion reservation${held.length===1?"":"s"} in this workspace. A reservation is not a bill. Ask your studio operator to review it; do not share your key.`
      : "No managed suggestion reservations shown here. Older account holds or provider bills may still exist.";
  } catch (_) {
    status.textContent="Saved spending is unavailable here. Check with your studio operator. This check did not call Gemini.";
  } finally {
    button.disabled=false;
  }
});
function acknowledged(id) {
  if (!validId.test(id)) throw Error("The studio did not return a valid run ID.");
  rememberSubmission(null);
  recovery();
  $("confirm").checked=false;
  location.assign("/runs/"+id);
}
function sameSubmission(response,entry,scope) {
  if (workspaceChanged||pageScope!==scope||submission?.id!==entry?.id) return false;
  const outcome=response?.admission;
  if (!outcome||outcome.request_id!==entry.id||outcome.workspace_scope!==scope) {
    recovery("The response could not be matched to this account and request. Keep the saved request and reload before continuing.");
    return false;
  }
  return true;
}
function definitiveNonAdmission(response,entry,scope,message) {
  if (!sameSubmission(response,entry,scope)||response.admission.status!=="rejected"||response.admission.safe_to_start_new!==true) return false;
  rememberSubmission(null);
  recovery();
  $("confirm").checked=false;
  error(message||"This request was not admitted. Review the settings and authorize a new request when ready.");
  return true;
}
function createBusy(value) {
  locked=value;
  $("check-submission").disabled=value;
  suggestionControls();
}
const mountedReceiptView=document.querySelector('meta[name="create-receipt-view"]')?.content||null;
const receiptHeld="This tab’s sign-in can’t be verified. Reload Create before checking the saved request.";
let createReceiptEpoch=0, activeCreateReceipt=null;
function invalidateCreateReceipt() {
  createReceiptEpoch++;
  activeCreateReceipt?.abort();
}
if ($("check-submission")) {
  globalThis.addEventListener?.("pagehide",invalidateCreateReceipt);
  document.addEventListener?.("visibilitychange",()=>{
    if (document.hidden) invalidateCreateReceipt();
  });
}
/** @typedef {{id: string|null, admission: {status: "admitted"|"unknown"|"rejected", request_id: string, workspace_scope: string, safe_to_start_new: boolean}}} CreateReceipt */
/** @returns {CreateReceipt} */
function parseCreateReceipt(value,id,scope) {
  const outcome=value?.admission;
  if (!value||typeof value!=="object"||Array.isArray(value)||
      !outcome||typeof outcome!=="object"||Array.isArray(outcome)||
      outcome.request_id!==id||outcome.workspace_scope!==scope) throw Error(receiptHeld);
  const run=value.id, status=outcome.status, safe=outcome.safe_to_start_new;
  if (status==="admitted" ? (typeof run!=="string"||!validId.test(run)||safe!==false)
      : status==="unknown" ? (run!==null||safe!==false)
      : status==="rejected" ? (run!==null||safe!==true) : true) throw Error(receiptHeld);
  return {id:run,admission:{status,request_id:id,workspace_scope:scope,safe_to_start_new:safe}};
}
async function checkSavedReceipt(entry,scope,signal,stillCurrent) {
  const bound=mountedReceiptView!==null;
  if (bound&&!/^[0-9a-f]{64}$/.test(mountedReceiptView)) throw Error(receiptHeld);
  const read=async url=>{
    if (!stillCurrent()) throw Error(receiptHeld);
    const response=await fetch(url,{
      method:"GET",cache:"no-store",credentials:"same-origin",redirect:"error",signal,
      ...(bound?{headers:{"X-Cutline-Create-Receipt":mountedReceiptView}}:{})
    });
    if (!stillCurrent()||!response.ok||
        (bound&&response.headers.get("X-Cutline-Create-Receipt")!==mountedReceiptView)) throw Error(receiptHeld);
    const data=await response.json();
    if (!stillCurrent()) throw Error(receiptHeld);
    return data;
  };
  const result=parseCreateReceipt(await read("/api/submissions/"+entry.id),entry.id,scope);
  if (bound) {
    const current=await read("/api/workspaces");
    if (current?.workspace_scope!==scope) throw Error(receiptHeld);
  }
  return result;
}
$("check-submission")?.addEventListener("click",async () => {
  if (locked||!submission||workspaceChanged||!pageScope||document.hidden) return;
  createBusy(true);
  const entry=submission,scope=pageScope,epoch=++createReceiptEpoch;
  const control=new AbortController();
  activeCreateReceipt=control;
  const stillCurrent=()=>!control.signal.aborted&&epoch===createReceiptEpoch&&
    !workspaceChanged&&pageScope===scope&&submission===entry&&!document.hidden;
  try {
    const r=await checkSavedReceipt(entry,scope,control.signal,stillCurrent);
    if (!stillCurrent()||!sameSubmission(r,entry,scope)) return;
    if (r.admission.status==="admitted"&&r.id!==null) acknowledged(r.id);
    else if (definitiveNonAdmission(r,entry,scope)) return;
    else recovery(entry.wire_format===CREATE_WIRE_FORMAT
      ? "This submission hasn’t appeared yet. If it is still in transit, it could still be accepted. Retry the same settings to reuse its ID."
      : legacyPending);
  } catch (_) {
    if (stillCurrent()) recovery(mountedReceiptView===null ? pendingHint(entry)
      : "The saved request is unchanged. Reload Create if your sign-in changed, then check it again.");
  } finally {
    if (activeCreateReceipt===control) {
      activeCreateReceipt=null;
      createBusy(false);
    }
  }
});
function currentCreatePayload() {
  return {topic:$("topic").value.trim(),voice:$("voice").value,mode:"live",
    cap:Math.round(Number($("cap").value)*100),confirmed:$("confirm").checked};
}
$("new")?.addEventListener("submit",async event => {
  event.preventDefault();
  if (locked||suggesting||workspaceChanged||!pageWorkspace||!liveEnabled) return;
  if (!$("confirm").checked) { error("Authorize this run’s spend before starting.");return; }
  createBusy(true);
  error();
  let sent=false,entry=null;
  const scope=pageScope, stamp=submissionScope(), original=submission;
  try {
    assertPendingStorage();
    if (original&&original.wire_format!==CREATE_WIRE_FORMAT) {
      recovery(legacyPending);
      return;
    }
    const payload=currentCreatePayload();
    const settings=JSON.stringify(payload);
    const signature=await digestText(settings);
    if (pageScope!==scope||workspaceChanged||!liveEnabled) return;
    if (original&&original.signature!==signature) {
      recovery("Check your previous submission before starting another Short. To retry it, use the same brief, voice and budget.");
      return;
    }
    const id=original?.id||crypto.randomUUID();
    // Only this string is allowed to reach fetch. Storage keeps digests and
    // recovery identity, never the prompt or full JSON. A reload can retry
    // only by explicitly recreating the exact originally prepared wire bytes.
    const wire=JSON.stringify({...payload,request_id:id});
    const wire_sha256=await digestText(wire);
    if (pageScope!==scope||submissionScope()!==stamp||workspaceChanged||!liveEnabled||submission!==original) return;
    if (!$("confirm").checked||JSON.stringify(currentCreatePayload())!==settings) {
      error("The brief, settings or confirmation changed. Review them before submitting again.");
      return;
    }
    if (original&&(original.scope!==stamp||original.wire_sha256!==wire_sha256)) {
      recovery("The request bytes cannot be verified. Check the saved request instead; no retry was sent.");
      return;
    }
    if (!original) rememberSubmission({id,signature,scope:stamp,wire_format:CREATE_WIRE_FORMAT,wire_sha256});
    else assertPendingStorage();
    entry=submission;
    sent=true;
    const r=await sendCreateWire(wire,scope);
    if (sameSubmission(r,entry,scope)&&r.admission.status==="admitted") acknowledged(r.id);
  } catch (err) {
    if (!sent) { error(err.message);return; }
    try {
      if (!definitiveNonAdmission(err.response,entry,scope,err.message)&&pageScope===scope&&!workspaceChanged) recovery(pendingHint(entry));
    } catch (_) { recovery(pendingHint(entry)); }
  } finally { createBusy(false); }
});
// Version metadata is optional only for a wholly unversioned historical run.
function savedActionVersions(run, verb) {
  const decisions=run.actions, decision=decisions?.[verb], quote=decisions?.replace?.quote;
  const has=(o,k)=>o!=null && Object.prototype.hasOwnProperty.call(o,k);
  const marked=has(run,"api_version") || has(run,"execution_schema") || has(run,"execution_revision_id") ||
    [run,decisions?.resume,decisions?.replace,quote,run.replacement].some(o=>has(o,"action_version") || has(o,"quote_version"));
  if (!marked) return {};
  if (run.api_version!=="cutline.api.legacy.v1" || run.execution_schema!=="cutline.execution.positional.v1" ||
      run.execution_revision_id!==run.id || run.action_version!=="cutline.saved-action.v1" || has(run,"quote_version")) return null;
  if ((verb==="resume" || verb==="replace") && (decision?.action_version!==run.action_version || has(decision,"quote_version"))) return null;
  if (verb==="replace") {
    if (quote?.action_version!==decision.action_version || quote.quote_version!=="cutline.replacement-quote.v1") return null;
    if (typeof quote.name!=="string" || !quote.name.trim() ||
        typeof quote.quote_id!=="string" || !quote.quote_id || quote.quote_id!==decision.revision) return null;
    if (run.replacement!=null && (run.replacement.action_version!==quote.action_version ||
        run.replacement.quote_version!==quote.quote_version || run.replacement.quote_id!==quote.quote_id || run.replacement.name!==quote.name)) return null;
    return {action_version:quote.action_version,quote_version:quote.quote_version};
  }
  return {action_version:run.action_version};
}
const savedActionHold="This saved action needs a compatible client. Refresh the run before continuing.";
function action(label,id,verb,style="secondary",payload={}) {
  const b=el("button",label,style), key=id+verb;
  b.type="button";b.disabled=controls.has(key);
  if (verb==="resume") {
    b.setAttribute("data-recovery-action","resume:"+payload.intent);
    b.setAttribute("aria-describedby","run-recovery-status");
  }
  b.onclick=async () => {
    if (controls.has(key)) return;
    controls.add(key);b.disabled=true;error();
    try { await req("/api/runs/"+id+"/"+verb,payload);await refresh(); }
    catch (err) { error(err.message); }
    finally {controls.delete(key);b.disabled=false;}
  };
  return b;
}
const dialog=$("replacement");
$("replace-cancel")?.addEventListener("click",()=>dialog.close());
function offerReplacement(data,failed,versions) {
  const billing=failed.kind==="script_billing", script=failed.kind==="script_output";
  const button=el("button",billing?"Retry after fixing Gemini billing":script?"Retry script…":"Review paid replacement","secondary");
  button.type="button";button.setAttribute("data-recovery-action","replace");
  button.setAttribute("aria-describedby","run-recovery-status");
  button.onclick=()=>{
    const key=data.id+"replace";
    if(controls.has(key)) return;
    const quote="$"+(failed.ceiling/100).toFixed(2);
    $("replace-heading").textContent=billing||script?"Retry the script and resume?":"Replace failed step?";
    $("replace-confirm").textContent=billing||script?"Confirm paid retry":"Confirm replacement";
    $("replacement-quote").textContent=billing
      ? "Restore billing or credits for the Gemini project used by this run first. Retrying the script adds up to "+quote+" in estimated exposure. If it succeeds, generation resumes within your original run cap. Earlier exposure still counts."
      : script
        ? "Gemini returned a script the studio couldn’t use. One new script attempt adds up to "+quote+" in estimated exposure. If it succeeds, generation continues within your original run cap. Earlier exposure and saved work stay in place."
        : "Up to "+quote+" to replace "+failed.name+". Earlier provider charges still count. All other saved outputs are kept.";
    $("replace-confirm").onclick=async()=>{
      if(controls.has(key)) return;
      const latest=latestSavedRun?.actions?.replace;
      if (!latest?.eligible || latestSavedRun.id!==data.id ||
          JSON.stringify(latest.quote)!==JSON.stringify(failed) ||
          JSON.stringify(savedActionVersions(latestSavedRun,"replace"))!==JSON.stringify(versions)) {
        dialog.close();error("The saved quote has changed. Refresh and review the current quote.");return;
      }
      controls.add(key);$("replace-confirm").disabled=true;
      error();
      try {
        await req("/api/runs/"+data.id+"/replace",{...versions,...(versions.action_version?{name:failed.name}:{}),ceiling:failed.ceiling,quote_id:failed.quote_id,confirmed:true,...(failed.kind?{kind:failed.kind}:{})});
        dialog.close();
        await refresh();
      } catch(err) {
        dialog.close();error(err.message);
      } finally {
        controls.delete(key);$("replace-confirm").disabled=false;
      }
    };
    dialog.showModal();
  };
  return button;
}
function mediaEvent(video,name,start) {
  return new Promise((resolve,reject)=>{
    const finish=(ok)=>{
      clearTimeout(timer);
      video.removeEventListener(name,ready);
      video.removeEventListener("error",failed);
      if (ok) resolve(); else reject();
    };
    const ready=()=>finish(true), failed=()=>finish(false);
    const timer=setTimeout(failed,5000);
    video.addEventListener(name,ready,{once:true});
    video.addEventListener("error",failed,{once:true});
    try { start(); } catch { failed(); }
  });
}
async function storyboardFrames(board,src,cards) {
  // One bounded, muted decoder for the same authorized MP4. The visible
  // player never changes position just because thumbnails are loading.
  if (navigator.connection?.saveData || !board.isConnected) return;
  const sample=el("video");
  sample.muted=true;sample.playsInline=true;sample.preload="auto";
  try {
    await mediaEvent(sample,"loadeddata",()=>{sample.src=src;});
    for(const {beat,canvas} of cards) {
      if (!board.isConnected || !board.open || !Number.isFinite(sample.duration)) return;
      const midpoint=Math.min((beat.start+beat.end)/2,Math.max(0,sample.duration-.05));
      if (Math.abs(sample.currentTime-midpoint)>.02)
        await mediaEvent(sample,"seeked",()=>{sample.currentTime=midpoint;});
      if (!board.isConnected || !board.open || sample.readyState<2) return;
      const context=canvas.getContext("2d");
      if(!context) return;
      context.drawImage(sample,0,0,canvas.width,canvas.height);
      canvas.hidden=false;
    }
  } catch {
    // Decode or network errors leave the beat list and player usable.
  } finally {
    sample.removeAttribute("src");
    sample.load();
  }
}
function reviewStoryboard(data,player) {
  const beats=data.storyboard;
  if (!Array.isArray(beats)||!beats.length) return null;
  const key=JSON.stringify([data.id,beats]);
  if (storyboardView?.key===key) return storyboardView.board;
  const board=el("details",null,"storyboard"), cards=[];
  const frameStatus=el("p",null,"small storyboard-frame-status");
  frameStatus.setAttribute("role","status");
  frameStatus.hidden=true;
  board.append(el("summary","Storyboard"),el("p","Compare what’s said with what’s shown. Select a beat to jump to it in the video.","small"),frameStatus);
  const list=el("ol",null,"storyboard-beats");
  let pending=null;
  const seek=()=>{
    if(pending===null||!player.readyState) return;
    const start=Number.isFinite(player.duration)?Math.min(pending,player.duration):pending;
    pending=null;
    player.currentTime=start;
  };
  player.addEventListener("loadedmetadata",seek);
  for(const beat of beats) {
    if (!Number.isFinite(beat.start)||!Number.isFinite(beat.end)||beat.start<0||beat.end<=beat.start) continue;
    const item=el("li"), button=el("button",null,"secondary storyboard-jump");
    button.type="button";
    button.setAttribute("aria-controls","run-video-preview");
    const t=Math.floor(beat.start), timestamp=Math.floor(t/60)+":"+String(t%60).padStart(2,"0");
    button.append(el("span","Beat "+beat.beat),el("span",timestamp,"storyboard-time"));
    button.onclick=()=>{
      pending=beat.start;seek();
      player.scrollIntoView({block:"nearest"});
      player.focus({preventScroll:true});
    };
    const canvas=el("canvas");canvas.width=144;canvas.height=256;canvas.hidden=true;
    canvas.setAttribute("aria-hidden","true");
    item.append(canvas,button,el("p",beat.narration,"storyboard-narration"));
    if(beat.action) item.append(el("p",beat.action,"small"));
    cards.push({beat,canvas});
    list.append(item);
  }
  if(!cards.length) return null;
  let loading=false;
  board.addEventListener("toggle",async()=>{
    if (!board.open || loading || cards.every(({canvas})=>!canvas.hidden)) return;
    loading=true;
    frameStatus.textContent="Loading frames from the finished video…";
    frameStatus.hidden=false;
    try { await storyboardFrames(board,player.src,cards.filter(({canvas})=>canvas.hidden)); }
    finally {
      loading=false;
      frameStatus.hidden=cards.every(({canvas})=>!canvas.hidden);
      frameStatus.textContent=frameStatus.hidden?"":"Some thumbnails are unavailable. You can still jump to any beat.";
    }
  });
  board.append(list);
  storyboardView={key,board};
  return board;
}
function render(data) {
  if (data.id!==current) return;
  // An unchanged response should not reset playback, focus, or open disclosures.
  const view=JSON.stringify(data);
  if (view===lastRunView) return;
  const previousAction=document.activeElement?.getAttribute?.("data-recovery-action");
  const liveStatus=$("run-recovery-status");
  let recoveryText="";
  lastRunView=view; latestSavedRun=data;
  $("run-title").textContent=data.topic;
  const summary=el("div",null,"run-summary");
  summary.append(el("span",names[data.state],"badge"));
  if (data.mode==="live")
    summary.append(el("p","Reserved or estimated exposure: $"+(data.exposure/100).toFixed(2)+" of $"+(data.cap/100).toFixed(2)+". This is not a provider invoice.","small"));
  if (data.public_error) summary.append(el("p",data.public_error,"notice"));
  const steps=el("ol",null,"steps");
  for (const s of data.steps) {
    const li=el("li");
    const label=s.name.replaceAll("_"," ").replaceAll("-"," ").trim();
    const name=label.charAt(0).toUpperCase()+label.slice(1);
    li.append(el("span",name),el("span",names[s.state]||s.state,"small"));
    steps.append(li);
  }
  const ready=["review","approved"].includes(data.state);
  const top=el("div",null,"run-overview");
  top.append(summary);
  if (ready) {
    if (!preview) {
      preview=el("video");preview.id="run-video-preview";preview.controls=true;preview.playsInline=true;preview.preload="metadata";
      preview.src="/api/runs/"+data.id+"/video";
      const track=el("track");
      track.kind="captions";track.label="English";track.srclang="en";track.src="/api/runs/"+data.id+"/captions";
      preview.append(track);
      if (preview.textTracks[0]) preview.textTracks[0].mode=previewCaptions?"showing":"hidden";
    }
  } else { preview=null; storyboardView=null; }
  const bottom=el("div",null,"run-controls"); bottom.id="saved-run-actions"; bottom.tabIndex=-1;
  const storyboardFocus=storyboardView?.board.contains(document.activeElement)?document.activeElement:null;
  const buttons=el("div",null,"buttons");
  if (ready) {
    const download=el("a","Download MP4","link-button "+(data.state==="review"?"run-tool secondary":"run-tool"));
    download.href="/api/runs/"+data.id+"/video";download.download="reelfurnace-"+data.id.slice(0,8)+".mp4";
    const toggle=el("button","Preview captions","secondary run-tool caption-toggle");
    toggle.type="button";
    toggle.setAttribute("aria-pressed",String(previewCaptions));
    toggle.onclick=()=>{
      previewCaptions=!previewCaptions;
      if (preview?.textTracks[0]) preview.textTracks[0].mode=previewCaptions?"showing":"hidden";
      toggle.setAttribute("aria-pressed",String(previewCaptions));
    };
    const captionVersions=savedActionVersions(data,"video-captioned");
    const captionKey=JSON.stringify([data.id,captionVersions]);
    if (captionKey!==captionContractKey) {captionExport=null;captionContractKey=captionKey;}
    if (!captionExport) {
      const slot=el("div",null,"caption-export");
      const burn=el("button","MP4 with captions","secondary run-tool");
      burn.type="button";burn.disabled=!captionVersions;
      const status=el("p",null,"small caption-export-status");
      status.setAttribute("role","status");
      if (!captionVersions) status.textContent=savedActionHold;
      burn.onclick=async()=>{
        if (!captionVersions || captionKey!==captionContractKey) return;
        burn.disabled=true;
        status.textContent="Preparing captioned MP4…";
        try {
          const out=await req("/api/runs/"+data.id+"/video-captioned",captionVersions);
          const url="/api/runs/"+data.id+"/video-captioned";
          if(out.url!==url) throw Error("Captioned export unavailable.");
          const link=el("a","Download captioned MP4","link-button secondary run-tool");
          link.href=url;
          link.download="reelfurnace-"+data.id.slice(0,8)+"-captions.mp4";
          slot.replaceChildren(link);
          link.focus();
        } catch(err) {
          status.textContent=err.message;
          burn.disabled=false;
        }
      };
      slot.append(burn,status);
      captionExport=slot;
    }
    const vtt=el("a","Captions (.vtt)","link-button secondary run-tool");
    vtt.href="/api/runs/"+data.id+"/captions";
    vtt.download="reelfurnace-"+data.id.slice(0,8)+".vtt";
    const toolbar=el("div",null,"review-toolbar");
    const review=el("section",null,"review-action-group"), exports=el("section",null,"review-action-group");
    review.setAttribute("aria-label","Review");
    exports.setAttribute("aria-label","Export");
    const reviewTools=el("div",null,"review-action-list");
    if(data.state==="review") {
      const versions=savedActionVersions(data,"approve");
      reviewTools.append(versions?action("Approve Short",data.id,"approve","run-tool",versions):el("p",savedActionHold,"small"));
    }
    reviewTools.append(toggle);
    review.append(el("h2","Review","review-action-label"),reviewTools);
    const exportTools=el("div",null,"review-action-list");
    exportTools.append(download,captionExport,vtt);
    exports.append(el("h2","Export","review-action-label"),exportTools,
      el("p","Preview captions affects playback here only. Download the clean MP4 and add the .vtt in YouTube Studio for captions viewers can toggle. A captioned MP4 keeps the text always visible.","small"));
    toolbar.append(review,exports);
    const board=reviewStoryboard(data,preview);
    if(board) bottom.append(board);
    bottom.append(toolbar);
  }
  if(data.state==="hold") {
    const resume=data.actions?.resume, replacement=data.actions?.replace;
    const rv=savedActionVersions(data,"resume"), qv=savedActionVersions(data,"replace");
    if(resume?.eligible && rv) buttons.append(action(resume.label,data.id,"resume","secondary",{...rv,intent:resume.kind,revision:resume.revision}));
    if(replacement?.eligible&&replacement.quote&&qv) buttons.append(offerReplacement(data,replacement.quote,qv));
    const showReplacement=replacement?.eligible || ["LIVE_PAUSED","BUDGET_HELD"].includes(replacement?.reason_code) ||
      (resume?.reason_code==="REPLACEMENT_REQUIRED" && replacement?.reason_code!=="NO_REPLACEMENT");
    const messages=[...new Set([(resume?.eligible&&!rv || replacement?.eligible&&!qv)?savedActionHold:null,resume?.message,showReplacement?replacement?.message:null].filter(Boolean))];
    recoveryText=messages.join(" ")||"Recovery eligibility could not be checked. Refresh this saved run before continuing.";
  }
  if(buttons.childElementCount) bottom.append(buttons);
  if(steps.childElementCount) bottom.append(el("h2","Generation timeline"),steps);
  if(data.events.length) {
    const recent=el("details");
    recent.className="run-history";
    recent.append(el("summary","Activity history"));
    const entries=el("ul",null,"small");
    for (const e of data.events) entries.append(el("li",new Date(e.created*1000).toLocaleTimeString()+" · "+e.message));
    recent.append(entries);bottom.append(recent);
  }
  const body=$("run-detail");
  if (preview&&preview.parentNode===body) {
    if(body.firstElementChild!==preview) body.firstElementChild.replaceWith(top);
    if(body.lastElementChild!==preview) {
      const old=body.lastElementChild;
      if (old.querySelector(".run-history[open]")) bottom.querySelector(".run-history")?.setAttribute("open","");
      old.replaceWith(bottom);
    }
  } else body.replaceChildren(top,...(preview?[preview]:[]),bottom);
  if (liveStatus && liveStatus.textContent!==recoveryText) liveStatus.textContent=recoveryText;
  if (previousAction) {
    const retained=Array.from(body.querySelectorAll("[data-recovery-action]")).find(
      item=>item.getAttribute("data-recovery-action")===previousAction && !item.disabled);
    (retained || liveStatus)?.focus({preventScroll:true});
  }
  if (storyboardFocus?.isConnected) storyboardFocus.focus({preventScroll:true});
}
const groupMatches=(state,filter)=>filter==="all" || (filter==="active" && ["queued","running"].includes(state)) ||
  (filter==="hold" && state==="hold") || (filter==="finished" && ["review","approved"].includes(state));
// Entry points navigate to the single, server-checked action surface. Listing
// a held run is not permission to resume it and cannot authorize a purchase.
function listSavedRecovery(runs) {
  const list=$("saved-recovery-list");
  if (!list) return;
  const held=runs.filter(run=>run.state==="hold" && validId.test(run.id));
  const key=JSON.stringify(held.map(item=>[item.id,item.topic]));
  if (lastCollectionView.get(list)===key) return;
  lastCollectionView.set(list,key);
  const focus=document.activeElement;
  const previous=focus && list.contains(focus)?focus.getAttribute("href"):null;
  list.replaceChildren(...held.map(item=>{
    const row=el("li"), link=el("a","Check recovery options: "+item.topic);
    link.href="/runs/"+item.id+"#saved-run-recovery";
    row.append(link);return row;
  }));
  $("saved-recovery").hidden=!held.length;
  if (previous) {
    const next=Array.from(list.querySelectorAll("a")).find(a=>a.getAttribute("href")===previous);
    (next || $("saved-recovery-fallback") || $("connection")).focus();
  }
}
function listing(list,runs,finished,filter="all") {
  const visible=runs.filter(run=>groupMatches(run.state,filter));
  const view=JSON.stringify([finished,filter,visible.map(run=>[run.id,run.mode,run.topic,run.state])]);
  if (lastCollectionView.get(list)===view) return;
  const active=document.activeElement;
  const focusURL=active?.closest?.("li")?.parentElement===list ? active.getAttribute("href") : null;
  lastCollectionView.set(list,view);
  if (!visible.length) {
    const selectFilter=filter!=="all";
    const item=el("li",null,"collection-empty");
    item.append(el("strong",selectFilter?"No runs match this status.":finished?"No finished Shorts yet.":"Your first Short starts here."),
      el("span",selectFilter?"Choose another status to see more runs.":finished?"Finished cuts appear here when they’re ready to review.":"Queue a Short to follow its progress here.","small"));
    if (!selectFilter) {
      const start=el("a","Create a Short");start.href="/create";item.append(start);
    }
    list.replaceChildren(item);
    return;
  }
  list.replaceChildren(...visible.map(run=>{
    const li=el("li",null,finished?"library-item":"run-item");
    li.dataset.state=run.state;
    const path="/runs/"+run.id;
    if (finished) {
      const cover=el("div",null,"library-art");
      cover.setAttribute("aria-hidden","true");
      cover.append(el("span","▶"));
      li.append(cover);
    }
    const name=el("a",run.topic,finished?"library-title":"run-title");
    name.href=path;
    li.append(name,el("span",names[run.state]||"Unknown status","badge"));
    if (finished) {
      const link=el("a","Download MP4","small download-link");
      link.href="/api/runs/"+run.id+"/video";link.download="reelfurnace-"+run.id.slice(0,8)+".mp4";
      link.setAttribute("aria-label","Download MP4: "+name.textContent);
      li.append(link);
    }
    return li;
  }));
  if (focusURL) [...list.querySelectorAll("a")].find(a=>a.getAttribute("href")===focusURL)?.focus();
}
$("runs-filter")?.addEventListener("change",event=>{
  const list=$("runs");
  if (list && lastCollectionView.has(list)) listing(list,latestRuns,false,event.target.value);
});
function showLibraryRestart(message,scopeChanged=false) {
  const list=$("library"), button=$("library-more"), status=$("library-page-status"), restart=$("library-restart");
  const focus=document.activeElement;
  const recovery=$("saved-recovery-list");
  const moveFocus=focus===button || focus===document.body || (focus &&
    (list.contains(focus) || (scopeChanged && recovery?.contains(focus))));
  libraryBefore=null;
  libraryRuns=[];
  lastCollectionView.delete(list);
  list.replaceChildren();
  button.hidden=true;
  if (scopeChanged) {
    workspaceChanged=true;
    button.disabled=true;
    if (recovery) {
      recovery.replaceChildren();
      lastCollectionView.delete(recovery);
      $("saved-recovery").hidden=true;
    }
  }
  status.textContent=message;
  restart.hidden=false;
  if (moveFocus) restart.focus();
}
const holdLibraryScope=()=>showLibraryRestart("The active workspace changed. Start again to load its Library.",true);
async function loadLibrary(before=null) {
  const list=$("library"), button=$("library-more"), status=$("library-page-status");
  if (libraryLoading || workspaceChanged || !pageScope) return;
  const scope=pageScope;
  const sameScope=()=>!workspaceChanged && pageScope===scope;
  libraryLoading=true;
  button.disabled=true;
  list.setAttribute("aria-busy","true");
  if (before) status.textContent="Loading older Shorts…";
  try {
    const data=await req("/api/library"+(before?"?before="+encodeURIComponent(before):""));
    if (!sameScope()) return;
    const responseScope=data?.workspace_scope??data?.workspace_id;
    if (typeof responseScope!=="string" || !responseScope)
      throw Error("The Library could not verify this page’s workspace. Try again.");
    if (responseScope!==scope) {
      holdLibraryScope();
      return;
    }
    const known=new Set(before?libraryRuns.map(run=>run.id):[]);
    const added=data.runs.filter(run=>!known.has(run.id));
    libraryRuns=before?[...libraryRuns,...added]:added;
    libraryBefore=data.next_before||null;
    listing(list,libraryRuns,true);
    const wasFocused=document.activeElement===button||document.activeElement===document.body;
    if (before&&wasFocused&&added.length)
      [...list.querySelectorAll(".library-title")].find(link=>link.getAttribute("href")==="/runs/"+added[0].id)?.focus();
    button.hidden=!libraryBefore;
    status.textContent=before
      ? (libraryBefore?added.length+" more Shorts loaded.":"You’ve reached the oldest saved Short.")
      : "";
  } catch (err) {
    if (!sameScope()) return;
    if (!before) throw err;
    const code=err.response?.code;
    // Keep only the exact old response body compatible during a mixed-version rollout.
    const cursorUnavailable=code==="LIBRARY_CURSOR_UNAVAILABLE" ||
      (code===undefined && err.response?.error==="This library page is no longer available. Reload to start again.");
    if (before===libraryBefore && err.status===404 && cursorUnavailable) {
      showLibraryRestart("This page is no longer available. Start again to load the latest saved Shorts.");
      return;
    }
    status.textContent=err.message||"Couldn’t load older Shorts. Try again.";
  } finally {
    libraryLoading=false;
    button.disabled=!sameScope();
    list.removeAttribute("aria-busy");
  }
}
$("library-more")?.addEventListener("click",()=>{
  if (libraryBefore&&!libraryLoading) void loadLibrary(libraryBefore);
});
async function refresh() {
  if (polling || ($("library") && workspaceChanged)) return;
  polling=true;
  try {
    const data=await req("/api/runs");
    if ($("library") && workspaceChanged) return;
    const workspace=data.workspace_id||"default";
    const scope=data.workspace_scope||workspace;
    if (pageScope&&pageScope!==scope) {
      workspaceChanged=true;
      if ($("check-submission")) invalidateCreateReceipt();
      if ($("library")) holdLibraryScope();
      pendingSuggestion=null;
      suggestionReady=false;
      suggestionControls();
      error("The active workspace changed in another tab. Reload this page to continue.");
      return;
    }
    if (!pageWorkspace) {
      pageWorkspace=workspace;
      pageScope=scope;
      if ($("new")) {
        restoreSubmission();
        if (submission) recovery(pendingHint(submission,true));
      }
    }
    listSavedRecovery(data.runs);
    liveEnabled=data.live;
    accountConnected=!!data.account_connected;
    void probeCreateHandoff();
    if ($("topic-suggestions")) {
      $("topic-suggestions").hidden=!data.topic_suggestions_enabled&&!pendingSuggestion;
      suggestionReady=!!data.topic_suggestions;
      $("suggest-note").textContent=suggestionReady
        ? "Drafts a Short prompt for this workspace. Uses one Gemini text request, which may incur a charge. It won’t start a video."
        : "Save a channel brief and enable Gemini for this workspace in Settings.";
      suggestionControls();
    }
    if ($("new")) {
      $("approval").hidden=!liveEnabled;
      const keyWarning=$("generation-warning");
      keyWarning.hidden=liveEnabled;
      if (!liveEnabled) {
        $("generation-warning-text").textContent=!data.generation_available
          ? "Live generation is not enabled for this workspace yet."
          : data.key_configured ? "Enable your Gemini key in Settings before creating a Short."
            : "Add your Gemini key in Settings before creating a Short.";
      }
      const voice=$("voice");
      if (data.voices.length!==voice.options.length)
        voice.replaceChildren(...data.voices.map(v=>el("option",v)));
      if (!defaultsRequested) {
        defaultsRequested=true;
        // Defaults must not replace input the owner has already entered or restored.
        const topic=$("topic"), cap=$("cap"), confirm=$("confirm");
        const before=[topic.value,voice.value,cap.value];
        const armed=()=>locked||suggesting||submission||document.activeElement===topic||
          document.activeElement===voice||document.activeElement===cap||confirm.checked;
        if (!armed()) {
          try {
            const settings=await req("/api/settings");
            const w=settings.workspace;
            if ((settings.workspace_scope||settings.workspace_id)===pageScope&&w&&!armed()&&[topic.value,voice.value,cap.value].every((v,i)=>v===before[i])) {
              if (!topic.value) { topic.value=w.brief; loadedBrief=topic.value; }
              if (data.voices.includes(w.voice)) voice.value=w.voice;
              voice.dispatchEvent?.(new Event("reelfurnace:choice-sync"));
              cap.value=(w.cap/100).toFixed(2);
            }
          } catch (_) { /* Create still works if the defaults cannot load. */ }
        }
      }
    }
    if ($("runs")) {
      latestRuns=data.runs;
      listing($("runs"),latestRuns,false,$("runs-filter")?.value||"all");
    }
    if ($("library")) {
      await loadLibrary();
      if (workspaceChanged) return;
    }
    if ($("key-status")) {
      const settings=await req("/api/settings");
      $("key-status").textContent=settings.key_configured?"Configured":"Not configured";
      $("live-status").textContent=settings.live?"Enabled · explicit approval per run":"Disabled for this workspace";
      $("workspace-limits").textContent="$"+(settings.daily_cap/100).toFixed(2)+" per UTC day · $"+(settings.monthly_cap/100).toFixed(2)+" per UTC month (estimated exposure)";
    }
    if (current) render(await req("/api/runs/"+current));
    updateText($("connection"),data.live?"Generation enabled":accountConnected?"Account connected":"Generation disabled");
  } catch (err) {
    updateText($("connection"),"Connection interrupted");
    for (const id of ["runs","library"]) {
      const list=$(id);
      if (list && !lastCollectionView.has(list))
        list.replaceChildren(el("li","Couldn’t load this view. Refresh the page to try again.","collection-empty"));
    }
    if (!$("run-detail")?.querySelector("video")) error(err.message);
  }
  finally {polling=false;}
}
void refresh();if (current || $("runs")) setInterval(()=>{if(!document.hidden)void refresh();},2200);

