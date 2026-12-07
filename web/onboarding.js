"use strict";
(() => {
  const $=id=>document.getElementById(id);
  let scope=null,saving=false,workspaceSaved=false,step=0;
  const form=$("setup"),fields=$("setup-fields"),err=$("setup-error"),status=$("setup-status");
  const steps=[
    ["workspace","setup-name","Name your workspace","Use a name you’ll recognize when switching between channels or projects."],
    ["brief","setup-brief","Describe your Shorts","Tell ReelFurnace who you’re making Shorts for and what kind of stories you want to tell."],
    ["key","setup-key","Connect Gemini","You can finish setup without a key. This optional key is the default for your account. Add a workspace override later in Settings."],
  ];
  function fail(message) {
    err.textContent=message;err.hidden=!message;
  }
  function render(focus=true) {
    steps.forEach(([panel,input],index)=>{
      $(panel+"-step").hidden=index!==step;
      $(input).disabled=index!==step;
    });
    ["workspace","brief","provider"].forEach((id,index)=>$("tracker-"+id).setAttribute("aria-current",index===step?"step":"false"));
    $("setup-step").textContent="STEP "+(step+1)+" OF 3";
    $("title").textContent=steps[step][2];
    $("setup-description").textContent=steps[step][3];
    $("setup-back").hidden=step===0||workspaceSaved;
    $("setup-skip").hidden=step!==2;
    $("setup-next").textContent=step===2?"Open Studio →":"Continue →";
    if (focus) $("title").focus();
  }
  async function request(path,values) {
    const opts=values===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json",
      "X-Cutline-Intent":"studio","X-Cutline-Workspace":scope},body:JSON.stringify(values)};
    const res=await fetch(path,opts);
    if (res.status===401) {location.replace("/sign-in");throw Error("Sign in again.");}
    const json=await res.json();
    if (!res.ok) throw Error(json.error||"Couldn’t save your setup.");
    return json;
  }
  async function prepare() {
    fields.disabled=true;
    $("setup-reload").hidden=true;
    status.textContent="Loading your workspace setup…";
    fail("");
    try {
      const value=await request("/api/settings");
      if (!value.onboarding_required) {location.replace("/create");return;}
      if (typeof value.workspace_scope!=="string") throw Error("Reload to verify your account.");
      scope=value.workspace_scope;
      render(false);
      fields.disabled=false;
    } catch (error) {
      fail(error.message);
      $("setup-reload").hidden=false;
    } finally {status.textContent="";}
  }
  $("setup-reload").addEventListener("click",()=>prepare());
  $("setup-back").addEventListener("click",()=>{
    if (!saving&&!workspaceSaved&&step>0) {step-=1;fail("");render();}
  });
  $("setup-example").addEventListener("click",()=>{
    const brief=$("setup-brief");
    if (!brief.value.trim()) brief.value="Make curious, friendly science Shorts for beginners. Open with a surprising question and end with one memorable fact.";
    brief.focus();
  });
  async function finish(skip) {
    if (!scope||saving||step!==2) return;
    const name=$("setup-name").value.trim(),brief=$("setup-brief").value.trim();
    const key=skip?"":$("setup-key").value.trim();
    saving=true;fields.disabled=true;fail("");status.textContent="Saving your setup…";
    try {
      if (!workspaceSaved) {
        await request("/api/settings",{name,brief,voice:"Kore",cap:550});
        workspaceSaved=true;
      }
      if (key) await request("/api/providers/account-key",{key});
      $("setup-key").value="";
      location.replace("/create");
    } catch (error) {
      $("setup-back").hidden=workspaceSaved;
      fail(workspaceSaved?"Workspace saved. Gemini key not saved: "+error.message+" Try again or skip for now.":error.message);
    } finally {saving=false;fields.disabled=false;status.textContent="";}
  }
  $("setup-skip").addEventListener("click",()=>finish(true));
  form.addEventListener("submit",event=>{
    event.preventDefault();
    if (!scope||saving) return;
    if (step===2) return finish(false);
    const control=$(steps[step][1]);
    if (!control.value.trim()) {
      fail(step===0?"Enter a workspace name.":"Enter a brief for your Shorts.");
      control.focus();return;
    }
    step+=1;fail("");render();
  });
  void prepare();
})();
