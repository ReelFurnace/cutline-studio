"use strict";
(() => {
  const $ = id => document.getElementById(id);
  let scope=null, saving=false, workspaceSaved=false, step=1;
  const form=$("setup"), fields=$("setup-fields"), err=$("setup-error"), status=$("setup-status");
  function fail(message) {
    err.textContent=message;
    err.hidden=!message;
  }
  function render() {
    $("tracker-workspace")?.setAttribute("aria-current",step===1 ? "step" : "false");
    $("tracker-provider")?.setAttribute("aria-current",step===2 ? "step" : "false");
    $("workspace-step").hidden=step!==1;
    $("key-step").hidden=step!==2;
    $("setup-step").textContent="STEP "+step+" OF 2";
    $("title").textContent=step===1 ? "Set up your workspace" : "Connect Gemini";
    $("setup-back").hidden=workspaceSaved;
    $("title").focus();
  }
  async function request(path, values) {
    const opts=values===undefined ? {} : {method:"POST",headers:{"Content-Type":"application/json",
      "X-Cutline-Intent":"studio","X-Cutline-Workspace":scope},body:JSON.stringify(values)};
    const res=await fetch(path,opts);
    if (res.status===401) {location.replace("/sign-in");throw Error("Sign in again.");}
    const json=await res.json();
    if (!res.ok) throw Error(json.error||"Couldn’t save your setup.");
    return json;
  }
  request("/api/settings").then(value=>{
    if (!value.onboarding_required) {location.replace("/create");return;}
    if (typeof value.workspace_scope!=="string") throw Error("Reload to verify your account.");
    scope=value.workspace_scope;fields.disabled=false;
  }).catch(error=>fail(error.message));
  $("setup-back").addEventListener("click",()=>{if (!saving && !workspaceSaved) {step=1;fail("");render();}});
  async function finish(skip) {
    if (!scope||saving||step!==2) return;
    const name=$("setup-name").value.trim(),brief=$("setup-brief").value.trim();
    const key=skip ? "" : $("setup-key").value.trim();
    saving=true;fields.disabled=true;fail("");status.textContent="Saving your setup…";
    try {
      if (!workspaceSaved) {
        await request("/api/settings",{name,brief,voice:"Kore",cap:550});
        workspaceSaved=true;
      }
      if (key) await request("/api/providers/key",{key});
      $("setup-key").value="";
      location.replace("/create");
    } catch (error) {
      $("setup-back").hidden=workspaceSaved;
      fail(workspaceSaved ? "Workspace saved. Gemini key not saved: "+error.message+" Try again or skip for now." : error.message);
    } finally {saving=false;fields.disabled=false;status.textContent="";}
  }
  $("setup-skip").addEventListener("click",()=>finish(true));
  form.addEventListener("submit",event => {
    event.preventDefault();
    if (!scope||saving) return;
    if (step===2) return finish(false);
    if (!$("setup-name").value.trim()||!$("setup-brief").value.trim()) {
      fail("Enter a workspace name and a channel brief.");return;
    }
    step=2;fail("");render();
  });
})();
