"use strict";
(() => {
  const $ = id => document.getElementById(id);
  if ($("sign-in-error")) {
    const url = new URL(location.href);
    if (url.searchParams.get("status")==="google-error") {
      const error=$("sign-in-error");
      error.textContent="Google sign-in was not completed. Try signing in again.";
      error.hidden=false;
      url.searchParams.delete("status");
      history.replaceState(null,"",url);
    }
    return;
  }
  const validWorkspace = x => x && typeof x.name === "string" && typeof x.brief === "string"
    && typeof x.voice === "string" && Number.isInteger(x.cap) && x.cap >= 400 && x.cap <= 10000;
  const dollars = cents => "$"+(cents/100).toFixed(2);
  let savedWorkspace = null;
  let loading = false;
  let saving = false;
  let signingOut = false;
  let signingOutOthers = false;
  let disconnecting = false;
  let checking = false;
  let workspaceId = null, workspaceScope = null;
  let workspaceList = [];
  let changingWorkspace = false;
  // Provider state has one writer per view. A full refresh may discover a new
  // scope, but a snapshot that raced a write cannot render over its readback.
  const providerView={active:null, snapshot:null, outcomes:new Map(), modelReady:false, reconciliation:null, revision:0, load:null, scopeFault:false, away:false, confirmation:null};
  let importing = false;

  // Keep the visible outcome available for later reading. Only the channel
  // responsible for feedback (focused field OR passive live region) announces it.
  let clearKeyDescription=()=>{};
  function describeOutcome(input,statusId) {
    clearKeyDescription();
    const tokens=()=>(input.getAttribute("aria-describedby")||"").split(/\s+/).filter(Boolean);
    if(tokens().includes(statusId))return; // Never remove an association we didn't create.
    input.setAttribute("aria-describedby",[statusId,...tokens()].join(" "));
    function clear() {
      const kept=tokens().filter(id=>id!==statusId);
      if(kept.length)input.setAttribute("aria-describedby",kept.join(" "));
      else input.removeAttribute("aria-describedby");
      input.removeEventListener("blur",clear);
      input.removeEventListener("input",clear);
      clearKeyDescription=()=>{};
    }
    input.addEventListener("blur",clear);
    input.addEventListener("input",clear);
    clearKeyDescription=clear;
  }

  function show(id, text, announce=true) {
    const region=$(id);
    const isKey=id==="account-key-status" || id==="provider-key-status";
    if(isKey)clearKeyDescription();
    region.textContent=text||"";
    if(isKey)$(id.replace("-status","-announcement")).textContent=announce?(text||""):"";
    else region.hidden=!text;
  }

  async function request(path, payload, scope=workspaceScope) {
    const options = payload===undefined ? {} : {
      method:"POST",headers:{"Content-Type":"application/json","X-Cutline-Intent":"studio"},
      body:JSON.stringify(payload),
    };
    if (payload!==undefined && scope) options.headers["X-Cutline-Workspace"]=scope;
    const response=await fetch(path,options);
    let data;
    try { data=await response.json(); }
    catch (_) { throw Error(response.status===401 ? "Your session has ended. Sign in to continue." : "The studio returned an unexpected response."); }
    if (!response.ok) {
      const error=Error(typeof data?.error==="string"?data.error:"The studio could not complete this request.");
      error.status=response.status;throw error;
    }
    return data;
  }

  function applyWorkspace(workspace) {
    savedWorkspace={...workspace};
    $("workspace-name").value=workspace.name;
    $("workspace-brief").value=workspace.brief;
    for(const name of ["audience","language","tone","guardrails","genre"]) $("workspace-"+name).value=workspace[name]||"";
    $("workspace-voice").value=workspace.voice;
    $("workspace-voice").dispatchEvent?.(new Event("reelfurnace:choice-sync"));
    $("workspace-cap").value=(workspace.cap/100).toFixed(2);
  }

  function readWorkspace() {
    const values={};
    for(const name of ["name","brief","voice","audience","language","tone","guardrails","genre"]) {
      values[name]=$("workspace-"+name).value.trim();
    }
    values.cap=Math.round(Number($("workspace-cap").value)*100);
    return values;
  }

  function workspaceDirty() {
    if (!savedWorkspace) return false;
    const values=readWorkspace();
    return Object.keys(values).some(k=>values[k]!== (savedWorkspace[k]??""));
  }

  function renderPicker(data) {
    if (typeof data?.active!=="string" || !Array.isArray(data.workspaces)) throw Error("The active workspace could not be loaded.");
    const nextScope=data.workspace_scope??data.active;
    if(typeof nextScope!=="string"||!nextScope)throw Error("The active workspace could not be verified.");
    if(workspaceScope!==null && workspaceScope!==nextScope) {
      const account=scope=>scope.slice(0,scope.lastIndexOf("/")+1);
      invalidateProviderView(account(workspaceScope)!==account(nextScope));
    }
    workspaceId=data.active;
    workspaceScope=nextScope;
    workspaceList=data.workspaces;
    const picker=$("workspace-picker");
    picker.replaceChildren(...workspaceList.map(({id,name})=>{
      const option=document.createElement("option");option.value=id;option.textContent=name;return option;
    }));
    picker.value=workspaceId;
    $("workspace-picker-controls").disabled=false;
    $("workspace-switch").disabled=true;
    show("workspace-picker-status",workspaceList.length===1 ? "1 workspace" : workspaceList.length+" workspaces");
  }

  function renderWorkspace(settings) {
    const workspace=settings.workspace;
    if (!validWorkspace(workspace)) throw Error("The workspace settings could not be loaded.");
    const voices=Array.isArray(settings.voices) ? settings.voices.filter(v=>typeof v==="string") : [];
    $("workspace-voice").replaceChildren(...Array.from(new Set([...voices,workspace.voice]),voice=>{
      const option=document.createElement("option");
      option.value=voice;option.textContent=voice;
      return option;
    }));
    applyWorkspace(workspace);
  }

  function formatDate(value) {
    const date=typeof value==="string"?new Date(value):Number.isInteger(value)?new Date(value*1000):null;
    return date&&!Number.isNaN(date.getTime())?date.toLocaleString():null;
  }

  function renderSessions(data) {
    const sessions=Array.isArray(data?.sessions)?data.sessions:[];
    $("google-sessions").hidden=!sessions.length;
    $("google-sign-out-others").hidden=!sessions.some(session=>!session.current);
    $("google-sessions-summary").textContent=sessions.length===1?"1 Google session":sessions.length+" Google sessions";
    $("google-sessions-list").replaceChildren(...sessions.map(session=>{
      const item=document.createElement("li");
      item.className="small";
      const created=formatDate(session.created_at);
      const expires=formatDate(session.expires_at);
      item.textContent=(session.current?"Current session":"Other session")
        +(created?" · Started "+created:"")+(expires?" · Expires "+expires:"");
      return item;
    }));
  }

  function renderConnections(settings) {
    if ((settings.workspace_scope||settings.workspace_id)!==workspaceScope) {
      $("youtube-channels").replaceChildren();
      $("youtube-channels").hidden=true;
      for (const id of ["youtube-connect","youtube-check","youtube-disconnect"]) $(id).hidden=true;
      show("youtube-status","The active workspace changed. Reload Settings to continue.");
      throw Error("The active workspace changed. Reload Settings to continue.");
    }
    const account=settings.account || {};
    const youtube=settings.youtube || {};
    const signedIn=account.signed_in_with_google===true;
    show("google-status",signedIn ? "Signed in with Google for this session." : account.google_configured
      ? "Google sign-in is available. You are not using a Google session now."
      : "Google sign-in is not configured on this studio.");
    $("google-sign-in").hidden=!account.google_configured||signedIn;
    $("google-sign-out").hidden=!signedIn;
    renderSessions(signedIn?account.sessions:null);

    const channels=(Array.isArray(youtube.channels) ? youtube.channels : youtube.channel ? [youtube.channel] : [])
      .filter(channel=>channel && typeof channel.id==="string" && typeof channel.title==="string");
    const list=$("youtube-channels");
    list.replaceChildren(...channels.map(channel=>{
      const item=document.createElement("li");
      item.className="channel-card";
      const title=document.createElement("strong");
      title.textContent=channel.title;
      item.append(title);
      if (typeof channel.handle==="string" && channel.handle) {
        const handle=document.createElement("span");
        handle.className="small";
        handle.textContent=channel.handle;
        item.append(handle);
      }
      const id=document.createElement("span");
      id.className="small";id.textContent="Channel ID: "+channel.id;
      item.append(id);
      return item;
    }));
    list.hidden=!channels.length;
    const signInHint=signedIn ? "" : " Sign in with Google to manage this connection.";
    const statuses={
      not_connected:"No read-only connection.",
      snapshot_only:"Channel profiles saved. Connect again to enable health checks.",
      connected:"Read-only connection available.",
      needs_reconnect:"Reconnect YouTube to restore the connection.",
      disconnect_pending:"Google did not confirm revocation yet. Select Disconnect YouTube to retry.",
    };
    const state=youtube.status || (channels.length?"snapshot_only":"not_connected");
    const checked=formatDate(youtube.checked_at);
    let status=(statuses[state]||statuses.not_connected)+signInHint;
    if (!youtube.configured && state==="not_connected") status="YouTube channel access is not configured on this studio.";
    if (state==="connected" && !channels.length) status+=" Choose Check YouTube to load the channel details.";
    if (checked) status+=" Last checked: "+checked+".";
    show("youtube-status",status);
    $("youtube-connect").hidden=!youtube.configured||!signedIn||state==="disconnect_pending"||state==="connected";
    $("youtube-connect").textContent=state==="needs_reconnect"?"Reconnect YouTube":"Connect YouTube";
    $("youtube-check").hidden=!signedIn||state!=="connected";
    $("youtube-disconnect").hidden=!signedIn||(state==="not_connected"&&!channels.length);
  }

  function renderProvider(settings) {
    show("key-status",settings.key_configured ? "Configured" : "Not configured");
    show("live-status",settings.live ? "Enabled · explicit approval per run"
      : "Unavailable for this workspace");
    const limits=Number.isInteger(settings.daily_cap)&&Number.isInteger(settings.monthly_cap)
      ? dollars(settings.daily_cap)+" per UTC day · "+dollars(settings.monthly_cap)+" per UTC month (estimated exposure)"
      : "Not available";
    show("workspace-limits",limits);
  }

  function renderModels(data) {
    const {key,account_key:accountKey,models,options}=data||{};
    const validMask=mask=>typeof mask==="string"&&/^\*{4}[A-Za-z0-9._-]{4}$/.test(mask);
    if (accountKey) {
      show("account-key-value",validMask(accountKey.masked)?accountKey.masked:accountKey.configured?"Saved · unavailable":"No account default saved");
      $("account-key-remove").hidden=!accountKey.editable||!accountKey.configured;
    }
    const sources={stored:"Configured · workspace override",account:"Configured · account default",environment:"Configured · server environment",missing:"Not configured"};
    if (key) {
      const mask=key.configured&&["stored","account"].includes(key.source)&&validMask(key.masked)?key.masked:null;
      show("key-status",!key.configured ? "Not configured" : mask ? mask+(key.source==="account"?" · Account default":" · Workspace override")
        : sources[key.source] || (key.configured?"Configured":"Not configured"));
      $("provider-key-inherit").hidden=!key.editable||!accountKey?.ready||key.policy==="inherit";
      $("provider-key-note").textContent=key.editable
        ? "Only the last four characters of a saved workspace key are shown."
        : "The server does not allow this key to be edited here.";
      $("provider-key-remove").hidden=!key.editable||!key.configured||key.source!=="stored";
    }
    let complete=true;
    for(const role of ["text","tts","video"]) {
      const select=$("provider-"+role);
      const choices=Array.isArray(options?.[role])?options[role]:[];
      select.replaceChildren(...choices
        .filter(choice=>typeof choice==="string" || typeof choice?.id==="string")
        .map(choice=>{
          const option=document.createElement("option");
          option.value=typeof choice==="string"?choice:choice.id;
          option.textContent=typeof choice==="string"?choice:choice.label||choice.id;
          return option;
        }));
      if(typeof models?.[role]==="string")select.value=models[role];
      if (!select.value) complete=false;
    }
    providerView.modelReady=complete;
  }

  const providerKinds={
    key:{field:"provider-key",status:"provider-key-status",route:"/api/providers/key"},
    account:{field:"account-key",status:"account-key-status",route:"/api/providers/account-key"},
    models:{field:"provider-model",status:"provider-model-status",route:"/api/providers"}
  };
  const scopeOf=data=>data?.workspace_scope??data?.workspace_id;
  const currentIdentity=data=>scopeOf(data)===workspaceScope && data?.workspace_id===workspaceId;
  function providerCapability(kind,verb) {
    const snap=providerView.snapshot;
    if(!snap)return false;
    if(kind==="models")return providerView.modelReady;
    const item=kind==="account"?snap.account_key:snap.key;
    if(item.editable!==true)return false;
    if(verb==="remove")return item.configured && (kind==="account"||item.source==="stored");
    if(verb==="inherit")return kind==="key" && snap.account_key.ready && item.policy!=="inherit";
    return true;
  }
  function syncProviderControls() {
    const locked=providerView.away||loading||changingWorkspace||
      (providerView.active && !providerView.active.presenting);
    for(const [kind,{field}] of Object.entries(providerKinds))
      $(field+"-controls").disabled=!!locked||!providerCapability(kind,"save");
  }
  function canAct(kind,verb) {
    return !!workspaceScope && !providerView.away && !providerView.active &&
      !loading && !changingWorkspace && providerCapability(kind,verb);
  }
  function dismissKeyConfirmation() {
    providerView.confirmation=null;
    if($("provider-key-dialog").open)$("provider-key-dialog").close();
  }
  function freezeWorkspace() {
    providerView.scopeFault=true;
    if(saving){saving=false;show("workspace-status","");}
    $("workspace-picker-controls").disabled=true;$("workspace-inputs").disabled=true;
  }
  const focusable=el=>el?.matches && !el.matches(":disabled,[hidden]") && el.getClientRects?.().length;
  function placeReload(status=null) {
    const button=$("settings-reload"),anchor=$(status||"settings-reload-home");
    if(anchor.nextElementSibling!==button)anchor.after?.(button);
    button.textContent=status?"Refresh provider settings":"Retry loading settings";
  }
  function presentOutcome(kind,message,origin,destination,owned,current) {
    const {field,status}=providerKinds[kind];
    if(owned && !loading && !changingWorkspace && !document.hidden && document.hasFocus() &&
       (document.activeElement===origin||document.activeElement===document.body) &&
       destination!==document.activeElement && focusable(destination)){
      if(kind==="models"){destination.focus();if(current())show(status,message);return;}
      show(status,message,false);describeOutcome(destination,status);destination.focus();
      if(current()&&(document.activeElement!==destination||document.hidden||!document.hasFocus())){
        clearKeyDescription();$(field+"-announcement").textContent=message;
      }
    }else show(status,message);
  }
  function discardKeyDraft(field) {
    const input=$(field);
    input.value="";input.type="password";
    input.dispatchEvent?.(new Event("reelfurnace:conceal"));
  }
  function invalidateProviderView(accountChanged) {
    placeReload();
    freezeWorkspace();show("workspace-status","");
    providerView.revision++;
    providerView.active=null;providerView.snapshot=null;providerView.modelReady=false;providerView.reconciliation=null;
    dismissKeyConfirmation();clearKeyDescription();
    providerView.outcomes.delete("key");
    if(accountChanged)providerView.outcomes.delete("account");
    discardKeyDraft("provider-key");
    show("provider-key-status","");show("provider-model-status","");
    if(accountChanged){discardKeyDraft("account-key");show("account-key-status","");}
    for(const id of ["provider-key","account-key"]){
      $(id+"-progress").hidden=true;$(id+"-controls").removeAttribute("aria-busy");
    }
    markProvidersUnverified();
  }
  function markProvidersUnverified() {
    providerView.snapshot=null;providerView.modelReady=false;
    for(const id of ["key-status","account-key-value","live-status","workspace-limits"])show(id,"Not verified");
    for(const id of ["provider-key-remove","provider-key-inherit","account-key-remove"])$(id).hidden=true;
    syncProviderControls();
  }
  function validateProviders(settings,data) {
    if(!workspaceScope||!currentIdentity(settings)||!currentIdentity(data)){
      freezeWorkspace();throw Error("The active workspace changed. Reload Settings to continue.");
    }
    const key=data?.key, account=data?.account_key;
    if(typeof settings.key_configured!=="boolean"||settings.key_configured!==key?.configured||
       typeof key?.editable!=="boolean"||typeof account?.editable!=="boolean"||
       typeof account.configured!=="boolean"||typeof account.ready!=="boolean"||
       !["stored","account","environment","missing"].includes(key.source)||
       !["override","inherit","disabled"].includes(key.policy)||typeof settings.live!=="boolean"||
       (key.source==="account"&&(key.masked??null)!==(account.masked??null))||
       (account.ready&&!account.configured)||(settings.live&&(!key.configured||key.policy==="disabled"||(key.source==="account"&&!account.ready)))||
       (key.policy==="override"&&(key.source!=="stored"||!key.configured))||
       (key.policy==="disabled"&&key.source!=="stored")||
       (key.policy==="inherit"&&(key.source==="stored"||
         (key.source==="account")!==account.configured||(key.source==="missing")===key.configured))||
       !["text","tts","video"].every(role=>typeof data.models?.[role]==="string"&&Array.isArray(data.options?.[role])))
      throw Error("The studio could not verify provider settings.");
  }
  function keyDisposition(kind,data) {
    // Only public state can disprove an earlier result. Equality, including a
    // matching suffix, never confirms that two instances are the same secret.
    const key=data.key,account=data.account_key;
    return JSON.stringify(kind==="account"?[account.configured,account.ready,account.masked??null]:
      [key.configured,key.source,key.policy,key.masked??null,key.policy==="inherit"&&account.ready]);
  }
  function displayProviders(settings,data) {
    for(const [kind,prior] of providerView.outcomes){
      if(keyDisposition(kind,data)!==prior.disposition){
        providerView.outcomes.delete(kind);
        const {status}=providerKinds[kind];
        if($(status).textContent===prior.message)show(status,"");
      }
    }
    renderProvider(settings);renderModels(data);providerView.snapshot=data;
    syncProviderControls();
  }
  async function load() {
    if(loading||saving||providerView.away)return;
    const token=providerView.load={},initialScope=workspaceScope,revision=providerView.revision,
      writer=providerView.active;
    const retry=$("settings-reload"),recovery=providerView.reconciliation;
    let ownsRetry=!!recovery && document.activeElement===retry, completed=null;
    const moved=event=>{if(event.target!==retry&&event.target!==document.body)ownsRetry=false;};
    if(ownsRetry)document.addEventListener("focusin",moved);
    const current=()=>providerView.load===token && !providerView.away;
    const mayRender=()=>current() && !providerView.active &&
      (workspaceScope!==initialScope || (!writer && revision===providerView.revision));
    clearKeyDescription();dismissKeyConfirmation();loading=true;syncProviderControls();
    for(const id of ["settings-reload","workspace-picker-controls","workspace-inputs"])$(id).disabled=true;
    show("error");
    try {
      const [settings,workspaces]=await Promise.all([request("/api/settings"),request("/api/workspaces")]);
      if(!current())return;
      const scope=scopeOf(settings);
      if(!scope||scope!==(workspaces.workspace_scope??workspaces.active)||settings.workspace_id!==workspaces.active){
        if(mayRender())freezeWorkspace();
        throw Error("The workspace changed in another tab. Reload settings to continue.");
      }
      if(providerView.scopeFault && scope===initialScope && !mayRender())return;
      renderWorkspace(settings);renderPicker(workspaces);renderConnections(settings);
      if(mayRender()){
        try {
          const data=await request("/api/providers");
          if(mayRender()){
            validateProviders(settings,data);displayProviders(settings,data);providerView.scopeFault=false;show("provider-model-status");$("settings-reload").hidden=true;
            const pending=providerView.reconciliation;
            if(pending){
              providerView.reconciliation=null;
              completed={pending,message:pending.outcome==="unknown"?"Current settings refreshed. The earlier change was not confirmed.":
                pending.outcome==="rejected"?"Current settings refreshed. The earlier change was rejected.":"Current settings refreshed."};
            }
          }
        }catch(_){
          if(mayRender()){
            markProvidersUnverified();show("provider-model-status","Provider configuration could not be verified. Reload Settings to try again.");
            $("settings-reload").hidden=false;
          }
        }
      }
      if(current()){
        $("workspace-inputs").disabled=providerView.scopeFault;
        if(providerView.scopeFault)$("workspace-picker-controls").disabled=true;
      }
    }catch(err){
      if(current()){if(mayRender())markProvidersUnverified();show("error",err.message);$("settings-reload").hidden=false;}
    }finally{
      document.removeEventListener("focusin",moved);
      if(current()){
        loading=false;syncProviderControls();retry.disabled=false;
        if(completed){
          const {pending,message}=completed,{field}=providerKinds[pending.kind];
          const destination=focusable(pending.origin)?pending.origin:$(pending.kind==="models"?"provider-text":field);
          presentOutcome(pending.kind,message,retry,destination,ownsRetry&&pending===recovery,current);
        }
        if(retry.hidden)placeReload();
        providerView.load=null;
      }
    }
  }

  const oauthStatus=new URL(location.href).searchParams.get("status");
  const callbackNotices=new Map([
    ["google-connected","Signed in with Google."],
    ["google-error","Google sign-in was not completed. Try again if you want to use Google."],
    ["youtube-connected","YouTube channel profiles updated."],
    ["youtube-error","YouTube channel details weren’t updated. If a connection is already saved, choose Check YouTube."],
  ]);
  if (callbackNotices.has(oauthStatus)) {
    show("settings-notice",callbackNotices.get(oauthStatus));
    const url=new URL(location.href);
    url.searchParams.delete("status");
    history.replaceState(null,"",url);
  }

  $("settings-reload").addEventListener("click",load);
  $("workspace-reset").addEventListener("click",()=>{
    if (!savedWorkspace||saving) return;
    applyWorkspace(savedWorkspace);
    show("error");
    show("workspace-status","Unsaved changes discarded.");
  });
  $("workspace-form").addEventListener("input",()=>show("workspace-status"));
  $("workspace-form").addEventListener("submit",async event=>{
    event.preventDefault();
    if (!savedWorkspace||saving||loading||providerView.scopeFault||providerView.away) return;
    const capInput=$("workspace-cap");
    const cap=Math.round(Number(capInput.value)*100);
    const payload=readWorkspace();
    if (!payload.name||!payload.voice||!capInput.checkValidity()||!Number.isInteger(cap)||cap<400||cap>10000) {
      show("error","Enter a workspace name, choose a voice, and set a cap from $4 to $100.");
      return;
    }
    const save=saving={scope:workspaceScope};
    const current=()=>saving===save && workspaceScope===save.scope && !providerView.scopeFault && !providerView.away;
    $("workspace-inputs").disabled=true;
    show("error");
    show("workspace-status","Saving workspace settings…");
    try {
      const saved=await request("/api/settings",payload,save.scope);
      if(!current())return;
      applyWorkspace(validWorkspace(saved?.workspace) ? saved.workspace : payload);
      const currentOption=[...$("workspace-picker").options].find(option=>option.value===workspaceId);
      if(currentOption)currentOption.textContent=savedWorkspace.name;
      show("workspace-status","Workspace settings saved.");
    } catch (err) {
      if(!current())return;
      show("workspace-status");
      show("error",err.message);
    } finally {
      if(current()){saving=false;$("workspace-inputs").disabled=false;}
    }
  });

  const switcher=$("workspace-picker");
  const workspaceDialog=$("workspace-dialog");
  let workspaceAction=null;
  switcher.addEventListener("change",()=>{$("workspace-switch").disabled=switcher.value===workspaceId;});
  function openWorkspaceDialog(action,id=null) {
    if (changingWorkspace||saving||loading) return;
    workspaceAction={action,id};
    const creating=action==="create";
    $("workspace-new-field").hidden=!creating;
    $("workspace-new-name").value="";
    $("workspace-new-name").required=creating;
    $("workspace-dialog-title").textContent=creating?"New workspace":"Switch workspace?";
    $("workspace-dialog-note").textContent=workspaceDirty()
      ? "Your unsaved edits in the current workspace will be discarded."
      : creating ? "New workspaces use your account Gemini key unless you set a workspace override."
      : "This changes the active workspace in the studio.";
    $("workspace-dialog-confirm").textContent=creating?"Create workspace":"Switch workspace";
    show("workspace-dialog-error");
    workspaceDialog.showModal();
  }
  $("workspace-create").addEventListener("click",()=>openWorkspaceDialog("create"));
  $("workspace-switch").addEventListener("click",()=>{
    if (switcher.value && switcher.value!==workspaceId) openWorkspaceDialog("switch",switcher.value);
  });
  $("workspace-dialog-cancel").addEventListener("click",()=>workspaceDialog.close());
  workspaceDialog.addEventListener("cancel",event=>{if(changingWorkspace)event.preventDefault();});
  $("workspace-dialog-form").addEventListener("submit",async event=>{
    event.preventDefault();
    if(changingWorkspace||!workspaceAction)return;
    clearKeyDescription();
    changingWorkspace=true;
    $("workspace-dialog-controls").disabled=true;
    show("workspace-dialog-error");
    try {
      const {action,id}=workspaceAction;
      if(action==="create") {
        const name=$("workspace-new-name").value.trim();
        if(!name)throw Error("Enter a workspace display name.");
        const created=await request("/api/workspaces",{name});
        const createdId=created.id??created.workspace?.id;
        if(created.active!==createdId&&typeof createdId==="string"){
          await request("/api/workspaces/switch",{id:createdId});
        }
      } else await request("/api/workspaces/switch",{id});
      location.assign("/settings");
    } catch(err){show("workspace-dialog-error",err.message);}
    finally{changingWorkspace=false;$("workspace-dialog-controls").disabled=false;}
  });

  async function updateProvider(kind,verb,payload,consent=null) {
    if(!canAct(kind,verb))return;
    if(verb==="remove" && (!consent||consent.kind!==kind||consent.scope!==workspaceScope||
       consent.revision!==providerView.revision||consent.trigger!==$(providerKinds[kind].field+"-remove")))return;
    const {field,status,route}=providerKinds[kind], fieldset=$(field+"-controls");
    const op=providerView.active={scope:workspaceScope,revision:++providerView.revision,presenting:false};
    const current=()=>providerView.active===op && workspaceScope===op.scope && !providerView.away;
    const trigger=consent?.trigger||document.activeElement;
    let needsFocus=consent?(trigger===document.activeElement||document.activeElement===document.body):
      !!fieldset.contains?.(trigger);
    const moved=event=>{if(event.target!==trigger && event.target!==document.body)needsFocus=false;};
    if(needsFocus)document.addEventListener("focusin",moved);
    const progress=kind==="models"?null:$(field+"-progress");
    clearKeyDescription();syncProviderControls();
    if(progress){
      if($(status).textContent)show(status,"");
      fieldset.setAttribute("aria-busy","true");progress.hidden=false;
    }else show(status,"Saving models…");
    function finish(message,restore=false){
      if(!current())return;
      if(progress){progress.hidden=true;fieldset.removeAttribute("aria-busy");}
      op.presenting=true;syncProviderControls();
      const input=$(kind==="models"?"provider-text":field);
      const destination=!providerView.snapshot?$("settings-reload"):
        (verb==="remove"||!focusable(trigger)?input:trigger);
      presentOutcome(kind,message,trigger,destination,restore&&needsFocus,current);
    }
    let acknowledged=false;
    try{
      const pending=request(route,payload,op.scope); // Scope and payload are fixed before fetch yields.
      const models=kind==="models"?{...payload}:null;
      if("key" in payload)delete payload.key; // Do not keep the secret in controller state.
      const receipt=await pending;
      if(!current())return;
      if(receipt?.ok!==true)throw Error("Unconfirmed provider response");
      acknowledged=true;
      const [settings,data]=await Promise.all([request("/api/settings"),request("/api/providers")]);
      if(!current())return;
      validateProviders(settings,data);
      const matches=kind==="models"?Object.entries(models).every(([key,value])=>data.models[key]===value):
        kind==="account"?data.account_key.configured===(verb==="save"):
        verb==="inherit"?data.key.policy==="inherit":
        verb==="remove"?data.key.policy==="disabled" && !data.key.configured:
        data.key.policy==="override" && data.key.source==="stored" && data.key.configured;
      if(!matches)throw Error("Readback no longer matches this action");
      displayProviders(settings,data);
      const message=kind==="models"?"Model settings saved.":verb==="inherit"?(data.key.source==="account"&&data.account_key.ready?"Using the account default.":"Set to inherit. No usable account default is available."):
        verb==="remove"?"Gemini key removed.":"Gemini key saved.";
      providerView.reconciliation=null;finish(message,true);
      if(current()&&kind!=="models")providerView.outcomes.set(kind,{message,disposition:keyDisposition(kind,data)});
    }catch(err){
      if(!current())return;
      // Never infer failure from a lost acknowledgement, replay a write, or echo raw key errors.
      const rejected=!acknowledged && [400,401,403,409].includes(err.status);
      const recheck=!rejected||err.status!==400;
      if(recheck){
        if(!acknowledged&&[401,403,409].includes(err.status))freezeWorkspace();
        const origin=verb==="remove"||!fieldset.contains?.(trigger)?null:trigger;
        providerView.reconciliation={kind,status,origin,outcome:acknowledged?"accepted":rejected?"rejected":"unknown"};
        markProvidersUnverified();placeReload(status);$("settings-reload").hidden=false;
      }
      finish(acknowledged?"Saved. Reload Settings to refresh the displayed status.":
        rejected?(recheck?"The studio rejected this change. Reload Settings to verify your account and workspace.":"The studio rejected this change. Check the settings and try again."):
        "The studio could not confirm the change. Reload Settings before trying again.",true);
    }finally{
      if(trigger)document.removeEventListener("focusin",moved);
      if(current()){providerView.active=null;syncProviderControls();}
    }
  }
  for(const kind of ["account","key"]){
    const {field,status}=providerKinds[kind];
    $(field+"-form").addEventListener("submit",event=>{
      event.preventDefault();if(!canAct(kind,"save"))return;
      const key=$(field).value.trim();discardKeyDraft(field);
      if(!key){show(status,"Enter a Gemini API key.");return;}
      void updateProvider(kind,"save",{key});
    });
  }
  $("provider-key-inherit").addEventListener("click",()=>void updateProvider("key","inherit",{inherit:true}));
  const keyDialog=$("provider-key-dialog");
  function confirmKeyRemoval(kind){
    if(!canAct(kind,"remove")||keyDialog.open)return;
    const trigger=$(providerKinds[kind].field+"-remove");
    providerView.confirmation=Object.freeze({kind,scope:workspaceScope,revision:providerView.revision,trigger});
    $("provider-key-dialog-title").textContent=kind==="account"?"Remove the account default?":"Remove this workspace override?";
    $("provider-key-dialog-note").textContent=kind==="account"
      ?"Workspaces using this default won’t be able to start new Shorts. Workspace overrides and existing runs are unchanged."
      :"This workspace won’t be able to start new Shorts until you save a key or choose the account default. Existing runs are unchanged.";
    keyDialog.showModal();
  }
  $("provider-key-remove").addEventListener("click",()=>confirmKeyRemoval("key"));
  $("account-key-remove").addEventListener("click",()=>confirmKeyRemoval("account"));
  $("provider-key-cancel").addEventListener("click",dismissKeyConfirmation);
  keyDialog.addEventListener("close",()=>{if(!keyDialog.open)providerView.confirmation=null;});
  $("provider-key-confirm").addEventListener("click",()=>{
    const consent=providerView.confirmation;
    if(!keyDialog.open||!consent)return;
    dismissKeyConfirmation();
    void updateProvider(consent.kind,"remove",{remove:true},consent);
  });
  $("provider-model-form").addEventListener("submit",event=>{
    event.preventDefault();
    void updateProvider("models","save",Object.fromEntries(["text","tts","video"].map(role=>[role,$("provider-"+role).value])));
  });

  $("google-sign-out").addEventListener("click",async()=>{
    if (signingOut) return;
    signingOut=true;
    $("google-sign-out").disabled=true;
    show("error");
    try {
      await request("/api/auth/sign-out",{});
      location.assign("/sign-in");
    } catch (err) { show("error",err.message); }
    finally { signingOut=false;$("google-sign-out").disabled=false; }
  });

  const sessionDialog=$("session-dialog");
  $("google-sign-out-others").addEventListener("click",()=>{
    show("session-dialog-error");sessionDialog.showModal();
  });
  $("session-dialog-cancel").addEventListener("click",()=>sessionDialog.close());
  sessionDialog.addEventListener("cancel",event=>{if(signingOutOthers)event.preventDefault();});
  $("session-dialog-confirm").addEventListener("click",async()=>{
    if(signingOutOthers)return;
    signingOutOthers=true;$("session-dialog-confirm").disabled=true;$("session-dialog-cancel").disabled=true;
    show("session-dialog-error");
    try {
      const result=await request("/api/auth/sign-out-others",{});
      sessionDialog.close();
      show("settings-notice",result.revoked===0?"No other Google sessions were active."
        : result.revoked===1?"Signed out one other Google session."
        :"Signed out other Google sessions.");
      try { renderConnections(await request("/api/settings")); } catch (_) { $("settings-reload").hidden=false; }
    } catch(err) { show("session-dialog-error",err.message); }
    finally { signingOutOthers=false;$("session-dialog-confirm").disabled=false;$("session-dialog-cancel").disabled=false; }
  });

  const youtubeConsent=$("youtube-consent-dialog");
  $("youtube-connect").addEventListener("click",()=>{
    if (importing||checking||disconnecting) return;
    show("youtube-consent-error");
    youtubeConsent.showModal();
  });
  $("youtube-consent-cancel").addEventListener("click",()=>youtubeConsent.close());
  youtubeConsent.addEventListener("cancel",event=>{if(importing)event.preventDefault();});
  $("youtube-consent-confirm").addEventListener("click",async()=>{
    if (importing||checking||disconnecting) return;
    importing=true;
    const button=$("youtube-consent-confirm"),cancel=$("youtube-consent-cancel");
    const label=button.textContent;
    button.disabled=true;
    cancel.disabled=true;
    button.textContent="Opening Google…";
    show("youtube-consent-error");
    try {
      const data=await request("/auth/youtube/start",{consent:"youtube-readonly-v1"});
      let target;
      try { target=new URL(data?.url); } catch (_) {}
      if (target?.origin!=="https://accounts.google.com"||target.username||target.password) {
        throw Error("The studio did not return an expected Google authorization URL.");
      }
      location.assign(target.href);
    } catch (err) {
      show("youtube-consent-error",err.message);
      importing=false;
      button.disabled=false;
      cancel.disabled=false;
      button.textContent=label;
      button.focus();
    }
  });

  window.addEventListener("pagehide",()=>{
    providerView.away=true;providerView.load=null;loading=false;
    invalidateProviderView(true);
  });
  window.addEventListener("pageshow",event=>{
    if(!event.persisted)return;
    providerView.away=false;void load();
    if(!importing)return;
    importing=false;
    const button=$("youtube-consent-confirm");
    button.disabled=$("youtube-consent-cancel").disabled=false;
    button.textContent="Agree and continue to Google";
  });

  $("youtube-check").addEventListener("click",async()=>{
    if(checking)return;
    checking=true;
    $("youtube-check").disabled=true;
    show("error");
    show("settings-notice","Checking YouTube channel access…");
    try {
      await request("/api/youtube/check",{});
      const settings=await request("/api/settings");
      renderConnections(settings);
      show("settings-notice",settings.youtube?.status==="connected"
        ?"YouTube connection checked.":"Connection status updated. See YouTube settings below.");
    } catch(err){
      show("settings-notice");show("error",err.message);
      try { renderConnections(await request("/api/settings")); } catch (_) {}
    }
    finally{checking=false;$("youtube-check").disabled=false;}
  });

  const dialog=$("disconnect-dialog");
  $("youtube-disconnect").addEventListener("click",()=>{
    show("disconnect-error");
    dialog.showModal();
  });
  $("disconnect-cancel").addEventListener("click",()=>dialog.close());
  dialog.addEventListener("cancel",event=>{if(disconnecting)event.preventDefault();});
  $("disconnect-confirm").addEventListener("click",async()=>{
    if (disconnecting) return;
    disconnecting=true;
    $("disconnect-confirm").disabled=true;
    $("disconnect-cancel").disabled=true;
    show("disconnect-error");
    try {
      await request("/api/youtube/disconnect",{});
    } catch (err) {
      show("disconnect-error",err.message);
      try { renderConnections(await request("/api/settings")); } catch (_) {}
      return;
    } finally {
      disconnecting=false;
      $("disconnect-confirm").disabled=false;
      $("disconnect-cancel").disabled=false;
    }
    dialog.close();
    try {
      const settings=await request("/api/settings");
      renderConnections(settings);
      show("settings-notice",settings.youtube?.status==="disconnect_pending"
        ?"Revocation could not be confirmed by Google. Retry Disconnect YouTube."
        :"YouTube disconnected. Your existing Shorts were not changed.");
    } catch (_) {
      show("settings-notice","Reload Settings to see the latest YouTube connection state.");
      $("settings-reload").hidden=false;
    }
    if (!$("youtube-connect").hidden) $("youtube-connect").focus();
  });
  void load();
})();
