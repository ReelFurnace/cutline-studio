"use strict";
const $ = id => document.getElementById(id);
const names = { queued:"Queued",running:"Generating",hold:"Needs attention",review:"Ready to review",approved:"Approved",
  ready:"Ready",dispatching:"Submitting",accepted:"Accepted by provider",done:"Saved",uncertain:"Reconciliation needed",
  retryable:"Can retry",rejected:"Failed at provider" };
let liveEnabled = false;
const current = /^\/runs\/([0-9a-f-]+)$/.exec(location.pathname)?.[1] || null;
let preview = null, locked = false, polling = false, submission = null;
const controls = new Set();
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
  const result=await fetch(url,data===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json","X-Cutline-Intent":"studio"},body:JSON.stringify(data)});
  const response=await result.json();
  if (!result.ok) throw Error(response.error||"The studio could not complete the request.");
  return response;
}
function mode() {
  const live=$("mode").value==="live";
  $("approval").hidden=!live;
  $("mode-note").textContent=live?"Uses the studio’s configured Gemini key for script, narration and full-motion clips. The timeline is measured from narration before motion clips are purchased.":"The demo uses a built-in science example and locally generated sample visuals. It does not call AI providers.";
  $("voice").disabled=!live;
}
$("mode")?.addEventListener("change",mode);
if ($("mode")) mode();
$("new")?.addEventListener("submit",async event => {
  event.preventDefault();
  if (locked) return;
  const live=$("mode").value==="live";
  if (live&&!$("confirm").checked) { error("Authorize this run’s spend before starting.");return; }
  locked=true;
  $("queue").disabled=true;
  error();
  try {
    const payload={topic:$("topic").value,voice:$("voice").value,mode:$("mode").value,
      cap:live?Math.round(Number($("cap").value)*100):0,confirmed:live&&$("confirm").checked};
    const signature=JSON.stringify(payload);
    if(submission?.signature!==signature) submission={signature,id:crypto.randomUUID()};
    const r=await req("/api/runs",{...payload,request_id:submission.id});
    submission=null;
    $("confirm").checked=false;
    location.assign("/runs/"+r.id);
  } catch (err) { error(err.message); }
  finally { locked=false;$("queue").disabled=false; }
});
function action(label,id,verb) {
  const b=el("button",label,"secondary"), key=id+verb;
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
  const button=el("button","Review paid replacement","secondary");
  button.type="button";
  button.onclick=()=>{
    const key=data.id+"replace";
    if(controls.has(key)) return;
    $("replacement-quote").textContent="Up to $"+(failed.ceiling/100).toFixed(2)+" to replace "+failed.name+". Earlier provider charges still count. All other saved outputs are kept.";
    $("replace-confirm").onclick=async()=>{
      if(controls.has(key)) return;
      controls.add(key);$("replace-confirm").disabled=true;
      error();
      try {
        await req("/api/runs/"+data.id+"/replace",{ceiling:failed.ceiling,confirmed:true});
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
  $("run-title").textContent=data.mode==="fixture"?"Offline demo":data.topic;
  const summary=el("div");
  summary.append(el("span",names[data.state],"badge"));
  if (data.mode==="live")
    summary.append(el("p","Reserved or estimated exposure: $"+(data.exposure/100).toFixed(2)+" of $"+(data.cap/100).toFixed(2)+". This is not a provider invoice.","small"));
  if (data.public_error) summary.append(el("p",data.public_error,"notice"));
  const steps=el("ul",null,"steps");
  for (const s of data.steps) {
    const li=el("li");
    const name=s.name[0].toUpperCase()+s.name.slice(1);
    li.append(el("span",name),el("span",names[s.state]||s.state,"small"));
    steps.append(li);
  }
  const ready=["review","approved"].includes(data.state);
  const top=el("div");
  top.append(summary);
  if (ready) {
    if (!preview) {
      preview=el("video");preview.controls=true;preview.playsInline=true;preview.preload="metadata";
      preview.src="/api/runs/"+data.id+"/video";
      const track=el("track");
      track.kind="captions";track.label="English";track.srclang="en";track.src="/api/runs/"+data.id+"/captions";
      preview.append(track);
    }
  } else preview=null;
  const bottom=el("div");
  const buttons=el("div",null,"buttons");
  if (ready) {
    const download=el("a","Download MP4","link-button");
    download.href="/api/runs/"+data.id+"/video";download.download="cutline-"+data.id.slice(0,8)+".mp4";
    buttons.append(download);
    if(data.state==="review") buttons.append(action("Approve Short",data.id,"approve"));
  }
  if (data.state==="hold"&&(data.mode!=="live"||liveEnabled)&&!data.steps.some(x=>["uncertain","dispatching","rejected"].includes(x.state)))
    if(!data.retired_provider)buttons.append(action("Resume saved run",data.id,"resume"));
  if(data.state==="hold"&&liveEnabled&&!data.steps.some(x=>["uncertain","dispatching","accepted"].includes(x.state))) {
    const failed=data.replacement;
    if(failed) buttons.append(offerReplacement(data,failed));
  }
  if(buttons.childElementCount) bottom.append(buttons);
  if(steps.childElementCount) bottom.append(steps);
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
function listing(list,runs,finished) {
  if (!runs.length) {
    const item=el("li",finished?"No verified exports yet.":"No Shorts yet.","small");
    const start=el("a","Create a Short");start.href="/create";item.append(start);
    list.replaceChildren(item);
    return;
  }
  list.replaceChildren(...runs.map(run=>{
    const li=el("li"), name=el("a",run.mode==="fixture"?"Offline science demo":run.topic);
    name.href="/runs/"+run.id;
    li.append(name,el("span",names[run.state],"badge"));
    if (finished) {
      const link=el("a","Download MP4","small");
      link.href="/api/runs/"+run.id+"/video";link.download="cutline-"+run.id.slice(0,8)+".mp4";
      li.append(link);
    }
    return li;
  }));
}
async function refresh() {
  if (polling) return;
  polling=true;
  try {
    const data=await req("/api/runs");
    liveEnabled=data.live;
    const picker=$("mode");
    if(picker) {
      const option=picker.querySelector('option[value="live"]');
      if (data.live && !option) {
        const paid=el("option","Live Gemini · paid generation");
        paid.value="live";picker.append(paid);
      } else if (!data.live && option) {
        option.remove();mode();
      }
      const voice=$("voice");
      if (data.voices.length!==voice.options.length)
        voice.replaceChildren(...data.voices.map(v=>el("option",v)));
    }
    $("connection").textContent=data.live?"Private · live enabled":"Private · offline mode";
    if ($("runs")) listing($("runs"),data.runs,false);
    if ($("library")) listing($("library"),(await req("/api/library")).runs,true);
    if ($("key-status")) {
      const settings=await req("/api/settings");
      $("key-status").textContent=settings.key_configured?"Configured":"Not configured";
      $("live-status").textContent=settings.live?"Enabled · explicit approval per run":"Paused · offline demos available";
      $("workspace-limits").textContent="$"+(settings.daily_cap/100).toFixed(2)+" per UTC day · $"+(settings.monthly_cap/100).toFixed(2)+" per UTC month (estimated exposure)";
    }
    if (current) render(await req("/api/runs/"+current));
  } catch (err) {
    $("connection").textContent="Connection interrupted";
    if (!$("run-detail")?.querySelector("video")) error(err.message);
  }
  finally {polling=false;}
}
void refresh();if (current || $("runs")) setInterval(()=>{if(!document.hidden)void refresh();},2200);
