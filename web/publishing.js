"use strict";
(() => {
  const $=id=>document.getElementById(id);
  const statusNames={scheduled:"Scheduled for dry run",simulated:"Simulated · not published",
    cancelled:"Cancelled",blocked:"Blocked · no video uploaded"};
  const validId=/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
  let workspaceId=null;
  let pending=null;
  let storageKey=null;
  let busy=false;
  let loaded=false;
  let mode=null;
  let runNames=new Map();

  function show(id,text) { $(id).textContent=text||"";$(id).hidden=!text; }
  function option(value,text) {
    const node=document.createElement("option");node.value=value;node.textContent=text;return node;
  }
  function localValue(date) {
    const pad=n=>String(n).padStart(2,"0");
    return date.getFullYear()+"-"+pad(date.getMonth()+1)+"-"+pad(date.getDate())+"T"+pad(date.getHours())+":"+pad(date.getMinutes());
  }
  function formatTime(value) {
    const date=new Date(value);
    return Number.isNaN(date.getTime())?"Time unavailable":date.toLocaleString();
  }

  async function request(path, payload) {
    const headers={};
    if (workspaceId) headers["X-Cutline-Workspace"]=workspaceId;
    if (payload!==undefined) Object.assign(headers,{"Content-Type":"application/json","X-Cutline-Intent":"studio"});
    const response=await fetch(path,payload===undefined ? {headers} : {method:"POST",headers,body:JSON.stringify(payload)});
    let data;
    try { data=await response.json(); }
    catch (_) { throw Error("The studio returned an unexpected response."); }
    if (!response.ok) {
      const error=Error(typeof data?.error==="string"?data.error:"The studio could not complete the request.");
      error.status=response.status;
      throw error;
    }
    return data;
  }

  function restorePending() {
    storageKey="reelfurnace.publishing.v1:"+workspaceId;
    const raw=sessionStorage.getItem(storageKey);
    if (!raw) return;
    const value=JSON.parse(raw);
    if (!validId.test(value?.request_id)||!validId.test(value?.run_id)||typeof value.scheduled_at!=="string"
      || Number.isNaN(new Date(value.scheduled_at).getTime())
      || (value.channel_id!==undefined&&typeof value.channel_id!=="string")) {
      sessionStorage.removeItem(storageKey);
      return;
    }
    pending=value;
    $("publishing-retry").hidden=!pending;
  }

  function storePending(value) {
    if (value) sessionStorage.setItem(storageKey,JSON.stringify(value));
    else sessionStorage.removeItem(storageKey);
    pending=value;
    $("publishing-retry").hidden=!pending;
  }

  function renderConnection(settings) {
    const youtube=settings?.youtube||{};
    const channels=Array.isArray(youtube.channels)?youtube.channels:youtube.channel?[youtube.channel]:[];
    const name=typeof youtube.channel?.title==="string"?youtube.channel.title:null;
    show("publishing-status",youtube.status==="needs_reconnect"
      ? "Reconnect YouTube in Settings to check your channel."
      : youtube.status==="disconnect_pending"
        ? "YouTube revocation is pending. Manage the connection in Settings."
        : youtube.status==="connected"||channels.length
          ? name?"Read-only channel: "+name+".":"A read-only channel profile is available."
          : "No read-only YouTube connection found.");
    $("publishing-channel").replaceChildren(option("","No channel"),
      ...(youtube.status==="connected" ? channels : []).filter(channel=>typeof channel?.id==="string"&&typeof channel.title==="string")
        .map(channel=>option(channel.id,channel.title)));
  }

  function renderSchedules(schedules) {
    if (!Array.isArray(schedules)) throw Error("Schedules could not be loaded.");
    const list=$("publishing-schedules");
    list.replaceChildren(...schedules.map(item=>{
      const li=document.createElement("li");li.className="channel-card";
      const title=document.createElement("strong");
      title.textContent=item.title||item.topic||runNames.get(item.run_id)||"Approved Short";
      const state=item.state;
      const info=document.createElement("span");
      info.className="small";
      info.textContent=(statusNames[state]||"Status unavailable")+" · "+formatTime(item.scheduled_at);
      li.append(title,info);
      if (state==="blocked"&&typeof item.reason==="string") {
        const explanation=document.createElement("span");
        explanation.className="small";
        explanation.textContent=item.reason;
        li.append(explanation);
      }
      if (state==="scheduled"&&validId.test(item.id)) {
        const btn=document.createElement("button");
        btn.type="button";btn.className="secondary";btn.textContent="Cancel dry run";
        btn.addEventListener("click",()=>void cancelSchedule(item.id,btn));li.append(btn);
      }
      return li;
    }));
    show("publishing-empty",schedules.length?"":"No dry runs scheduled yet.");

  }

  async function refreshSchedules() {
    const response=await request("/api/publishing");
    if (response.workspace_id!==workspaceId) {
      mode=null;
      loaded=false;
      $("publishing-controls").disabled=true;
      $("publishing-schedules").replaceChildren();
      throw Error("Workspace changed in another tab. Reload before scheduling anything.");
    }
    if (response.mode!=="dry_run") throw Error("The dry-run scheduler is not available.");
    mode=response.mode;
    renderSchedules(response.schedules);
  }

  async function cancelSchedule(id,button) {
    if(busy||mode!=="dry_run")return;
    busy=true;button.disabled=true;
    show("error");
    try {
      await request("/api/publishing/"+id+"/cancel",{});
      await refreshSchedules();
      show("publishing-notice","Dry run cancelled.");
    } catch(err){show("error",err.message);}
    finally{busy=false;button.disabled=false;}
  }

  $("publishing-timezone").textContent="Times are entered in "+(Intl.DateTimeFormat().resolvedOptions().timeZone||"your local time zone")+".";
  $("publishing-reload").addEventListener("click",async ()=>{
    if(busy||!loaded)return;
    busy=true;$("publishing-reload").disabled=true;
    show("error");
    try { await refreshSchedules(); }
    catch(err){show("error",err.message);}
    finally{busy=false;$("publishing-reload").disabled=false;}
  });
  $("publishing-form").addEventListener("submit",async event=>{
    event.preventDefault();
    if(busy||!loaded||mode!=="dry_run")return;
    const run_id=$("publishing-run").value;
    const channel=$("publishing-channel").value;
    const value=$("publishing-date").value;
    const date=new Date(value);
    show("error");
    if(!validId.test(run_id)||Number.isNaN(date.getTime())||localValue(date)!==value){
      show("error","Choose an approved Short and a valid local time.");return;
    }
    const payload={run_id,scheduled_at:date.toISOString(),...(channel?{channel_id:channel}:{})};
    if(pending&&(pending.run_id!==payload.run_id||pending.scheduled_at!==payload.scheduled_at||pending.channel_id!==payload.channel_id)){
      show("error","Check the previous schedule, or retry it with the same Short, channel, and time.");return;
    }
    if(date.getTime()<=Date.now()&&!pending){
      show("error","Choose a time in the future.");return;
    }
    await submitSchedule(payload);
  });

  $("publishing-retry").addEventListener("click",async()=>{
    if(!pending||busy||!loaded||mode!=="dry_run")return;
    show("error");
    await submitSchedule(pending);
  });

  async function submitSchedule(payload) {
    busy=true;$("publishing-controls").disabled=true;
    const fresh=!pending;
    try {
      if(fresh) storePending({...payload,request_id:crypto.randomUUID()});
      await request("/api/publishing",pending);
      storePending(null);
      show("publishing-notice","Dry run scheduled. No video will be uploaded.");
      try { await refreshSchedules(); } catch (_) { show("error","The dry run was scheduled. Select Check schedule to refresh the list."); }
    } catch(err){
      if (fresh&&pending&&[400,401,403,409].includes(err.status)) {
        try { storePending(null); } catch (_) {}
        show("error",err.message);
      } else if(pending) {
        show("publishing-notice","The request might have arrived. Check the schedule, or retry the pending request with its original ID.");
        if([400,401,403,409].includes(err.status)) show("error",err.message);
      } else show("error","The browser couldn’t remember this request safely. Check the schedule before trying again.");
    } finally{busy=false;$("publishing-controls").disabled=!loaded;}
  }

  async function init() {
    try {
      const workspaces=await request("/api/workspaces");
      if(typeof workspaces.active!=="string")throw Error("Could not load the active workspace.");
      workspaceId=workspaces.active;
      const workspace=workspaces.workspaces?.find(item=>item.id===workspaceId);
      show("publishing-workspace",workspace?.name?"Workspace: "+workspace.name:"");
      const [settings,library]=await Promise.all([request("/api/settings"),request("/api/library")]);
      if(settings.workspace_id!==workspaceId||library.workspace_id!==workspaceId) {
        throw Error("Workspace changed in another tab. Reload before scheduling anything.");
      }
      const approved=(Array.isArray(library?.runs)?library.runs:[]).filter(run=>run.state==="approved"&&validId.test(run.id));
      runNames=new Map(approved.map(run=>[run.id,run.topic||"Approved Short"]));
      $("publishing-run").replaceChildren(option("",approved.length?"Choose a Short":"No approved Shorts"),...approved.map(run=>option(run.id,runNames.get(run.id))));
      renderConnection(settings);
      try { restorePending(); }
      catch (_) { show("error","This tab could not recover a pending schedule. Check the schedule before submitting again."); }
      if (pending) {
        $("publishing-run").value=pending.run_id;
        $("publishing-channel").value=pending.channel_id||"";
        $("publishing-date").value=localValue(new Date(pending.scheduled_at));
        show("publishing-notice","A previous request may already be scheduled. Check the schedule or retry the same details.");
      }
      await refreshSchedules();
      loaded=true;
      $("publishing-controls").disabled=false;
    } catch (err) {
      show("error",err.message);
      show("publishing-status","Could not check the connection. You can still download a finished Short.");
    }
  }
  void init();
})();
