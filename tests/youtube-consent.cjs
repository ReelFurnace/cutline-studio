// Exercise the production Settings controller with DOM elements and all I/O stubbed.
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const settingsHtml=fs.readFileSync("web/settings.html","utf8");
const ids=[...settingsHtml.matchAll(/\bid="([^"]+)"/g)].map(match=>match[1]);

function element(){
  return {
    value:"", hidden:false, disabled:false, open:false, handlers:{},
    addEventListener(name,handler){ this.handlers[name]=handler; },
    replaceChildren(){},
    showModal(){ this.open=true; },
    close(){ this.open=false; },
    focus(){ this.focused=true; },
  };
}

(async()=>{
  const nodes=Object.fromEntries(ids.map(id=>[id,element()]));
  // Real add/remove listener identity and dispatch semantics, like a browser
  // Document. Individual controls below retain the small explicit click harness.
  const document=Object.assign(new EventTarget(),{getElementById:id=>nodes[id],createElement:element});
  const window=element();
  const attempts=[];
  let reply;
  let redirected=false;
  const workspace={name:"Science",brief:"Astronomy short",voice:"Kore",cap:450};
  const fetch=(url,options)=>{
    if(url==="/auth/youtube/start"){
      attempts.push(options);
      return new Promise(resolve=>{reply=resolve;});
    }
    const fixtures={
      "/api/settings":{workspace,workspace_id:"default",workspace_scope:"test-scope",
        key_configured:false,live:false,daily_cap:2000,monthly_cap:18000,voices:["Kore"],
        account:{signed_in_with_google:true},youtube:{configured:true}},
      "/api/workspaces":{active:"default",workspace_scope:"test-scope",workspaces:[{id:"default",...workspace}]},
      "/api/providers":{workspace_id:"default",workspace_scope:"test-scope",
        key:{configured:false,editable:true,source:"missing",policy:"inherit",masked:null},
        account_key:{configured:false,editable:true,ready:false,masked:null},
        models:{text:"fixture-text",tts:"fixture-voice",video:"fixture-video"},
        options:{text:["fixture-text"],tts:["fixture-voice"],video:["fixture-video"]}},
    };
    assert(Object.hasOwn(fixtures,url),"Unexpected request: "+url);
    return Promise.resolve(Response.json(fixtures[url]));
  };
  vm.runInNewContext(fs.readFileSync("web/settings.js","utf8"),{document,window,URL,fetch,
    location:{href:"https://fixture.invalid/settings",assign(){redirected=true;}}});
  await new Promise(resolve=>setImmediate(resolve));
  const connect=nodes["youtube-connect"],dialog=nodes["youtube-consent-dialog"];
  const cancel=nodes["youtube-consent-cancel"],confirm=nodes["youtube-consent-confirm"];
  assert.equal(nodes["key-status"].textContent,"Not configured");
  assert.equal(nodes["settings-reload"].hidden,true);
  for(const id of ["workspace-inputs","account-key-controls","provider-key-controls","provider-model-controls"])
    assert.equal(nodes[id].disabled,false,id+" must be enabled before consent");
  assert.equal(connect.hidden,false);
  connect.handlers.click();
  assert(dialog.open);
  assert.equal(attempts.length,0);
  cancel.handlers.click();
  assert.equal(dialog.open,false);
  connect.handlers.click();
  const pending=confirm.handlers.click();
  assert(confirm.disabled && cancel.disabled);
  let blocked=false;
  dialog.handlers.cancel({preventDefault(){blocked=true;}});
  assert(blocked);
  await confirm.handlers.click();
  assert.equal(attempts.length,1);
  assert.deepEqual(JSON.parse(attempts[0].body),{consent:"youtube-readonly-v1"});
  assert.equal(attempts[0].headers["X-Cutline-Workspace"],"test-scope");
  reply(Response.json({error:"Offline fixture: Google unavailable."},{status:502}));
  await pending;
  assert.equal(nodes["youtube-consent-error"].textContent,"Offline fixture: Google unavailable.");
  assert(!confirm.disabled && !cancel.disabled && dialog.open && confirm.focused);
  assert.equal(redirected,false);
  console.log("PASS: YouTube Settings consent requires an explicit click and recovers from a failed handoff.");
})().catch(error=>{console.error(error);process.exitCode=1;});
