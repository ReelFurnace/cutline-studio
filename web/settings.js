"use strict";
(() => {
  const $ = id => document.getElementById(id);
  if ($("sign-in-error")) {
    const url = new URL(location.href);
    if (url.searchParams.get("status")==="google-error") {
      const error=$("sign-in-error");
      error.textContent="Google sign-in was not completed. Try again with the studio’s owner account, or use the owner password.";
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
  let disconnecting = false;
  let importing = false;

  function show(id, text) {
    $(id).textContent=text||"";
    $(id).hidden=!text;
  }

  async function request(path, payload) {
    const options = payload===undefined ? {} : {
      method:"POST",headers:{"Content-Type":"application/json","X-Cutline-Intent":"studio"},
      body:JSON.stringify(payload),
    };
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
    $("workspace-voice").value=workspace.voice;
    $("workspace-cap").value=(workspace.cap/100).toFixed(2);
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

  function renderConnections(settings) {
    const account=settings.account || {};
    const youtube=settings.youtube || {};
    const signedIn=account.signed_in_with_google===true;
    show("google-status",signedIn ? "Signed in with Google for this session." : account.google_configured
      ? "Google sign-in is available. You are not using a Google session now."
      : "Google sign-in is not configured on this studio.");
    $("google-sign-in").hidden=!account.google_configured||signedIn;
    $("google-sign-out").hidden=!signedIn;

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
    const signInHint=signedIn ? "" : " Sign in with Google to manage saved channels.";
    show("youtube-status",channels.length
      ? (channels.length===1 ? "1 channel profile saved." : channels.length+" channel profiles saved.")+signInHint
      : youtube.configured
        ? "No channel profiles saved."+(signedIn ? "" : " Sign in with Google before importing channel profiles.")
        : "YouTube channel import is not configured on this studio.");
    $("youtube-connect").hidden=!youtube.configured||!signedIn;
    $("youtube-connect").textContent=channels.length ? "Check YouTube channels again" : "Import YouTube channels";
    $("youtube-disconnect").hidden=!channels.length||!signedIn;
  }

  function renderProvider(settings) {
    show("key-status",settings.key_configured ? "Configured" : "Not configured");
    show("live-status",settings.live ? "Enabled · explicit approval per run" : "Paused · offline demos available");
    const limits=Number.isInteger(settings.daily_cap)&&Number.isInteger(settings.monthly_cap)
      ? dollars(settings.daily_cap)+" per UTC day · "+dollars(settings.monthly_cap)+" per UTC month (estimated exposure)"
      : "Not available";
    show("workspace-limits",limits);
  }

  async function load() {
    if (loading||saving) return;
    loading=true;
    $("settings-reload").disabled=true;
    show("error");
    try {
      const settings=await request("/api/settings");
      renderWorkspace(settings);
      renderConnections(settings);
      renderProvider(settings);
      $("settings-reload").hidden=true;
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
    ["youtube-error","YouTube channel profiles were not updated. Check the permissions you granted and try again."],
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
    const payload={name:$("workspace-name").value.trim(),brief:$("workspace-brief").value.trim(),
      voice:$("workspace-voice").value,cap};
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
      show("workspace-status","Workspace settings saved.");
    } catch (err) {
      show("workspace-status");
      show("error",err.message);
    } finally {
      saving=false;
      $("workspace-inputs").disabled=false;
    }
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

  $("youtube-connect").addEventListener("click",async()=>{
    if (importing) return;
    importing=true;
    const button=$("youtube-connect");
    const label=button.textContent;
    button.disabled=true;
    button.textContent="Opening Google…";
    show("error");
    try {
      const data=await request("/auth/youtube/start",{});
      let target;
      try { target=new URL(data?.url); } catch (_) {}
      if (target?.origin!=="https://accounts.google.com"||target.username||target.password) {
        throw Error("The studio did not return an expected Google authorization URL.");
      }
      location.assign(target.href);
    } catch (err) { show("error",err.message); }
    finally { importing=false;button.disabled=false;button.textContent=label; }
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
      return;
    } finally {
      disconnecting=false;
      $("disconnect-confirm").disabled=false;
      $("disconnect-cancel").disabled=false;
    }
    dialog.close();
    $("youtube-channels").replaceChildren();
    $("youtube-channels").hidden=true;
    $("youtube-disconnect").hidden=true;
    $("youtube-connect").textContent="Import YouTube channels";
    show("youtube-status","No channel profiles saved.");
    show("settings-notice","Saved channel profiles removed. Your Google permissions and existing Shorts were not changed.");
    if (!$("youtube-connect").hidden) $("youtube-connect").focus();
    else $("youtube-status").scrollIntoView({block:"nearest"});
  });
  void load();
})();
