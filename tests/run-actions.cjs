"use strict";
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const {randomUUID}=require("node:crypto");
const source=fs.readFileSync("web/studio.js","utf8");
function node(tag="div") {
  return {tag,children:[],attributes:{},handlers:{},textContent:"",hidden:false,
    get childElementCount(){return this.children.length},
    setAttribute(k,v){this.attributes[k]=v},
    append(...children){this.children.push(...children)},
    replaceChildren(...children){this.children=children},
    addEventListener(k,fn){this.handlers[k]=fn},
    querySelector(){return null},focus(){},showModal(){this.open=true},close(){this.open=false}};
}
function walk(item) {return [item,...item.children.flatMap(walk)]}
(async()=>{
  const id=randomUUID(),token="a".repeat(64);
  const nodes=Object.fromEntries(["run-title","run-detail","connection","error","replacement","replace-cancel",
    "replace-confirm","replace-heading","replacement-quote"].map(id=>[id,node()]));
  let metadata={workspace_id:"default",workspace_scope:"default",live:false,account_connected:true,runs:[]};
  let view={id,topic:"Saved run",state:"hold",mode:"live",exposure:24,cap:550,steps:[],events:[],
    actions:{resume:{eligible:true,kind:"poll",label:"Check accepted request",revision:token,
      message:"Checks the original accepted operation. It stops before a new paid step."},
      replace:{eligible:false,message:"Check the original operation first."}}};
  const sent=[];
  const context={document:{getElementById:id=>nodes[id],createElement:node},location:{pathname:"/runs/"+id},setInterval(){},
    fetch:async(path,options={})=>{
      if(options.method==="POST") {sent.push([path,JSON.parse(options.body)]);return Response.json({ok:true})}
      return Response.json(path==="/api/runs"?metadata:view);
    }};
  vm.runInNewContext(source,context);
  for(let i=0;i<50&&!nodes["run-detail"].children.length;i++) await new Promise(r=>setTimeout(r,5));
  const button=walk(nodes["run-detail"]).find(x=>x.tag==="button");
  assert.equal(button.textContent,"Check accepted request","removed current key must not hide original-pin recovery");
  assert.equal(button.type,"button","native buttons retain keyboard activation semantics");
  metadata={...metadata,live:true};
  await context.refresh();
  assert.equal(walk(nodes["run-detail"]).find(x=>x.tag==="button"),button,"unrelated current-key state must preserve the focused control");
  await button.onclick();
  assert.deepEqual(sent[0],["/api/runs/"+id+"/resume",{intent:"poll",revision:token}]);
  view={...view,actions:{resume:{eligible:false,kind:"poll",reason_code:"ORIGINAL_PIN_UNAVAILABLE",
      message:"Restore the original credential. A new workspace key will not be substituted."},replace:{eligible:false}}};
  await context.refresh();
  assert.equal(walk(nodes["run-detail"]).filter(x=>x.tag==="button").length,0);
  const status=walk(nodes["run-detail"]).find(x=>x.attributes.role==="status");
  assert.equal(status.attributes["aria-live"],"polite");
  assert.match(status.textContent,/original credential/);
  const quote={name:"script",ceiling:10,kind:"script_output",quote_id:"b".repeat(64)};
  view={...view,actions:{resume:{eligible:false,message:"Review the paid replacement."},replace:{eligible:true,quote,message:"Explicit confirmation required."}}};
  await context.refresh();
  const replace=walk(nodes["run-detail"]).find(x=>x.tag==="button");
  replace.onclick();
  assert.equal(nodes.replacement.open,true);
  assert.equal(sent.length,1,"opening a quote must not authorize a purchase");
  await nodes["replace-confirm"].onclick();
  assert.deepEqual(sent[1],["/api/runs/"+id+"/replace",{ceiling:10,quote_id:quote.quote_id,confirmed:true,kind:"script_output"}]);
  console.log("PASS: per-run recovery ignores current key readiness, preserves focus, announces holds and confirms an exact replacement quote.");
})().catch(error=>{console.error(error);process.exitCode=1});
