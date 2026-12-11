"use strict";
// The full shipped Settings script talks to a real, disposable loopback Studio.
// This minimal DOM drives its handlers; it does not measure screen-reader speech.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const origin=process.argv[2], auth=process.argv[3];
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
const node=()=>({textContent:"",value:"",hidden:false,handlers:{},children:[],attrs:{},
  getAttribute(k){return this.attrs[k]??null;},setAttribute(k,v){this.attrs[k]=v;},removeAttribute(k){delete this.attrs[k];},
  removeEventListener(t,h){if(this.handlers[t]===h)delete this.handlers[t];},
  addEventListener(t,h){this.handlers[t]=h},append(...c){this.children.push(...c)},
  replaceChildren(...c){this.children=c},showModal(){this.open=true},close(){this.open=false}});
const html=fs.readFileSync("web/settings.html","utf8");
const nodes=Object.fromEntries([...html.matchAll(/ id="([^"]+)"([^>]*)>/g)].map(m=>{
  const n=node();n.hidden=/\bhidden\b/.test(m[2]);n.hasAttribute=name=>m[2].split(/\s+/).includes(name);
  return [m[1],n];
}));
for (const id of ["account-key-status","provider-key-status"]) {
  assert.ok(nodes[id].hasAttribute("data-live-feedback"));assert.equal(nodes[id].hidden,false);
  assert.doesNotMatch(html,new RegExp('id="'+id+'"[^>]*(?:role="status"|aria-live)'));
  assert.match(html,new RegExp('id="'+id.replace("-status","-announcement")+'"[^>]*role="status"[^>]*aria-live="polite"[^>]*aria-atomic="true"'));
  Object.defineProperty(nodes[id],"hidden",{get:()=>false,set(){throw Error("Live feedback visibility must not toggle");}});
}
const listeners=new Set(), visibilityListeners=new Set(),body=node();
const doc={getElementById:id=>nodes[id],createElement:node,body,activeElement:body,
  hasFocus:()=>true,addEventListener:(event,fn)=>(event==="focusin"?listeners:visibilityListeners).add(fn),removeEventListener:(event,fn)=>(event==="focusin"?listeners:visibilityListeners).delete(fn)};
function focus(target){if(doc.activeElement!==target)doc.activeElement?.handlers?.blur?.();doc.activeElement=target;for(const fn of listeners)fn({target});}
const destination=nodes["provider-key"], source=nodes["provider-key-remove"], controls=nodes["provider-key-controls"];
const sequence=[];let feedback="",announced="";
const browser={handlers:{},addEventListener(type,listener){this.handlers[type]=listener;}};
controls.setAttribute=(k,v)=>{assert.equal(k,"aria-busy");assert.equal(v,"true");sequence.push("busy");};
controls.removeAttribute=k=>{assert.equal(k,"aria-busy");sequence.push("settled");};
Object.defineProperty(nodes["provider-key-status"],"textContent",{get:()=>feedback,set:v=>{feedback=v;sequence.push(v);}});
Object.defineProperty(nodes["provider-key-announcement"],"textContent",{get:()=>announced,set:v=>{announced=v;if(v)sequence.push("say:"+v);}});
destination.setAttribute("aria-describedby","previous-help second-help");
destination.focus=()=>{
  assert.equal(feedback,"Gemini key removed.");assert.equal(announced,"");
  assert.equal(destination.getAttribute("aria-describedby"),"provider-key-status previous-help second-help");
  sequence.push("focus");
  if(process.argv[4]==="redirect"){focus(destination);focus(nodes["workspace-name"]);return;}
  if(process.argv[4]!=="refuse")focus(destination);
};
destination.matches=selector=>{assert.ok([":disabled",":disabled,[hidden]"].includes(selector));return controls.disabled;};
destination.getClientRects=()=>[{}];
let disabled=false;
Object.defineProperty(controls,"disabled",{get:()=>disabled,set(value){disabled=value;if(value&&doc.activeElement===source)doc.activeElement=body;}});
const dialog=nodes["provider-key-dialog"];
dialog.close=()=>{dialog.open=false;focus(source);};
let removals=0, reads=0;
async function request(path,opts={}) {
  assert.ok(["/api/settings","/api/workspaces","/api/providers","/api/providers/key"].includes(path));
  if(opts.method==="POST"){assert.equal(path,"/api/providers/key");assert.deepEqual(JSON.parse(opts.body),{remove:true});removals++;}
  const response=await fetch(origin+path,{...opts,headers:{...opts.headers,Authorization:auth}});
  if(path==="/api/providers"){
    reads++;if(reads===2)sequence.push("readback");
    if(reads===2 && process.argv[4]==="hide")doc.hidden=true;
    if(reads===2 && process.argv[4]==="scope-mismatch"){
      const data=await response.json();
      return {ok:true,json:async()=>({...data,workspace_id:"other",workspace_scope:"other"})};
    }
    if(reads===2 && process.argv[4]==="readfail") throw Error("Readback unavailable");
    if(reads===2 && process.argv[4]==="background"){
      assert.equal(doc.activeElement,body,"the disabled fieldset has displaced focus");
      focus(nodes["workspace-name"]);
    }
  }
  return response;
}
async function waitFor(predicate) {
  for(let i=0;i<150&&!predicate();i++)await new Promise(r=>setTimeout(r,10));
  assert.ok(predicate(),"Settings did not reach its expected state");
}
(async()=>{
  vm.runInNewContext(fs.readFileSync("web/settings.js","utf8"),{document:doc,window:browser,URL,location:{href:origin+"/settings"},fetch:request});
  await waitFor(()=>/Workspace override/.test(nodes["key-status"].textContent));
  focus(source);
  nodes["provider-key-remove"].handlers.click();
  assert.ok(nodes["provider-key-dialog"].open);assert.equal(removals,0);
  nodes["provider-key-confirm"].handlers.click();
  assert.equal(nodes["provider-key-progress"].hidden,false);
  assert.equal(nodes["provider-key-status"].textContent,"");
  if(["readfail","scope-mismatch"].includes(process.argv[4])){
    await waitFor(()=>nodes["provider-key-status"].textContent.startsWith("Saved. Reload"));
    assert.equal(nodes["provider-key-progress"].hidden,true);assert.equal(removals,1);
    if(process.argv[4]==="scope-mismatch") {
      assert.equal(controls.disabled,true);assert.equal(nodes["workspace-inputs"].disabled,true);
      assert.equal(nodes["settings-reload"].hidden,false);assert.equal(doc.activeElement,body);
    }
    assert.deepEqual(sequence,["busy","readback","settled","Saved. Reload Settings to refresh the displayed status.","say:Saved. Reload Settings to refresh the displayed status."]);return;
  }
  await waitFor(()=>reads===2&&nodes["provider-key-remove"].hidden);
  await waitFor(()=>feedback==="Gemini key removed.");
  const mode=process.argv[4], passive=["background","hide","refuse","redirect"].includes(mode);
  assert.equal(nodes["provider-key-progress"].hidden,true);
  assert.equal(nodes["key-status"].textContent,"Not configured");
  assert.deepEqual(sequence.filter(Boolean),["busy","readback","settled","Gemini key removed.",
    ...(["background","hide"].includes(mode)?[]:["focus"]),...(passive?["say:Gemini key removed."]:[])]);
  assert.equal(announced,passive?"Gemini key removed.":"");
  assert.equal(removals,1);
  assert.equal(doc.activeElement,["background","redirect"].includes(mode)?nodes["workspace-name"]:passive?body:destination);
  if(!passive){
    destination.setAttribute("aria-describedby",destination.getAttribute("aria-describedby")+" updated-by-another-control");
    if(mode==="input")destination.handlers.input();
    else if(mode==="reload")await nodes["settings-reload"].handlers.click();
    else if(mode==="pagehide")browser.handlers.pagehide();
    else focus(nodes["workspace-name"]);
    assert.equal(destination.getAttribute("aria-describedby"),"previous-help second-help updated-by-another-control");
  }else assert.equal(destination.getAttribute("aria-describedby"),"previous-help second-help");
  assert.equal(feedback,mode==="pagehide"?"":"Gemini key removed.");
  assert.equal(listeners.size,0);assert.equal(visibilityListeners.size,0);
})().catch(error=>{console.error(error);process.exitCode=1});
