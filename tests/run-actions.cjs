"use strict";
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const {randomUUID}=require("node:crypto");
const source=fs.readFileSync("web/studio.js","utf8");
function node(tag="div") {
  return {tag,textTracks:[],children:[],attributes:{},handlers:{},textContent:"",hidden:false,
    get childElementCount(){return this.children.length},
    setAttribute(k,v){this.attributes[k]=v},getAttribute(k){return this.attributes[k]},
    querySelectorAll(){return walk(this).filter(n=>n.attributes["data-recovery-action"])},
    append(...children){this.children.push(...children)},
    replaceChildren(...children){this.children=children},
    addEventListener(k,fn){this.handlers[k]=fn},
    querySelector(){return null},focus(){},showModal(){this.open=true},close(){this.open=false}};
}
function walk(item) {return [item,...item.children.flatMap(walk)]}
(async()=>{
  const id=randomUUID(),token="a".repeat(64);
  const nodes=Object.fromEntries(["run-title","run-detail","run-recovery-status","connection","error","replacement","replace-cancel",
    "replace-confirm","replace-heading","replacement-quote"].map(id=>[id,node()]));
  let metadata={workspace_id:"default",workspace_scope:"default",live:false,account_connected:true,runs:[]};
  let view={id,topic:"Saved run",state:"hold",mode:"live",exposure:24,cap:550,steps:[],events:[],
    actions:{resume:{eligible:true,kind:"poll",label:"Check accepted request",revision:token,
      message:"Checks the original accepted operation. It stops before a new paid step."},
      replace:{eligible:false,message:"Check the original operation first."}}};
  const sent=[], changes=[];
  let connection="",detailFailed=false;
  Object.defineProperty(nodes.connection,"textContent",{get:()=>connection,set:v=>{changes.push(v);connection=v;}});

  const context={document:{querySelector:()=>null,getElementById:id=>nodes[id],createElement:node},location:{pathname:"/runs/"+id},setInterval(){},
    fetch:async(path,options={})=>{
      if(options.method==="POST") {sent.push([path,JSON.parse(options.body)]);return Response.json({ok:true,url:path})}
      if(detailFailed && path!=="/api/runs") throw Error("Unavailable");
      return Response.json(path==="/api/runs"?metadata:view);
    }};
  vm.runInNewContext(source,context);
  for(let i=0;i<50&&!nodes["run-detail"].children.length;i++) await new Promise(r=>setTimeout(r,5));
  await context.refresh();await context.refresh();
  detailFailed=true;await context.refresh();await context.refresh();
  detailFailed=false;await context.refresh();await context.refresh();
  assert.deepEqual(changes,["Account connected","Connection interrupted","Account connected"]);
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
  const status=nodes["run-recovery-status"];
  assert.match(fs.readFileSync("web/run.html","utf8"),/id="run-recovery-status" role="status" aria-live="polite"/);
  assert.match(fs.readFileSync("web/run.html","utf8"),/<section id="saved-run-recovery" aria-label="Saved run recovery" tabindex="-1">\s*<p id="run-recovery-status"/);
  assert.match(status.textContent,/original credential/);
  // If the next background response invalidates a focused receipt-poll button,
  // explain why without silently focusing a newly payable action.
  const pollDecision={eligible:true,kind:"poll",label:"Check accepted request",revision:token,message:"Check receipt."};
  view={...view,actions:{resume:pollDecision,replace:{eligible:false}}};
  await context.refresh();
  const focusPoll=walk(nodes["run-detail"]).find(n=>n.attributes["data-recovery-action"]==="resume:poll");
  context.document.activeElement=focusPoll;
  nodes["run-recovery-status"].focus=()=>{context.document.activeElement=nodes["run-recovery-status"]};
  view={...view,actions:{resume:{...pollDecision,eligible:false,reason_code:"REPLACEMENT_REQUIRED",message:"A new quote is required."},
    replace:{eligible:false,reason_code:"LIVE_PAUSED",message:"New paid replacements are paused."}}};
  await context.refresh();
  assert.equal(context.document.activeElement,nodes["run-recovery-status"]);
  assert.match(nodes["run-recovery-status"].textContent,/New paid replacements are paused/);
  const quote={name:"script",ceiling:10,kind:"script_output",quote_id:"b".repeat(64)};
  view={...view,actions:{resume:{eligible:false,message:"Review the paid replacement."},replace:{eligible:true,quote,message:"Explicit confirmation required."}}};
  await context.refresh();
  const replace=walk(nodes["run-detail"]).find(x=>x.tag==="button");
  replace.onclick();
  assert.equal(nodes.replacement.open,true);
  assert.equal(sent.length,1,"opening a quote must not authorize a purchase");
  await nodes["replace-confirm"].onclick();
  assert.deepEqual(sent[1],["/api/runs/"+id+"/replace",{ceiling:10,quote_id:quote.quote_id,confirmed:true,kind:"script_output"}]);
  const action_version="cutline.saved-action.v1",quote_version="cutline.replacement-quote.v1";
  const envelope={api_version:"cutline.api.legacy.v1",execution_schema:"cutline.execution.positional.v1",
    execution_revision_id:id,action_version};
  const resume={action_version,eligible:true,kind:"poll",label:"Resume original",revision:token};
  const replaceDecision={action_version,eligible:true,revision:quote.quote_id,quote:{...quote,action_version,quote_version}};
  const find=label=>walk(nodes["run-detail"]).find(n=>n.textContent===label);
  const buttonCount=()=>walk(nodes["run-detail"]).filter(n=>n.tag==="button").length;
  const held={...view,...envelope,actions:{resume,replace:replaceDecision}};
  view=held;await context.refresh();await find("Resume original").onclick();
  assert.deepEqual(sent.at(-1),["/api/runs/"+id+"/resume",{action_version,intent:"poll",revision:token}]);
  find("Retry script…").onclick();await nodes["replace-confirm"].onclick();
  assert.deepEqual(sent.at(-1),["/api/runs/"+id+"/replace",{action_version,quote_version,
    name:"script",ceiling:10,quote_id:quote.quote_id,confirmed:true,kind:"script_output"}]);
  const previousCount=sent.length;
  find("Retry script…").onclick();
  view={...held,actions:{resume,replace:{...replaceDecision,quote:{...replaceDecision.quote,quote_version:"future"}}}};
  await context.refresh();assert.ok(!find("Retry script…"));await nodes["replace-confirm"].onclick();
  assert.equal(sent.length,previousCount,"an open dialog must not submit a superseded quote");
  for (const value of [undefined,null,2,"future",{}]) {
    const q={...replaceDecision.quote},r={...resume};
    if(value===undefined) {delete q.quote_version;delete r.action_version;}
    else {q.quote_version=value;r.action_version=value;}
    view={...held,actions:{resume:r,replace:{...replaceDecision,quote:q}}};
    await context.refresh();assert.equal(buttonCount(),0);assert.equal(sent.length,previousCount);
  }
  for(const value of [null,"different"]) {
    view={...held,actions:{resume,replace:{...replaceDecision,quote:{...replaceDecision.quote,action_version:value}}}};
    await context.refresh();assert.ok(!find("Retry script…"));assert.ok(find("Resume original"));
  }
  for(const q of [{...replaceDecision.quote,name:null},{...replaceDecision.quote,name:" "},{...replaceDecision.quote,quote_id:token}]) {
    view={...held,actions:{resume,replace:{...replaceDecision,quote:q}}};
    await context.refresh();assert.ok(!find("Retry script…"));
  }
  view={...held,replacement:{...replaceDecision.quote,name:"another step"}};
  await context.refresh();assert.ok(!find("Retry script…"));
  view=held;await context.refresh();find("Retry script…").onclick();
  view={...held,actions:{resume,replace:{...replaceDecision,quote:{...replaceDecision.quote,name:"another step"}}}};
  await context.refresh();await nodes["replace-confirm"].onclick();assert.equal(sent.length,previousCount);
  const oldDetail={id,topic:"Rendered run",state:"review",mode:"live",exposure:24,cap:550,steps:[],events:[]};
  for(const extra of [{},envelope]) {
    view={...oldDetail,...extra};await context.refresh();
    await find("Approve Short").onclick();assert.deepEqual(sent.at(-1),["/api/runs/"+id+"/approve",extra.action_version?{action_version}:{}]);
    await find("MP4 with captions").onclick();assert.deepEqual(sent.at(-1),["/api/runs/"+id+"/video-captioned",extra.action_version?{action_version}:{}]);
  }
  for(const extra of [{...envelope,action_version:null},{...envelope,api_version:"future"},
                      {execution_schema:envelope.execution_schema}]) {
    view={...oldDetail,...extra};await context.refresh();
    assert.ok(!find("Approve Short"));assert.equal(find("MP4 with captions").disabled,true);
    const before=sent.length;await find("MP4 with captions").onclick();assert.equal(sent.length,before);
  }
  console.log("PASS: per-run recovery ignores current key readiness, preserves focus, announces holds and confirms an exact replacement quote.");
})().catch(error=>{console.error(error);process.exitCode=1});
