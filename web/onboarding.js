"use strict";
(() => {
  const $ = id => document.getElementById(id);
  let scope=null, saving=false;
  const form=$("setup"), fields=$("setup-fields"), err=$("setup-error"), status=$("setup-status");
  function fail(message) {
    err.textContent=message;
    err.hidden=!message;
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
  form.addEventListener("submit",async event => {
    event.preventDefault();
    if (!scope||saving) return;
    const name=$("setup-name").value.trim(),brief=$("setup-brief").value.trim();
    const key=event.submitter?.id==="setup-skip" ? "" : $("setup-key").value.trim();
    if (!name||!brief) {fail("Enter a workspace name and a channel brief.");return;}
    saving=true;fields.disabled=true;fail("");status.textContent="Saving your workspace…";
    try {
      await request("/api/settings",{name,brief,voice:"Kore",cap:550});
      if (key) {
        try { await request("/api/providers/key",{key}); }
        catch (error) {
          fail("Workspace saved. The Gemini key wasn’t saved: "+error.message+" Fix it or clear the field to continue.");
          return;
        }
      }
      $("setup-key").value="";
      location.replace("/create");
    } catch (error) {fail(error.message);}
    finally {saving=false;fields.disabled=false;status.textContent="";}
  });
})();
