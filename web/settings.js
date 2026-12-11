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
  let providerBusy = false;
  let importing = false;

  function show(id, text) {
    const region=$(id);
    region.textContent=text||"";
    if (id!=="account-key-status" && id!=="provider-key-status") region.hidden=!text;
  }

  async function request(path, payload) {
    const options = payload===undefined ? {} : {
      method:"POST",headers:{"Content-Type":"application/json","X-Cutline-Intent":"studio"},
      body:JSON.stringify(payload),
    };
    if (payload!==undefined && workspaceScope) options.headers["X-Cutline-Workspace"]=workspaceScope;
    const response=await fetch(path,options);
    let data;
    try { data=await response.json(); }
    catch (_) { throw Error(response.status===401 ? "Your session has ended. Sign in to continue." : "The studio returned an unexpected response."); }
    if (!response.ok) throw Error(typeof data?.error==="string" ? data.error : "The studio could not complete this request.");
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
    workspaceId=data.active;
    workspaceScope=data.workspace_scope||workspaceId;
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
      $("account-key-controls").disabled=!accountKey.editable;
      $("account-key-remove").hidden=!accountKey.editable||!accountKey.configured;
    }
    const sources={stored:"Configured · workspace override",account:"Configured · account default",environment:"Configured · server environment",missing:"Not configured"};
    if (key) {
      const mask=key.configured&&["stored","account"].includes(key.source)&&validMask(key.masked)?key.masked:null;
      show("key-status",!key.configured ? "Not configured" : mask ? mask+(key.source==="account"?" · Account default":" · Workspace override")
        : sources[key.source] || (key.configured?"Configured":"Not configured"));
      $("provider-key-inherit").hidden=!key.editable||!accountKey?.ready||key.policy==="inherit";
      $("provider-key-controls").disabled=!key.editable;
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
    $("provider-model-controls").disabled=!complete;
  }

  async function load() {
    if (loading||saving) return;
    loading=true;
    show("key-status","Checking…");
    for(const id of ["settings-reload","workspace-picker-controls","workspace-inputs","account-key-controls","provider-key-controls","provider-model-controls"]) $(id).disabled=true;
    show("error");
    try {
      const [settings,workspaces]=await Promise.all([request("/api/settings"),request("/api/workspaces")]);
      if ((settings.workspace_scope||settings.workspace_id)!==(workspaces.workspace_scope||workspaces.active)) throw Error("The workspace changed in another tab. Reload settings to continue.");
      renderWorkspace(settings);
      renderPicker(workspaces);
      renderConnections(settings);
      renderProvider(settings);
      $("settings-reload").hidden=true;
      try {
        const data=await request("/api/providers");
        if(data.workspace_id && (data.workspace_scope||data.workspace_id)!==workspaceScope) throw Error();
        renderModels(data);
        show("provider-model-status");
      } catch (_) {
        show("provider-model-status","Provider configuration could not be loaded. Reload settings to try again.");
        $("settings-reload").hidden=false;
      }
      $("workspace-inputs").disabled=false;
    } catch (err) {
      show("error",err.message);
      $("settings-reload").hidden=false;
    } finally {
      loading=false;
      $("settings-reload").disabled=false;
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
    if (!savedWorkspace||saving||loading) return;
    const capInput=$("workspace-cap");
    const cap=Math.round(Number(capInput.value)*100);
    const payload=readWorkspace();
    if (!payload.name||!payload.voice||!capInput.checkValidity()||!Number.isInteger(cap)||cap<400||cap>10000) {
      show("error","Enter a workspace name, choose a voice, and set a cap from $4 to $100.");
      return;
    }
    saving=true;
    $("workspace-inputs").disabled=true;
    show("error");
    show("workspace-status","Saving workspace settings…");
    try {
      const saved=await request("/api/settings",payload);
      applyWorkspace(validWorkspace(saved?.workspace) ? saved.workspace : payload);
      const current=[...$("workspace-picker").options].find(option=>option.value===workspaceId);
      if(current) current.textContent=savedWorkspace.name;
      show("workspace-status","Workspace settings saved.");
    } catch (err) {
      show("workspace-status");
      show("error",err.message);
    } finally {
      saving=false;
      $("workspace-inputs").disabled=false;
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

  // Present focus before publishing completion. A hidden tab may suspend frames;
  // commit immediately there rather than holding the operation open.
  function afterFocusRender() {
    if(document.hidden || !window.requestAnimationFrame) return Promise.resolve();
    return new Promise(resolve=>{
      let frame;
      const finish=()=>{
        window.cancelAnimationFrame(frame);
        document.removeEventListener("visibilitychange",visibility);
        resolve();
      };
      const visibility=()=>{if(document.hidden)finish();};
      document.addEventListener("visibilitychange",visibility);
      frame=window.requestAnimationFrame(()=>{frame=window.requestAnimationFrame(finish);});
    });
  }
  async function updateProvider(kind,payload,statusId,removedTrigger=null) {
    if(providerBusy)return;
    providerBusy=true;
    const fieldset=$(kind==="account"?"account-key-controls":kind==="key"?"provider-key-controls":"provider-model-controls");
    // Closing the confirmation dialog normally restores its Remove button;
    // disabling its fieldset can immediately drop that focus to the document.
    const originalScope=workspaceScope;
    let needsFocus=!!removedTrigger && (document.activeElement===removedTrigger || document.activeElement===document.body);
    const moved=event=>{if(event.target!==removedTrigger && event.target!==document.body) needsFocus=false;};
    if(needsFocus) document.addEventListener("focusin",moved);
    fieldset.disabled=true;
    const progress=kind==="models"?null:$(kind==="account"?"account-key-progress":"provider-key-progress");
    if(progress){
      if($(statusId).textContent)show(statusId,"");
      fieldset.setAttribute("aria-busy","true");
      progress.hidden=false;
    } else show(statusId,"Saving models…");
    function finish(text){
      if(progress){progress.hidden=true;fieldset.removeAttribute("aria-busy");}
      show(statusId,text);
    }
    let rendered=false;
    try {
      await request(kind==="account"?"/api/providers/account-key":kind==="key"?"/api/providers/key":"/api/providers",payload);
      if(kind==="account") show("account-key-value",payload.remove?"No account default saved":"Saved");
      if(kind==="key") show("key-status",payload.remove?"Not configured":"Configured");
      try {
        const [settings,provider]=await Promise.all([request("/api/settings"),request("/api/providers")]);
        if((settings.workspace_scope||settings.workspace_id)!==workspaceScope||(provider.workspace_id && (provider.workspace_scope||provider.workspace_id)!==workspaceScope)) {
          $("account-key-controls").disabled=true;
          $("provider-key-controls").disabled=true;
          $("provider-model-controls").disabled=true;
          $("workspace-inputs").disabled=true;
          $("workspace-picker-controls").disabled=true;
          rendered=true;
          throw Error();
        }
        renderProvider(settings);
        renderModels(provider);
        rendered=true;
        const input=$(kind==="account"?"account-key":"provider-key");
        if(needsFocus && workspaceScope===originalScope && !changingWorkspace &&
           document.hasFocus() && removedTrigger.hidden &&
           (document.activeElement===removedTrigger || document.activeElement===document.body) &&
           !input.matches(":disabled") && input.getClientRects().length) {
          input.focus();
          await afterFocusRender();
        }
        if(workspaceScope!==originalScope || changingWorkspace) throw Error();
        finish(kind==="models"?"Model settings saved.":payload.inherit?"Using the account default.":payload.remove?"Gemini key removed.":"Gemini key saved.");
      } catch (_) {
        finish("Saved. Reload Settings to refresh the displayed status.");
        $("settings-reload").hidden=false;
      }
    } catch (err) {
      // Never reflect raw errors from a key submission back into the browser.
      finish(kind!=="models"?"Could not update the key. Check the value and studio settings, then try again.":err.message);
    } finally {
      if(removedTrigger) document.removeEventListener("focusin",moved);
      providerBusy=false;
      if(!rendered)fieldset.disabled=false;
    }
  }
  $("provider-key-form").addEventListener("submit",event=>{
    event.preventDefault();
    if(providerBusy)return;
    const input=$("provider-key");
    const key=input.value.trim();
    input.value="";
    if(!key){show("provider-key-status","Enter a Gemini API key.");return;}
    void updateProvider("key",{key},"provider-key-status");
  });
  $("account-key-form").addEventListener("submit",event=>{
    event.preventDefault();
    if(providerBusy)return;
    const input=$("account-key");
    const key=input.value.trim();
    input.value="";
    if(!key)return;
    void updateProvider("account",{key},"account-key-status");
  });
  $("provider-key-inherit").addEventListener("click",()=>{
    void updateProvider("key",{inherit:true},"provider-key-status");
  });
  const keyDialog=$("provider-key-dialog");
  let keyToRemove="key";
  function confirmKeyRemoval(kind) {
    keyToRemove=kind;
    $("provider-key-dialog-title").textContent=kind==="account"?"Remove the account default?":"Remove this workspace override?";
    $("provider-key-dialog-note").textContent=kind==="account"
      ?"Workspaces using this default won’t be able to start new Shorts. Workspace overrides and existing runs are unchanged."
      :"This workspace won’t be able to start new Shorts until you save a key or choose the account default. Existing runs are unchanged.";
    keyDialog.showModal();
  }
  $("provider-key-remove").addEventListener("click",()=>confirmKeyRemoval("key"));
  $("account-key-remove").addEventListener("click",()=>confirmKeyRemoval("account"));
  $("provider-key-cancel").addEventListener("click",()=>keyDialog.close());
  $("provider-key-confirm").addEventListener("click",()=>{
    keyDialog.close();
    void updateProvider(keyToRemove,{remove:true},keyToRemove==="account"?"account-key-status":"provider-key-status",
      $(keyToRemove==="account"?"account-key-remove":"provider-key-remove"));
  });
  $("provider-model-form").addEventListener("submit",event=>{
    event.preventDefault();
    void updateProvider("models",Object.fromEntries(["text","tts","video"].map(role=>[role,$("provider-"+role).value])),"provider-model-status");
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

  window.addEventListener("pageshow",event=>{
    if (!event.persisted||!importing) return;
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
