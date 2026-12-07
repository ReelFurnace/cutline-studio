"use strict";
const $ = id => document.getElementById(id);
const names = { queued:"Queued",running:"Generating",hold:"Needs attention",review:"Ready to review",approved:"Approved",
  ready:"Ready",dispatching:"Submitting",accepted:"Accepted by provider",done:"Saved",uncertain:"Reconciliation needed",
  retryable:"Can retry",rejected:"Failed at provider" };
let liveEnabled = false, defaultsRequested = false, pageWorkspace = null, pageScope = null, memberAccount = false;
const current = /^\/runs\/([0-9a-f-]+)$/.exec(location.pathname)?.[1] || null;
let previewCaptions = false, captionExport = null;
let preview = null, locked = false, polling = false, submission = null, lastRunView = null;
let latestRuns=[], lastCollectionView=new WeakMap();
const controls = new Set();
const validId = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const submissionKey = () => {
  // Public signup changes the owner request scope, not the owner workspace.
  // Keep old owner drafts recoverable without exposing them to member scopes.
  const scope=pageScope==="owner/"+pageWorkspace ? pageWorkspace : pageScope;
  return "cutline.pending-create.v1"+(scope&&scope!=="default" ? ":"+scope : "");
};
let recoveryAvailable = true;
const suggestionScope = data => data.workspace_scope || data.active || data.workspace_id;
let suggestionReady=false, suggesting=false, suggestedBrief=null, loadedBrief=null;
function suggestionControls() {
  if (!$("suggest-topic")) return;
  $("suggest-topic").disabled=!suggestionReady||suggesting||locked||!!submission;
  $("apply-suggestion").disabled=suggesting||locked||!!submission;
}
function setSuggestedBrief(draft) {
  $("topic").value=draft.description;
  $("suggest-status").textContent="Added to your brief. You can edit it before creating a Short.";
  $("apply-suggestion").hidden=true;
  $("suggest-preview").hidden=true;
  $("topic").focus();
}
$("apply-suggestion")?.addEventListener("click",async () => {
  if (!suggestedBrief||locked||submission||suggesting) return;
  const before=$("topic").value;
  suggesting=true;
  suggestionControls();
  try {
    if (suggestionScope(await req("/api/workspaces"))!==pageScope)
      throw Error("The active workspace changed. Reload before applying the suggestion.");
    if (!locked&&!submission&&$("topic").value===before) setSuggestedBrief(suggestedBrief);
  } catch (err) {
    $("suggest-status").textContent=err.message||"Couldn’t apply the brief. Your text wasn’t changed.";
  } finally {
    suggesting=false;
    suggestionControls();
  }
});
$("suggest-topic")?.addEventListener("click",async () => {
  if (!pageWorkspace||!suggestionReady||suggesting||locked||submission) return;
  const topic=$("topic"), started=topic.value, scope=pageScope;
  suggesting=true;
  suggestedBrief=null;
  suggestionControls();
  $("apply-suggestion").hidden=true;
  $("suggest-evidence").hidden=true;
  $("suggest-preview").hidden=true;
  $("suggest-preview").textContent="";
  $("suggest-status").textContent="Looking for a trend that fits this workspace…";
  try {
    const response=await req("/api/topic-suggestion",{confirmed:true});
    if (suggestionScope(response)!==scope||suggestionScope(await req("/api/workspaces"))!==scope)
      throw Error("The active workspace changed. Reload before asking for a suggestion.");
    if (!response.suggestion) {
      $("suggest-status").textContent="No fresh, distinct trend fit this workspace. Your brief wasn’t changed.";
      return;
    }
    const draft=response.suggestion;
    const source=new URL(draft.source);
    if (source.origin!=="https://trends.google.com"||source.pathname!=="/trending")
      throw Error("The trend source could not be verified.");
    if (locked||submission) {
      $("suggest-status").textContent="The draft was not applied while a Short submission was in progress.";
      return;
    }
    suggestedBrief=draft;
    $("suggest-source").href=source.href;
    $("suggest-signal").textContent=draft.signal;
    $("suggest-evidence").hidden=false;
    if (topic.value===started&&(!started.trim()||started===loadedBrief)) setSuggestedBrief(draft);
    else {
      $("apply-suggestion").hidden=false;
      $("suggest-preview").textContent=draft.description;
      $("suggest-preview").hidden=false;
      $("suggest-status").textContent="Found a topic. Use the suggested brief to replace your existing text.";
    }
  } catch (err) {
    $("suggest-status").textContent=err.message||"Couldn’t suggest a topic. Your brief wasn’t changed.";
  } finally {
    suggesting=false;
    suggestionControls();
  }
});

function restoreSubmission() {
  try {
    const raw=sessionStorage.getItem(submissionKey());
    if (raw===null) return;
    const entry=JSON.parse(raw);
    if (!validId.test(entry.id)||!/^[0-9a-f]{64}$/.test(entry.signature)) throw Error();
    submission=entry;
  } catch (_) { recoveryAvailable=false; }
}

function rememberSubmission(entry) {
  if (entry) sessionStorage.setItem(submissionKey(),JSON.stringify(entry));
  else sessionStorage.removeItem(submissionKey());
  submission=entry;
}

async function signatureFor(payload) {
  const input = new TextEncoder().encode(JSON.stringify(payload));
  const digest = await crypto.subtle.digest("SHA-256",input);
  return Array.from(new Uint8Array(digest),x=>x.toString(16).padStart(2,"0")).join("");
}

function recovery(message) {
  $("submission-recovery").hidden=!message;
  $("submission-status").textContent=message||"";
}
const maybeQueued="The last request may already be queued. Check it here, or submit the same settings to retry without creating a second run.";
const el = (tag,text,cls) => {
  const x=document.createElement(tag);
  if (text != null) x.textContent=text;
  if (cls) x.className=cls;
  return x;
};
function error(message) {
  $("error").textContent=message||"";
  $("error").hidden=!message;
}
async function req(url,data) {
  const result=await fetch(url,data===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json","X-Cutline-Intent":"studio","X-Cutline-Workspace":pageScope||pageWorkspace||"default"},body:JSON.stringify(data)});
  const response=await result.json();
  if (!result.ok) {
    const failure=Error(response.error||"The studio could not complete the request.");
    failure.status=result.status;
    throw failure;
  }
  return response;
}
function mode() {
  const live=$("mode").value==="live";
  $("approval").hidden=!live;
  $("mode-note").textContent=live?"Uses the studio’s configured Gemini key for script, narration and full-motion clips. The timeline is measured from narration before motion clips are purchased.":"The demo uses a built-in science example and locally generated sample visuals. It does not call AI providers.";
  $("voice").disabled=!live;
}
$("mode")?.addEventListener("change",mode);
if ($("mode")) {
  mode();
  $("queue").disabled=true;
}
function acknowledged(id) {
  if (!validId.test(id)) throw Error("The studio did not return a valid run ID.");
  rememberSubmission(null);
  recovery();
  $("confirm").checked=false;
  location.assign("/runs/"+id);
}
function createBusy(value) {
  locked=value;
  $("queue").disabled=value||(memberAccount&&!liveEnabled);
  $("check-submission").disabled=value;
  suggestionControls();
}
$("check-submission")?.addEventListener("click",async () => {
  if (locked||!submission) return;
  createBusy(true);
  try {
    const r=await req("/api/submissions/"+submission.id);
    if (r.id!==null) acknowledged(r.id);
    else recovery("This submission hasn’t appeared yet. If it is still in transit, it could still be accepted. Retry the same settings to reuse its ID.");
  } catch (_) { recovery(maybeQueued); }
  finally { createBusy(false); }
});
$("new")?.addEventListener("submit",async event => {
  event.preventDefault();
  if (locked||!pageWorkspace||(memberAccount&&!liveEnabled)) return;
  const live=$("mode").value==="live";
  if (live&&!$("confirm").checked) { error("Authorize this run’s spend before starting.");return; }
  createBusy(true);
  error();
  let fresh=false, sent=false;
  try {
    const payload={topic:$("topic").value.trim(),voice:$("voice").value,mode:$("mode").value,
      cap:live?Math.round(Number($("cap").value)*100):0,confirmed:live&&$("confirm").checked};
    if (!recoveryAvailable) throw Error("This tab can’t safely remember a submission. Check Runs, then open Create in a new tab.");
    const signature=await signatureFor(payload);
    if (submission&&submission.signature!==signature) {
      recovery("Check your previous submission before starting another Short. To retry it, use the same brief, voice, mode and budget.");
      return;
    }
    if(!submission) {
      rememberSubmission({signature,id:crypto.randomUUID()});
      fresh=true;
    }
    sent=true;
    const r=await req("/api/runs",{...payload,request_id:submission.id});
    acknowledged(r.id);
  } catch (err) {
    if (!sent) { error(err.message);return; }
    if (fresh&&err.status===400) {
      try { rememberSubmission(null); recovery(); error(err.message); }
      catch (_) { recovery(maybeQueued); }
    } else recovery(maybeQueued);
  } finally { createBusy(false); }
});
function action(label,id,verb,style="secondary") {
  const b=el("button",label,style), key=id+verb;
  b.type="button";b.disabled=controls.has(key);
  b.onclick=async () => {
    if (controls.has(key)) return;
    controls.add(key);b.disabled=true;error();
    try { await req("/api/runs/"+id+"/"+verb,{});await refresh(); }
    catch (err) { error(err.message); }
    finally {controls.delete(key);b.disabled=false;}
  };
  return b;
}
const dialog=$("replacement");
$("replace-cancel")?.addEventListener("click",()=>dialog.close());
function offerReplacement(data,failed) {
  const billing=failed.kind==="script_billing";
  const button=el("button",billing?"Retry after fixing Gemini billing":"Review paid replacement","secondary");
  button.type="button";
  button.onclick=()=>{
    const key=data.id+"replace";
    if(controls.has(key)) return;
    const quote="$"+(failed.ceiling/100).toFixed(2);
    $("replace-heading").textContent=billing?"Retry the script?":"Replace failed step?";
    $("replace-confirm").textContent=billing?"Confirm paid retry":"Confirm replacement";
    $("replacement-quote").textContent=billing
      ? "Restore billing or credits for the Gemini project used by this run first. Retrying the script adds up to "+quote+" in estimated exposure. Your original run cap and any earlier exposure still apply."
      : "Up to "+quote+" to replace "+failed.name+". Earlier provider charges still count. All other saved outputs are kept.";
    $("replace-confirm").onclick=async()=>{
      if(controls.has(key)) return;
      controls.add(key);$("replace-confirm").disabled=true;
      error();
      try {
        await req("/api/runs/"+data.id+"/replace",{ceiling:failed.ceiling,confirmed:true,...(billing?{kind:"script_billing"}:{})});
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
function render(data) {
  if (data.id!==current) return;
  // An unchanged response should not reset playback, focus, or open disclosures.
  const view=JSON.stringify([data,liveEnabled]);
  if (view===lastRunView) return;
  lastRunView=view;
  $("run-title").textContent=data.mode==="fixture"?"Offline demo":data.topic;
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
      preview=el("video");preview.controls=true;preview.playsInline=true;preview.preload="metadata";
      preview.src="/api/runs/"+data.id+"/video";
      const track=el("track");
      track.kind="captions";track.label="English";track.srclang="en";track.src="/api/runs/"+data.id+"/captions";
      preview.append(track);
      if (preview.textTracks[0]) preview.textTracks[0].mode=previewCaptions?"showing":"hidden";
    }
  } else preview=null;
  const bottom=el("div",null,"run-controls");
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
    if (!captionExport) {
      const slot=el("div",null,"caption-export");
      const burn=el("button","MP4 with captions","secondary run-tool");
      burn.type="button";
      const status=el("p",null,"small caption-export-status");
      status.setAttribute("role","status");
      burn.onclick=async()=>{
        burn.disabled=true;
        status.textContent="Preparing captioned MP4…";
        try {
          const out=await req("/api/runs/"+data.id+"/video-captioned",{});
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
    if(data.state==="review") reviewTools.append(action("Approve Short",data.id,"approve","run-tool"));
    reviewTools.append(toggle);
    review.append(el("h2","Review","review-action-label"),reviewTools);
    const exportTools=el("div",null,"review-action-list");
    exportTools.append(download,captionExport,vtt);
    exports.append(el("h2","Export","review-action-label"),exportTools);
    toolbar.append(review,exports);bottom.append(toolbar);
  }
  if (data.state==="hold"&&(data.mode!=="live"||liveEnabled)&&!data.steps.some(x=>["uncertain","dispatching","rejected"].includes(x.state)))
    if(!data.retired_provider)buttons.append(action("Resume saved run",data.id,"resume"));
  if(data.state==="hold"&&liveEnabled&&!data.steps.some(x=>["uncertain","dispatching","accepted"].includes(x.state))) {
    const failed=data.replacement;
    if(failed) buttons.append(offerReplacement(data,failed));
  }
  if(buttons.childElementCount) bottom.append(buttons);
  if(steps.childElementCount) bottom.append(el("h2","Generation timeline"),steps);
  if(data.events.length) {
    const recent=el("details");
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
      if (old.querySelector("details[open]")) bottom.querySelector("details")?.setAttribute("open","");
      old.replaceWith(bottom);
    }
  } else body.replaceChildren(top,...(preview?[preview]:[]),bottom);
}
const groupMatches=(state,filter)=>filter==="all" || (filter==="active" && ["queued","running"].includes(state)) ||
  (filter==="hold" && state==="hold") || (filter==="finished" && ["review","approved"].includes(state));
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
    const name=el("a",run.mode==="fixture"?"Offline science demo":run.topic,finished?"library-title":"run-title");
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
async function refresh() {
  if (polling) return;
  polling=true;
  try {
    const data=await req("/api/runs");
    const workspace=data.workspace_id||"default";
    const scope=data.workspace_scope||workspace;
    if (pageScope&&pageScope!==scope) {
      suggestionReady=false;
      suggestionControls();
      error("The active workspace changed in another tab. Reload this page to continue.");
      return;
    }
    if (!pageWorkspace) {
      pageWorkspace=workspace;
      pageScope=scope;
      if ($("mode")) {
        restoreSubmission();
        if (submission) recovery(maybeQueued);
        $("queue").disabled=false;
      }
    }
    liveEnabled=data.live;
    memberAccount=!!data.member_account;
    if ($("topic-suggestions")) {
      $("topic-suggestions").hidden=!data.topic_suggestions_enabled;
      suggestionReady=!!data.topic_suggestions;
      $("suggest-note").textContent=suggestionReady
        ? "Uses one Gemini text request, which may incur a charge. It won’t start a video."
        : "Save a channel brief and enable Gemini for this workspace in Settings.";
      suggestionControls();
    }
    const picker=$("mode");
    if(picker) {
      const keyWarning=$("generation-warning");
      if (keyWarning) {
        keyWarning.hidden=!memberAccount||liveEnabled;
        if (memberAccount&&!liveEnabled) {
          $("generation-warning-text").textContent=!data.generation_available
            ? "Live generation is not enabled for this workspace yet. You can still set up your Gemini key."
            : data.key_configured ? "Enable your Gemini key in Settings before creating a Short."
              : "Add your Gemini key in Settings before creating a Short.";
        }
      }
      if (memberAccount) {
        picker.querySelector('option[value="fixture"]')?.remove();
        const unavailable=picker.querySelector('option[value="unavailable"]');
        if (liveEnabled) unavailable?.remove();
        else if (!unavailable) {
          const entry=el("option","Live generation unavailable");
          entry.value="unavailable";
          picker.append(entry);
        }
        $("queue").disabled=locked||!liveEnabled;
        picker.disabled=!liveEnabled;
      }
      const option=picker.querySelector('option[value="live"]');
      if (data.live && !option) {
        const paid=el("option","Live Gemini · paid generation");
        paid.value="live";picker.append(paid);
        if (memberAccount) {picker.value="live";mode();}
      } else if (!data.live && option) {
        option.remove();mode();
      }
      if (memberAccount&&!liveEnabled) $("mode-note").textContent="This workspace does not use a shared API key.";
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
    $("connection").textContent=data.live?"Generation enabled":memberAccount?"Account connected":"Offline preview";
    if ($("runs")) {
      latestRuns=data.runs;
      listing($("runs"),latestRuns,false,$("runs-filter")?.value||"all");
    }
    if ($("library")) {
      const data=await req("/api/library");
      if ((data.workspace_scope||data.workspace_id)!==pageScope) throw Error("The active workspace changed. Reload before continuing.");
      listing($("library"),data.runs,true);
    }
    if ($("key-status")) {
      const settings=await req("/api/settings");
      $("key-status").textContent=settings.key_configured?"Configured":"Not configured";
      $("live-status").textContent=settings.live?"Enabled · explicit approval per run":"Paused · offline demos available";
      $("workspace-limits").textContent="$"+(settings.daily_cap/100).toFixed(2)+" per UTC day · $"+(settings.monthly_cap/100).toFixed(2)+" per UTC month (estimated exposure)";
    }
    if (current) render(await req("/api/runs/"+current));
  } catch (err) {
    $("connection").textContent="Connection interrupted";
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

