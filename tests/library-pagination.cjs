"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source=fs.readFileSync("web/studio.js","utf8");
function fixture(older,first=null) {
  function node(tag) {
    return {tag, children:[], hidden:false, dataset:{}, attrs:{}, handlers:{},
      setAttribute(k,v){ this.attrs[k]=v; },
      removeAttribute(k){ delete this.attrs[k]; },
      getAttribute(k){ return k==="href"?this.href:this.attrs[k]; },
      contains(n){return n===this || this.children.some(c=>c.contains(n));},
      append(...children){ for (const child of children) { child.parentElement=this; this.children.push(child); } },
      replaceChildren(...children){ this.children=[]; this.append(...children); },
      querySelectorAll(selector){
        return this.children.flatMap(child=>[
          ...(selector==="a"&&child.tag==="a" || selector===".library-title"&&child.className==="library-title"?[child]:[]),
          ...child.querySelectorAll(selector)]);
      },
      addEventListener(k,fn){ this.handlers[k]=fn; },
      focus(){ doc.activeElement=this; }
    };
  }
  const nodes=Object.fromEntries(["saved-recovery","saved-recovery-list","connection","error","library","library-more","library-page-status","library-restart","saved-recovery-fallback"].map(id=>[id,node("fixture")]));
  const doc={querySelector:()=>null,body:node("body"),createElement:node,getElementById:id=>nodes[id]};
  doc.activeElement=doc.body;
  const restart=nodes["library-restart"];
  restart.hidden=true;
  const requests=[];
  let scope="owner/default";
  const ctx={document:doc,location:{pathname:"/library"},fetch:async(path,options)=>{
    requests.push(path);
    assert.equal(options?.method,undefined,"recovery does not make a mutating request");
    if(path==="/api/runs") return json({workspace_id:"default",workspace_scope:scope,live:false,runs:[{id:runs[31].id,topic:"Awaiting original receipt",state:"hold"}]});
    if(path==="/api/library") return first??json(page(runs.slice(0,30),cursor));
    return older(path);
  }};
  vm.runInNewContext(source,ctx);
  return {nodes,doc,requests,restart,list:nodes.library,more:nodes["library-more"],status:nodes["library-page-status"],
    scopeChanged:async()=>{scope="other/current";await ctx.refresh();}};
}
const runs=Array.from({length:32},(_,i)=>({id:"00000000-0000-4000-8000-"+String(i+1).padStart(12,"0"),topic:"Saved Short "+(i+1),state:"review",mode:"fixture"}));
const cursor=runs[29].id, next="/api/library?before="+cursor;
const later=runs[30].id, afterAppend="/api/library?before="+later;
const page=(items,next_before)=>({workspace_scope:"owner/default",runs:items,next_before});
const json=(body,status=200)=>({ok:status<400,status,json:async()=>body});
const cursorCode="LIBRARY_CURSOR_UNAVAILABLE";
const legacyCursorCopy="This library page is no longer available. Reload to start again.";
const unavailable=()=>json({error:"Different copy explaining an unavailable page.",code:cursorCode},404);
async function settle(test) {
  for(let i=0;i<30&&!test();i++) await new Promise(resolve=>setImmediate(resolve));
  assert.ok(test(),"the simulated browser didn't settle");
}
async function paging() {
  let reads=0;
  const f=fixture(path=>{
    reads++;
    if(reads===5){assert.equal(path,afterAppend);return unavailable();}
    assert.equal(path,next);
    if(reads===1)return json({error:"Try again.",code:cursorCode},503);
    if(reads===2)return json({error:"Unrelated response."},404);
    if(reads===3)return json({error:legacyCursorCopy,code:"UNRELATED_NOT_FOUND"},404);
    assert.equal(reads,4);
    return json(page([runs[30]],later));
  });
  const {nodes,doc,list,more,status,restart,requests}=f;
  await settle(()=>list.children.length===30&&!more.disabled);
  assert.equal(more.hidden,false);
  assert.equal(restart.hidden,true);
  for(const path of ["index","library"]) {
    const html=fs.readFileSync("web/"+path+".html","utf8");
    assert.match(html,/id="saved-recovery-list"/);
    if(path==="library") {
      assert.match(html,/<p id="library-page-status"[^>]*role="status"/);
      assert.match(html,/<a[^>]* id="saved-recovery-fallback" href="\/create">/);
      assert.match(html,/<a id="library-restart" href="\/library"[^>]* hidden>Start again<\/a>/);
    }
  }
  const heldLink=nodes["saved-recovery-list"].querySelectorAll("a")[0];
  assert.equal(heldLink.href,"/runs/"+runs[31].id+"#saved-run-recovery");
  assert.match(heldLink.textContent,/Check recovery options: Awaiting original receipt/);
  assert.equal(nodes["saved-recovery"].hidden,false);
  assert.equal(requests.length,2,"finding saved runs must not request authorizations in bulk");
  more.focus();more.handlers.click();more.handlers.click();
  await settle(()=>status.textContent==="Try again."&&!more.disabled);
  assert.equal(list.children.length,30);
  assert.equal(restart.hidden,true);
  more.handlers.click();
  await settle(()=>status.textContent==="Unrelated response."&&!more.disabled);
  assert.equal(list.children.length,30);
  assert.equal(restart.hidden,true);
  more.handlers.click();
  await settle(()=>status.textContent===legacyCursorCopy&&!more.disabled);
  assert.equal(list.children.length,30,"a present unrelated code must not fall back to old human copy");
  assert.equal(restart.hidden,true);
  more.handlers.click();
  await settle(()=>list.children.length===31&&!more.disabled);
  assert.equal(more.hidden,false);
  assert.equal(doc.activeElement.href,"/runs/"+runs[30].id);
  more.focus();more.handlers.click();
  await settle(()=>!restart.hidden&&!more.disabled);
  assert.equal(more.hidden,true);
  assert.equal(status.textContent,"This page is no longer available. Start again to load the latest saved Shorts.");
  assert.deepEqual(list.querySelectorAll("a"),[],"obsolete rows and downloads are not left actionable");
  assert.equal(doc.activeElement,restart);
  more.handlers.click();more.handlers.click();
  assert.deepEqual(requests,["/api/runs","/api/library",next,next,next,next,afterAppend],"no automatic reload or stale-cursor retry");
}
async function legacyCursorFallback() {
  const f=fixture(path=>{assert.equal(path,next);return json({error:legacyCursorCopy},404);});
  await settle(()=>f.list.children.length===30&&!f.more.disabled);
  f.more.handlers.click();
  await settle(()=>!f.restart.hidden&&!f.list.attrs["aria-busy"]);
  assert.equal(f.more.hidden,true);
  assert.deepEqual(f.list.querySelectorAll("a"),[]);
  f.more.handlers.click();
  assert.deepEqual(f.requests,["/api/runs","/api/library",next]);
}
async function exhaustion() {
  const {doc,list,more,status,restart,requests}=fixture(path=>{
    assert.equal(path,next);
    return json(page([runs[30]],null));
  });
  await settle(()=>list.children.length===30&&!more.disabled);
  more.focus();more.handlers.click();
  await settle(()=>list.children.length===31&&!more.disabled);
  assert.equal(more.hidden,true);
  assert.equal(restart.hidden,true);
  assert.equal(doc.activeElement.href,"/runs/"+runs[30].id);
  assert.equal(status.textContent,"You’ve reached the oldest saved Short.");
  assert.deepEqual(requests,["/api/runs","/api/library",next]);
}
async function late(response) {
  let finish;
  const hold=new Promise(resolve=>{finish=resolve;});
  const {doc,list,more,status,restart,requests,scopeChanged}=fixture(path=>{assert.equal(path,next);return hold;});
  await settle(()=>list.children.length===30&&!more.disabled);
  more.focus();more.handlers.click();
  await settle(()=>requests.length===3);
  assert.equal(list.attrs["aria-busy"],"true");
  try {
    await scopeChanged();
    assert.equal(status.textContent,scopeHold);
    assert.equal(doc.activeElement,restart);
    assert.deepEqual(list.children,[]);
  } finally {finish(response);}
  await settle(()=>!list.attrs["aria-busy"]);
  assert.equal(restart.hidden,false);
  assert.equal(more.disabled,true);
  assert.deepEqual(list.children,[],"a stale async result cannot append or replace the empty scope hold");
  assert.equal(status.textContent,scopeHold,"a stale async result cannot change the scope hold");
  assert.equal(doc.activeElement,restart,"a stale async result cannot move focus");
  more.handlers.click();
  assert.deepEqual(requests,["/api/runs","/api/library",next,"/api/runs"]);
}
const scopeHold="The active workspace changed. Start again to load its Library.";
const foreign=()=>json({...page([runs[31]],runs[31].id),workspace_scope:"foreign/workspace"});
function assertScopeHold({nodes,list,more,status,restart}) {
  assert.equal(restart.hidden,false);
  assert.equal(more.disabled,true);
  assert.equal(more.hidden,true);
  assert.deepEqual(list.querySelectorAll("a"),[]);
  assert.deepEqual(nodes["saved-recovery-list"].querySelectorAll("a"),[]);
  assert.equal(nodes["saved-recovery"].hidden,true);
  assert.equal(status.textContent,scopeHold);
}
async function foreignInitial() {
  const f=fixture(()=>{throw Error("unexpected older request");},foreign());
  await settle(()=>!f.restart.hidden&&!f.list.attrs["aria-busy"]);
  assertScopeHold(f);
  assert.equal(f.doc.activeElement,f.restart);
  f.more.handlers.click();
  assert.deepEqual(f.requests,["/api/runs","/api/library"],"foreign initial payload must not trigger another request");
}
async function foreignOlder() {
  const f=fixture(path=>{assert.equal(path,next);return foreign();});
  await settle(()=>f.list.children.length===30&&!f.more.disabled);
  f.more.focus();f.more.handlers.click();
  await settle(()=>!f.restart.hidden&&!f.list.attrs["aria-busy"]);
  assertScopeHold(f);
  assert.equal(f.doc.activeElement,f.restart);
  f.more.handlers.click();
  assert.deepEqual(f.requests,["/api/runs","/api/library",next],"foreign older payload cannot keep its cursor or retry");
}
async function idleScopeChange() {
  const f=fixture(()=>{throw Error("unexpected older request");});
  await settle(()=>f.list.children.length===30&&!f.more.disabled);
  const outside=f.nodes["saved-recovery-fallback"];
  outside.focus();
  assert.equal(f.list.attrs["aria-busy"],undefined);
  await f.scopeChanged();
  assertScopeHold(f);
  assert.equal(f.doc.activeElement,outside,"an explicit scope hold must not steal focus from unrelated controls");
  f.more.handlers.click();
  assert.deepEqual(f.requests,["/api/runs","/api/library","/api/runs"]);
}
(async()=>{
  await paging();
  await legacyCursorFallback();
  await exhaustion();
  await foreignInitial();
  await foreignOlder();
  await idleScopeChange();
  await late(unavailable());
  await late(json(page([runs[30]],null)));
  console.log("PASS: Library paging retries transient failures, stops invalid cursors, and ignores late responses after scope change.");
})().catch(error=>{console.error(error);process.exitCode=1;});
