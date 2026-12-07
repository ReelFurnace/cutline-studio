"use strict";
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const {randomUUID,webcrypto}=require("node:crypto");
const source=fs.readFileSync("web/studio.js","utf8");
const drafts=new Map(), storage={
  getItem:k=>drafts.get(k)??null,
  setItem:(k,v)=>drafts.set(k,v),
  removeItem:k=>drafts.delete(k)
};
function page(base,{drop=false,failStorage=false}={}) {
  const nodes=new Map(), sent=[], visited=[];
  function element() {
    return {hidden:false,options:[],value:"",checked:false,handlers:{},
      addEventListener(k,cb){this.handlers[k]=cb},replaceChildren(...items){this.options=items},
      append(){},querySelector(){return null}};
  }
  for(const id of ["mode","confirm","new","queue","connection","approval","mode-note","cap","topic","voice","error","submission-recovery","submission-status","check-submission"]) nodes.set(id,element());
  nodes.get("mode").value="fixture";
  nodes.get("voice").value="Charon";
  nodes.get("topic").value="Which kind of light reaches the Moon?";
  const context={document:{getElementById:id=>nodes.get(id),createElement:element,activeElement:nodes.get("topic")}, location:{pathname:"/create",assign:id=>visited.push(id)},
    crypto:{randomUUID,subtle:webcrypto.subtle}, TextEncoder,
    sessionStorage:failStorage?{getItem(){throw Error("disabled");}}:storage,
    fetch:async(path,options)=>{
      if(options.method==="POST") sent.push(JSON.parse(options.body));
      const response=await fetch(base+path,options);
      if(options.method==="POST"&&drop) {
        await response.text();
        throw Error("connection lost before receiving acknowledgement");
      }
      return response;
    }};
  vm.runInNewContext(source,context);
  async function ready() {
    for(let i=0;i<100;i++){
      if(!nodes.get("queue").disabled) return;
      await new Promise(r=>setTimeout(r,10));
    }
    throw Error("Create did not load the workspace.");
  }
  return {nodes,sent,visited,ready,submit:async()=>{await ready();return nodes.get("new").handlers.submit({preventDefault(){}})},
    check:async()=>{await ready();return nodes.get("check-submission").handlers.click()}};
}
(async()=>{
  const base=process.argv[2], api=async path=>(await fetch(base+path)).json();
  const a=page(base,{drop:true});
  await a.submit();
  assert.equal(a.sent.length,1);
  assert.equal((await api("/api/runs")).runs.length,1);
  assert(!a.nodes.get("submission-recovery").hidden);
  assert(![...drafts.values()][0].includes("Moon"));
  const b=page(base);
  await b.ready();
  assert(!b.nodes.get("submission-recovery").hidden);
  b.nodes.get("topic").value="Another topic entirely";
  await b.submit();
  assert.equal(b.sent.length,0);
  b.nodes.get("topic").value="   Which kind of light reaches the Moon?   ";
  await b.submit();
  assert.equal(a.sent[0].request_id,b.sent[0].request_id);
  assert.equal((await api("/api/runs")).runs.length,1);
  assert.equal(drafts.size,0);
  const c=page(base,{drop:true});
  await c.submit();
  assert.notEqual(c.sent[0].request_id,a.sent[0].request_id);
  const d=page(base);
  await d.check();
  assert.equal(d.sent.length,0);
  assert.equal((await api("/api/runs")).runs.length,2);
  assert.equal(d.visited.length,1);
  assert.equal(drafts.size,0);
  const e=page(base,{failStorage:true});
  await e.submit();
  assert.equal(e.sent.length,0);
  const f=page(base);
  f.nodes.get("topic").value="bad";
  await f.submit();
  assert.equal(drafts.size,0);
  assert.match(f.nodes.get("error").textContent,/between 4 and 750/);
  console.log("PASS: lost acknowledgement + reload, canonical retry, changed-settings fence, intentional repeat, read-only recovery, storage fail-closed, input correction");
})().catch(error=>{console.error(error); process.exitCode=1});
