"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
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
const nodes=Object.fromEntries(["saved-recovery","saved-recovery-list","connection","error","library","library-more","library-page-status"].map(id=>[id,node("fixture")]));
const doc={querySelector:()=>null,body:node("body"),createElement:node,getElementById:id=>nodes[id]};
doc.activeElement=doc.body;
const runs=Array.from({length:31},(_,i)=>({id:"00000000-0000-4000-8000-"+String(i+1).padStart(12,"0"),topic:"Saved Short "+(i+1),state:"review",mode:"fixture"}));
const cursor=runs[29].id, next="/api/library?before="+cursor;
const requests=[];
let fail=true;
const ctx={document:doc,location:{pathname:"/library"},fetch:async path=>{
  requests.push(path);
  if(path==="/api/runs") return {ok:true,json:async()=>({workspace_id:"default",workspace_scope:"owner/default",live:false,runs:[{id:runs[30].id,topic:"Awaiting original receipt",state:"hold"}]})};
  if(path==="/api/library") return {ok:true,json:async()=>({workspace_scope:"owner/default",runs:runs.slice(0,30),next_before:cursor})};
  assert.equal(path,next);
  if(fail){fail=false;return {ok:false,status:503,json:async()=>({error:"Try again."})};}
  return {ok:true,json:async()=>({workspace_scope:"owner/default",runs:[runs[30]],next_before:null})};
}};
async function settle(test) {
  for(let i=0;i<30&&!test();i++) await new Promise(resolve=>setImmediate(resolve));
  assert.ok(test(),"the simulated browser didn't settle");
}
(async()=>{
  vm.runInNewContext(fs.readFileSync("web/studio.js","utf8"),ctx);
  const list=nodes.library,more=nodes["library-more"],status=nodes["library-page-status"];
  await settle(()=>list.children.length===30&&!more.disabled);
  assert.equal(more.hidden,false);
  for (const page of ["index","library"]) {
    assert.match(fs.readFileSync("web/"+page+".html","utf8"),/id="saved-recovery-list"/);
  }
  const heldLink=nodes["saved-recovery-list"].querySelectorAll("a")[0];
  assert.equal(heldLink.href,"/runs/"+runs[30].id+"#saved-run-recovery");
  assert.match(heldLink.textContent,/Check recovery options: Awaiting original receipt/);
  assert.equal(nodes["saved-recovery"].hidden,false);
  assert.equal(requests.length,2,"finding saved runs must not request authorizations in bulk");
  more.focus();more.handlers.click();more.handlers.click();
  await settle(()=>status.textContent==="Try again."&&!more.disabled);
  assert.equal(list.children.length,30);
  more.handlers.click();
  await settle(()=>list.children.length===31&&!more.disabled);
  assert.equal(more.hidden,true);
  assert.equal(doc.activeElement.href,"/runs/"+runs[30].id);
  assert.deepEqual(requests,["/api/runs","/api/library",next,next]);
  console.log("PASS: older Library results append, failed pages retry, and focus follows the new results.");
})().catch(error=>{console.error(error);process.exitCode=1;});
