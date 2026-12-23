"use strict";
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const {createHash,randomUUID,webcrypto}=require("node:crypto");
const source=fs.readFileSync("web/studio.js","utf8");
const priorPath="tests/fixtures/create_rollback_predecessor_be4d0b11/web/studio.js";
const ownerAuth="Basic "+Buffer.from("owner:offline-recovery-harness-only").toString("base64");
const drafts=new Map(), storage={
  getItem:k=>drafts.get(k)??null,
  setItem:(k,v)=>drafts.set(k,v),
  removeItem:k=>drafts.delete(k)
};
function page(base,{drop=false,failStorage=false,silentStorageWrite=false,suggestion=null,active="default",currentScope="default",activeScope=active,editWhileWaiting=false, waitForSuggestion=null,workspaceChecks=null,createReply=null,lookupReply=null,spendingReply=null,digest=null,receiptMarker=null,receiptResponse=null,scopeResponse=null,initialTopic="Which kind of light reaches the Moon?",pageSource=source,expectedPaused=false}={}) {
  const nodes=new Map(), sent=[], wires=[], receiptReads=[], visited=[], storageChanges=[];
  const events={}, windowEvents={};
  const dom={querySelector:selector=>selector==='meta[name="create-receipt-view"]'&&receiptMarker?{content:receiptMarker}:null,
    body:{},getElementById:id=>nodes.get(id),createElement:element,addEventListener:(event,callback)=>{events[event]=callback;}};
  function element() {
    return {hidden:false,options:[],value:"",checked:false,handlers:{},attributes:{},
      addEventListener(k,cb){this.handlers[k]=cb},replaceChildren(...items){this.options=items},
      setAttribute(k,v){this.attributes[k]=v},
      append(){},focus(){if (!this.disabled) dom.activeElement=this},querySelector(){return null}};
  }
  for(const id of ["confirm","new","queue","connection","approval","cap","generation-warning","generation-warning-text","topic","voice","error","submission-recovery","submission-status","check-submission","topic-suggestions","suggest-topic","suggest-note","suggest-status","suggest-preview","apply-suggestion","suggest-evidence","suggest-source","suggest-signal","suggest-spend-check","suggest-spend-status"]) nodes.set(id,element());
  nodes.get("confirm").checked=true;
  nodes.get("cap").value="5.50";
  nodes.get("queue").disabled=true;
  nodes.get("voice").value="Charon";
  nodes.get("topic").value=initialTopic;
  dom.activeElement=nodes.get("topic");
  const context={document:dom, location:{pathname:"/create",assign:id=>visited.push(id)},
    crypto:{randomUUID,subtle:digest?{digest}:webcrypto.subtle}, TextEncoder, URL, AbortController,
    addEventListener:(event,callback)=>{windowEvents[event]=callback;},
    sessionStorage:failStorage?{getItem(){throw Error("disabled");}}:{
      getItem:storage.getItem,
      setItem(k,v){storageChanges.push("set");if(!silentStorageWrite)storage.setItem(k,v)},
      removeItem(k){storageChanges.push("remove");storage.removeItem(k)},
    },
    fetch:async(path,options)=>{
      if(options.method==="POST") sent.push(JSON.parse(options.body));
      if(path==="/api/runs"&&options.method==="POST") wires.push(options.body);
      if(path.startsWith("/api/submissions/")) receiptReads.push(path);
      if(path==="/api/runs"&&options.method==="POST"&&createReply) return createReply(JSON.parse(options.body));
      if(path==="/api/v3/spending"&&spendingReply) return spendingReply(options);
      if(path.startsWith("/api/submissions/")&&receiptResponse) return receiptResponse(path.split("/").pop(),options);
      if(path==="/api/workspaces"&&scopeResponse) return scopeResponse(options);
      if(path.startsWith("/api/submissions/")&&lookupReply) return lookupReply(path.split("/").pop());
      if (suggestion && path==="/api/topic-suggestion") {
        if (waitForSuggestion) await waitForSuggestion;
        if (editWhileWaiting) nodes.get("topic").value="Edited while Gemini was working.";
        return Response.json({workspace_id:"default",workspace_scope:currentScope,suggestion});
      }
      if (suggestion && path==="/api/workspaces") {
        const checked=workspaceChecks?.shift();
        if (checked instanceof Error) throw checked;
        return Response.json({active,workspace_scope:checked??activeScope});
      }
      const response=await fetch(base+path,{...options,headers:{...options.headers,Authorization:ownerAuth}});
      if ((suggestion || currentScope!=="default") && path==="/api/runs" && options.method!=="POST") {
        const data=await response.json();
        return Response.json({...data,workspace_scope:currentScope,topic_suggestions_enabled:true,topic_suggestions:true});
      }
      if (currentScope==="owner/default"&&path.startsWith("/api/submissions/")) {
        const data=await response.json();
        return Response.json({...data,admission:{...data.admission,workspace_scope:currentScope}});
      }
      if(options.method==="POST"&&drop) {
        await response.text();
        throw Error("connection lost before receiving acknowledgement");
      }
      return response;
    }};
  vm.runInNewContext(pageSource,context);
  async function ready() {
    for(let i=0;i<100;i++){
      if(expectedPaused ? nodes.get("connection").textContent==="Account connected" : !nodes.get("queue").disabled) return;
      await new Promise(r=>setTimeout(r,10));
    }
    throw Error("Create did not load the workspace.");
  }
  return {nodes,sent,wires,receiptReads,visited,storageChanges,ready,dom,submit:async()=>{await ready();return nodes.get("new").handlers.submit({preventDefault(){}})},
    check:async()=>{await ready();return nodes.get("check-submission").handlers.click()},
    changeScope:async scope=>{currentScope=scope;await context.refresh();},
    hide:()=>{dom.hidden=true;events.visibilitychange?.();},
    pagehide:()=>windowEvents.pagehide?.()};
}
async function checkAuthoritativeOutcomes(base) {
  drafts.clear();
  const denied=page(base,{createReply:payload=>Response.json({error:"Correct the selected settings.",id:null,
    admission:{status:"rejected",safe_to_start_new:true,request_id:payload.request_id,workspace_scope:"default"}},{status:409})});
  await denied.submit();
  assert.equal(drafts.size,0,"only a scoped authoritative rejection frees the draft");
  assert.equal(denied.nodes.get("confirm").checked,false,"correction requires a fresh explicit approval");
  assert.match(denied.nodes.get("error").textContent,/Correct/);
  const first=denied.sent[0].request_id;
  denied.nodes.get("confirm").checked=true;
  denied.nodes.get("topic").value="The corrected settings";
  await denied.submit();
  assert.notEqual(denied.sent[1].request_id,first);
  const unknown=page(base,{createReply:()=>Response.json({error:"Another request may still be in progress."},{status:409}),
    lookupReply:id=>Response.json({id:null,admission:{status:"unknown",safe_to_start_new:false,request_id:id,workspace_scope:"default"}})});
  await unknown.submit();
  const retained=unknown.sent[0].request_id;
  await unknown.check();
  assert.equal(JSON.parse([...drafts.values()][0]).id,retained,"a lookup miss is never proof of non-admission");
  unknown.nodes.get("topic").value="Changed while outcome unknown";
  await unknown.submit();
  assert.equal(unknown.sent.length,1);
  drafts.clear();
  let finish;
  const gate=new Promise(resolve=>{finish=resolve});
  const stale=page(base,{createReply:async payload=>{await gate;return Response.json({id:randomUUID(),
    admission:{status:"admitted",safe_to_start_new:false,request_id:payload.request_id,workspace_scope:"default"}})}});
  const pending=stale.submit();
  for(let i=0;i<50&&!stale.sent.length;i++) await new Promise(r=>setTimeout(r,5));
  await stale.changeScope("other/default");
  finish();await pending;
  assert.equal(stale.visited.length,0,"a delayed old-scope success must not navigate the new scope");
  assert.equal(drafts.size,1,"the old scope retains its recovery identity");
  drafts.clear();
  console.log("PASS: authoritative rejection correction, unknown lookup retention, fresh approval and delayed scope fencing.");
}
async function checkWireBoundRecovery(base) {
  const key="cutline.pending-create.v1";
  const sha=value=>createHash("sha256").update(value,"utf8").digest("hex");
  const payload={topic:"Which kind of light reaches the Moon?",voice:"Charon",mode:"live",cap:550,confirmed:true};
  const id=randomUUID();
  const signature=sha(JSON.stringify(payload));
  const legacy=JSON.stringify({id,signature});
  const current={id,signature,scope:"default",wire_format:"create-live-json-v1",
    wire_sha256:sha(JSON.stringify({...payload,request_id:id}))};
  const unknown=(expectedScope="default")=>requestId=>Response.json({id:null,admission:{
    status:"unknown",safe_to_start_new:false,request_id:requestId,workspace_scope:expectedScope}});
  let unexpected=0;
  const noPost=()=>{unexpected++; return Response.json({error:"Unexpected POST"},{status:503});};

  drafts.set(key,legacy);
  const older=page(base,{currentScope:"owner/default",lookupReply:unknown("owner/default"),createReply:noPost});
  await older.ready();
  assert.deepEqual(older.receiptReads,[],"mount does not check a pending receipt");
  await older.submit();
  assert.deepEqual(older.wires,[],"v1 has no full-wire proof to upgrade into a retry");
  await older.check();
  assert.deepEqual(older.receiptReads,["/api/submissions/"+id],"v1 owner alias retains explicit readback");
  assert.equal(drafts.get(key),legacy);
  assert.match(older.nodes.get("submission-status").textContent,/cannot verify its original submission bytes/);
  drafts.clear();

  const wrong=JSON.stringify({...current,wire_sha256:"0".repeat(64)});
  drafts.set(key,wrong);
  const altered=page(base,{lookupReply:unknown(),createReply:noPost});
  await altered.submit();
  assert.deepEqual(altered.wires,[],"matching legacy signature is not enough when the full-wire digest differs");
  assert.match(altered.nodes.get("submission-status").textContent,/bytes cannot be verified/);
  await altered.check();
  assert.equal(drafts.get(key),wrong);
  drafts.clear();

  for (const changed of [{scope:"another-account/default"}, {wire_format:"future-format"}]) {
    const invalid=JSON.stringify({...current,...changed});
    drafts.set(key,invalid);
    const held=page(base,{lookupReply:unknown(),createReply:noPost});
    await held.submit();
    assert.deepEqual(held.wires,[]);
    assert.deepEqual(held.receiptReads,[]);
    assert.equal(drafts.get(key),invalid,"unknown or foreign stamp is preserved but not used");
    drafts.clear();
  }

  const disk=page(base,{silentStorageWrite:true,createReply:noPost});
  await disk.submit();
  assert.deepEqual(disk.wires,[],"an apparent save with no exact storage readback is not a send");
  assert.equal(disk.nodes.get("topic").value,payload.topic);
  assert.equal(drafts.size,0);

  async function pauseFinalDigest(change) {
    let release, calls=0;
    const digestGate=new Promise(resolve=>{release=resolve;});
    const digest=async (...args)=>{
      if (++calls===2) await digestGate;
      return webcrypto.subtle.digest(...args);
    };
    const candidate=page(base,{digest,createReply:noPost});
    await candidate.ready();
    const pending=candidate.submit();
    try {
      for(let i=0;i<100&&calls<2;i++) await new Promise(resolve=>setTimeout(resolve,10));
      assert.equal(calls,2,"the mocked exact-wire digest was reached");
      await change(candidate);
    } finally { release(); }
    await pending;
    assert.deepEqual(candidate.wires,[],"no original bytes should be sent after the final check fails");
    assert.deepEqual(candidate.storageChanges,[],"no storage set or remove is attempted after the final check fails");
    assert.equal(drafts.size,0,"no pending record should be created");
    return candidate;
  }
  await pauseFinalDigest(page=>page.changeScope("another-account/default"));
  for (const [field, name, newValue] of [
    ["topic","value","A revised brief"],
    ["cap","value","5.51"],
    ["confirm","checked",false],
  ]) {
    const changed=await pauseFinalDigest(page=>{page.nodes.get(field)[name]=newValue;});
    assert.equal(changed.nodes.get(field)[name],newValue);
    assert.match(changed.nodes.get("error").textContent,/changed.*review/i);
  }
  assert.equal(unexpected,0);
  console.log("PASS: no passive receipt lookup, legacy read-only recovery, exact wire mismatch and write hold.");
}
async function checkReceiptEpoch(base) {
  const key="cutline.pending-create.v1", marker="8".repeat(64), id=randomUUID(), run=randomUUID();
  const pending=JSON.stringify({id,signature:"7".repeat(64)}), seen="/api/submissions/"+id;
  const reply=value=>Response.json(value,{headers:{"X-Cutline-Create-Receipt":marker}});
  const admitted={id:run,admission:{status:"admitted",request_id:id,workspace_scope:"default",safe_to_start_new:false}};
  const freshScope=()=>reply({workspace_scope:"default"});
  const request=(opts)=>{
    assert.equal(opts.method,"GET");assert.equal(opts.redirect,"error");
    assert.equal(opts.headers["X-Cutline-Create-Receipt"],marker);
    return opts.signal;
  };
  function held() {
    let reached,finish;
    const started=new Promise(resolve=>{reached=resolve;});
    const response=new Promise(resolve=>{finish=resolve;});
    return {started,response,reached,finish};
  }
  for (const transition of ["workspace","hidden","pagehide"]) {
    drafts.set(key,pending);
    const gate=held();
    let scopes=0;
    const f=page(base,{receiptMarker:marker,receiptResponse:(got,opts)=>{
      assert.equal(got,id);
      const signal=request(opts);
      if (transition==="workspace") {gate.reached(signal);return gate.response;}
      return reply(admitted);
    },scopeResponse:opts=>{
      scopes++;gate.reached(request(opts));return gate.response;
    }});
    await f.ready();
    const copy=f.nodes.get("submission-status").textContent;
    assert.deepEqual(f.receiptReads,[]);
    const action=f.check();
    let signal;
    try {
      signal=await Promise.race([gate.started,new Promise((_,reject)=>{
        const t=setTimeout(()=>reject(Error("The expected synthetic read did not reach its gate.")),1000);
        t.unref();
      })]);
      assert.equal(signal.aborted,false);
      if (transition==="workspace") await f.changeScope("other/default");
      else f[transition==="hidden"?"hide":"pagehide"]();
      assert.equal(signal.aborted,true);
    } finally {gate.finish(transition==="workspace"?reply(admitted):freshScope());}
    await action;
    assert.deepEqual(f.receiptReads,[seen]);assert.equal(scopes,transition==="workspace"?0:1);
    assert.deepEqual(f.visited,[]);assert.deepEqual(f.sent,[]);assert.deepEqual(f.storageChanges,[]);
    assert.equal(drafts.get(key),pending);
    assert.equal(f.nodes.get("submission-status").textContent,copy,"a stale completion must not change copy");
  }
  for (const malformed of [
    {...admitted,id:"not-a-run-id"},
    {...admitted,admission:{...admitted.admission,status:"unknown",id:null,safe_to_start_new:false}},
    {id:null,admission:{...admitted.admission,status:"rejected",safe_to_start_new:"true"}}
  ]) {
    drafts.set(key,pending);
    let scopes=0;
    const f=page(base,{receiptMarker:marker,receiptResponse:()=>reply(malformed),
      scopeResponse:()=>{scopes++;return freshScope();}});
    await f.check();
    assert.equal(scopes,0,"malformed data cannot start a second read");
    assert.deepEqual(f.receiptReads,[seen]);assert.deepEqual(f.visited,[]);assert.deepEqual(f.storageChanges,[]);
    assert.equal(drafts.get(key),pending);
  }
  drafts.set(key,pending);
  let scopes=0;
  const exact=page(base,{receiptMarker:marker,receiptResponse:()=>reply(admitted),
    scopeResponse:()=>{scopes++;return freshScope();}});
  await exact.check();
  assert.deepEqual(exact.receiptReads,[seen]);assert.equal(scopes,1);
  assert.deepEqual(exact.visited,["/runs/"+run]);assert.deepEqual(exact.sent,[]);
  assert.deepEqual(exact.storageChanges,["remove"]);
  assert.equal(drafts.size,0);
}
async function checkReadOnlyPredecessorRoundtrip(base,pausedBase) {
  assert.match(pausedBase,/^http:\/\/127\.0\.0\.1:\d+$/,"the predecessor case requires its paused loopback Studio");
  const prior=fs.readFileSync(priorPath);
  assert.equal(createHash("sha256").update(prior).digest("hex"),"f08258656507fbcf427bafad9d5b19222b157bf784794829fd45bb637584cdf6","exact previous handler bytes");
  assert.equal(drafts.size,0);
  const brief="A private synthetic brief for a saved request";
  let original;
  const current=page(base,{initialTopic:brief,createReply:payload=>{
    original=payload.request_id;
    // Lose this private synthetic attempt before it reaches the service. The
    // real scoped read then returns unknown, without granting safe-new.
    throw Error("Offline fixture transport did not deliver the request.");
  }});
  await current.submit();
  assert.equal(current.wires.length,1);
  const key="cutline.pending-create.v1", retained=drafts.get(key);
  assert.equal(JSON.parse(retained).id,original);
  assert.equal(JSON.parse(retained).wire_sha256,createHash("sha256").update(current.wires[0],"utf8").digest("hex"));
  assert(!retained.includes(brief),"full brief stays out of temporary browser storage");

  const predecessor=page(pausedBase,{pageSource:prior.toString("utf8"),expectedPaused:true,initialTopic:""});
  await predecessor.ready();
  assert.equal(predecessor.nodes.get("queue").disabled,true);
  assert.equal(predecessor.nodes.get("topic").value,"");
  assert.deepEqual(predecessor.wires,[]);
  assert.deepEqual(predecessor.receiptReads,[]);
  const idPath="/api/submissions/"+original;
  await predecessor.check();
  assert.match(predecessor.nodes.get("submission-status").textContent,/hasn’t appeared yet/);
  assert.deepEqual(predecessor.receiptReads,[idPath]);
  assert.deepEqual(predecessor.storageChanges,[]);
  assert.deepEqual(predecessor.visited,[]);
  assert.equal(drafts.get(key),retained);
  // The paused app disables the original submit handler; do not exercise an
  // unrestricted predecessor. The fixture transport perimeter denies writes.
  predecessor.nodes.get("topic").value=brief;
  await predecessor.submit();
  assert.deepEqual(predecessor.sent,[]);
  assert.equal(drafts.get(key),retained);

  const returned=page(base,{initialTopic:""});
  await returned.ready();
  assert.equal(returned.nodes.get("topic").value,"");
  assert.match(returned.nodes.get("submission-status").textContent,/brief text wasn’t saved/);
  assert.deepEqual(returned.receiptReads,[]);
  assert.deepEqual(returned.wires,[]);
  await returned.check();
  assert.deepEqual(returned.receiptReads,[idPath]);
  assert.deepEqual(returned.storageChanges,[]);
  assert.deepEqual(returned.sent,[]);
  assert.deepEqual(returned.visited,[]);
  assert.equal(drafts.get(key),retained,"the old visit may not replace the pending command");
  const authorization={Authorization:ownerAuth};
  for (const address of [base,pausedBase]) {
    const runResponse=await fetch(address+"/api/runs",{headers:authorization});
    assert.equal(runResponse.status,200);
    assert.deepEqual((await runResponse.json()).runs,[]);
    const receipt=await fetch(address+idPath,{headers:authorization});
    assert.equal(receipt.status,200);
    const value=await receipt.json();
    assert.equal(value.id,null);
    assert.deepEqual(value.admission,{status:"unknown",safe_to_start_new:false,request_id:original,workspace_scope:"default",
                                    reason_code:"OUTCOME_UNKNOWN"});
  }
  // Scope the shared browser-storage double back to the unrelated existing cases.
  drafts.clear();
  console.log("PASS: immutable pending identity survives a write-disabled predecessor roundtrip, explicit original Check only.");
}
async function checkRunsView() {
  function item(tag="native") {return {tag,dataset:{},children:[],handlers:{},textContent:"",
      setAttribute(){},querySelectorAll(){return[]},
      append(...children){this.children.push(...children);},
      replaceChildren(...children){this.children=children;},
      addEventListener(k,fn){this.handlers[k]=fn;}};}
  const list=item(), status=item(), filter=item(), error=item();
  filter.value="all";
  const data={workspace_id:"default",workspace_scope:"default",live:false,
    runs:[{id:randomUUID(),mode:"live",topic:"A saved idea",state:"hold"},
          {id:randomUUID(),mode:"live",topic:"A moving idea",state:"running"}]};
  let poll;
  const context={document:{querySelector:()=>null,getElementById:id=>({runs:list,"runs-filter":filter,connection:status,error}[id]),createElement:item},
    location:{pathname:"/runs"},fetch:async()=>Response.json(data),setInterval:fn=>{poll=fn;}};
  vm.runInNewContext(source,context);
  for(let i=0;i<30&&!list.children.length;i++) await new Promise(r=>setTimeout(r,5));
  assert.deepEqual(list.children.map(x=>x.dataset.state),["hold","running"]);
  filter.value="hold";
  filter.handlers.change({target:filter});
  assert.deepEqual(list.children.map(x=>x.dataset.state),["hold"]);
  const stable=list.children[0];
  poll();
  await new Promise(r=>setTimeout(r,20));
  assert.equal(list.children[0],stable,"unchanged polls must not replace a focused row");
  filter.value="finished";
  filter.handlers.change({target:filter});
  assert.match(list.children[0].children[0].textContent,/No runs match/);
  console.log("PASS: production Runs filters survive polling without replacing unchanged rows.");
}
async function checkOnboarding() {
  const js=fs.readFileSync("web/onboarding.js","utf8");
  const scope="fixture-member/default";
  async function run(key,{failKey=false}={}) {
    const els=Object.fromEntries(["setup","setup-fields","setup-error","setup-status","setup-name","setup-brief","setup-key",
      "setup-back","setup-skip","setup-next","setup-example","setup-reload","workspace-step","brief-step","key-step","setup-step","title",
      "setup-description","tracker-workspace","tracker-brief","tracker-provider"]
      .map(id=>[id,{value:"",disabled:true,focus(){},setAttribute(name,value){this[name]=value;},addEventListener(_event,fn){this.submit=fn}}]));
    els["setup-name"].value="Science";
    els["setup-brief"].value="Shorts about the planets";
    els["setup-key"].value=key;
    const sent=[],visited=[];
    vm.runInNewContext(js,{
      document:{querySelector:()=>null,getElementById:id=>els[id]},location:{replace:path=>visited.push(path)},
      fetch:async(path,opts)=>{
        if (opts.method==="POST") {
          assert.equal(opts.headers["X-Cutline-Workspace"],scope);
          sent.push([path,JSON.parse(opts.body)]);
          if (path==="/api/providers/account-key"&&failKey) return Response.json({error:"Key format invalid."},{status:400});
        }
        return Response.json({onboarding_required:true,workspace_scope:scope});
      }});
    for(let i=0;els["setup-fields"].disabled&&i<30;i++) await new Promise(r=>setTimeout(r,5));
    assert.equal(els["setup-fields"].disabled,false);
    const event={preventDefault(){}};
    await els.setup.submit(event);
    assert.equal(els["setup-step"].textContent,"STEP 2 OF 3");
    assert.equal(els["setup-name"].disabled,true);
    assert.equal(els["setup-brief"].disabled,false);
    const brief=els["setup-brief"].value;
    els["setup-example"].submit();
    assert.equal(els["setup-brief"].value,brief,"an example must not overwrite the user's brief");
    els["setup-back"].submit();
    assert.equal(els["setup-step"].textContent,"STEP 1 OF 3");
    assert.equal(els["setup-name"].value,"Science");
    await els.setup.submit(event);
    await els.setup.submit(event);
    assert.equal(els["setup-step"].textContent,"STEP 3 OF 3");
    assert.equal(els["tracker-provider"]["aria-current"],"step");
    assert.equal(sent.length,0);
    if (key) await els.setup.submit(event);
    else await els["setup-skip"].submit();
    return {els,sent,visited};
  }
  const skip=await run("");
  assert.deepEqual(skip.sent.map(([path])=>path),["/api/settings"]);
  assert.deepEqual(skip.visited,["/create"]);
  const valid=await run("local-test-only-key");
  assert.deepEqual(valid.sent.map(([path])=>path),["/api/settings","/api/providers/account-key"]);
  assert.equal(valid.els["setup-key"].value,"");
  assert.deepEqual(valid.visited,["/create"]);
  const invalid=await run("local-test-only-invalid",{failKey:true});
  assert.deepEqual(invalid.visited,[]);
  assert.match(invalid.els["setup-error"].textContent,/Workspace saved.*Gemini key not saved/);
  assert.equal(invalid.els["setup-fields"].disabled,false);
  console.log("PASS: Google account onboarding saves workspace first, key is optional, and key errors stay recoverable.");
}
(async()=>{
  await checkOnboarding();
  await checkRunsView();
  const base=process.argv[2], api=async path=>(await fetch(base+path,{headers:{Authorization:ownerAuth}})).json();
  await checkAuthoritativeOutcomes(base);
  await checkWireBoundRecovery(base);
  await checkReceiptEpoch(base);
  await checkReadOnlyPredecessorRoundtrip(base,process.argv[3]);
  const a=page(base,{drop:true});
  await a.submit();
  assert.equal(a.sent.length,1);
  assert.equal((await api("/api/runs")).runs.length,1);
  assert(!a.nodes.get("submission-recovery").hidden);
  const exactWire=a.wires[0];
  const exactStored=[...drafts.values()][0];
  assert(!exactStored.includes("Moon"));
  assert.equal(JSON.parse(exactStored).scope,"default");
  assert.equal(JSON.parse(exactStored).wire_format,"create-live-json-v1");
  assert.equal(JSON.parse(exactStored).wire_sha256,createHash("sha256").update(exactWire,"utf8").digest("hex"));
  const b=page(base,{initialTopic:""});
  await b.ready();
  assert(!b.nodes.get("submission-recovery").hidden);
  assert.equal(b.nodes.get("topic").value,"","the earlier user brief is not restored after reload");
  assert.match(b.nodes.get("submission-status").textContent,/brief text wasn’t saved.*Check saved submission.*re-enter the same brief and settings to retry/);
  assert.deepEqual(b.wires,[]);
  assert.deepEqual(b.receiptReads,[]);
  b.nodes.get("topic").value="Another topic entirely";
  await b.submit();
  assert.equal(b.sent.length,0);
  // Explicit re-entry of the same normalized brief is needed for a retry.
  b.nodes.get("topic").value="   Which kind of light reaches the Moon?   ";
  await b.submit();
  assert.equal(a.sent[0].request_id,b.sent[0].request_id);
  assert.deepEqual(b.wires,[exactWire],"explicit same-settings retry after reload sends exactly the original JSON bytes");
  assert.equal((await api("/api/runs")).runs.length,1);
  assert.equal(drafts.size,0);
  const c=page(base,{drop:true});
  await c.submit();
  assert.notEqual(c.sent[0].request_id,a.sent[0].request_id);
  const differentAccount=page(base,{currentScope:"abc123/default"});
  await differentAccount.ready();
  assert(!differentAccount.nodes.get("submission-status").textContent);
  const d=page(base,{currentScope:"owner/default"});
  await d.ready();
  assert(!d.nodes.get("submission-recovery").hidden);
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
  const idea={description:"A new draft about exoplanet weather",signal:"Exoplanet weather",source:"https://trends.google.com/trending?geo=IN"};
  const blank=page(base,{suggestion:idea});
  await blank.ready();
  blank.nodes.get("topic").value="";
  await blank.nodes.get("suggest-topic").handlers.click();
  assert.deepEqual(blank.sent,[{confirmed:true}]);
  assert.equal(blank.nodes.get("topic").value,idea.description);
  assert.equal(blank.nodes.get("suggest-signal").textContent,idea.signal);
  assert.deepEqual(blank.visited,[]);
  const original={description:"What if daylight lasted two months? Follow a traveler on Mercury.",signal:null,source:null};
  const evergreen=page(base,{suggestion:original});
  await evergreen.ready();
  evergreen.nodes.get("topic").value="";
  await evergreen.nodes.get("suggest-topic").handlers.click();
  assert.deepEqual(evergreen.sent,[{confirmed:true}]);
  assert.equal(evergreen.nodes.get("topic").value,original.description);
  assert.equal(evergreen.nodes.get("suggest-evidence").hidden,true);
  assert.match(evergreen.nodes.get("suggest-status").textContent,/Original workspace prompt added/);
  assert.deepEqual(evergreen.visited,[]);
  let release;
  const busy=page(base,{suggestion:idea,waitForSuggestion:new Promise(resolve=>{release=resolve})});
  await busy.ready();
  const prompt=busy.nodes.get("topic"), suggest=busy.nodes.get("suggest-topic"), queue=busy.nodes.get("queue");
  prompt.value="";
  suggest.focus();
  const pending=suggest.handlers.click();
  assert.equal(prompt.disabled,true);
  assert.equal(prompt.attributes["aria-busy"],"true");
  assert.equal(queue.disabled,true);
  assert.equal(suggest.disabled,true);
  await suggest.handlers.click();
  await busy.nodes.get("new").handlers.submit({preventDefault(){}});
  assert.deepEqual(busy.sent,[{confirmed:true}]);
  release();
  await pending;
  assert.equal(prompt.disabled,false);
  assert.equal(queue.disabled,false);
  assert.equal(prompt.attributes["aria-busy"],"false");
  assert.equal(busy.dom.activeElement,prompt);

  let fail;
  const failing=page(base,{suggestion:idea,waitForSuggestion:new Promise((_,reject)=>{fail=reject})});
  await failing.ready();
  const existing=failing.nodes.get("topic"), originalText="My own workspace draft";
  existing.value=originalText;
  failing.nodes.get("suggest-topic").focus();
  const failed=failing.nodes.get("suggest-topic").handlers.click();
  assert.equal(existing.disabled,true);
  failing.nodes.get("voice").focus();
  fail(Error("The suggestion connection timed out."));
  await failed;
  assert.equal(existing.disabled,false);
  assert.equal(existing.value,originalText);
  assert.equal(failing.nodes.get("queue").disabled,false);
  assert.equal(failing.dom.activeElement,failing.nodes.get("voice"));
  assert.match(failing.nodes.get("suggest-status").textContent,/may already have been called/);
  assert.match(failing.nodes.get("suggest-status").textContent,/separate charge/);
  assert.doesNotMatch(failing.nodes.get("suggest-status").textContent,/still reserved/);
  assert.deepEqual(failing.sent,[{confirmed:true}]);
  assert.doesNotMatch(failing.nodes.get("suggest-topic").textContent,/saved suggestion/i);
  const reconnect=page(base,{suggestion:idea,workspaceChecks:[Error("connection lost"),"default","default"]});
  await reconnect.ready();
  const reconnectTopic=reconnect.nodes.get("topic"), reconnectButton=reconnect.nodes.get("suggest-topic");
  reconnectTopic.value="";
  await reconnectButton.handlers.click();
  assert.equal(reconnectTopic.disabled,false);
  assert.equal(reconnectTopic.value,"");
  assert.match(reconnectButton.textContent,/Check saved suggestion/);
  assert.match(reconnect.nodes.get("suggest-status").textContent,/without calling Gemini again/);
  reconnectTopic.value="New text while connection was down";
  await reconnectButton.handlers.click();
  assert.deepEqual(reconnect.sent,[{confirmed:true}]);
  assert.equal(reconnectTopic.value,"New text while connection was down");
  assert.equal(reconnect.nodes.get("suggest-preview").textContent,idea.description);
  await reconnect.nodes.get("apply-suggestion").handlers.click();
  assert.equal(reconnectTopic.value,idea.description);
  const wrong=page(base,{suggestion:idea,workspaceChecks:[Error("connection lost"),"another/default"]});
  await wrong.ready();
  wrong.nodes.get("topic").value="";
  await wrong.nodes.get("suggest-topic").handlers.click();
  await wrong.nodes.get("suggest-topic").handlers.click();
  assert.deepEqual(wrong.sent,[{confirmed:true}]);
  assert.equal(wrong.nodes.get("topic").value,"");
  assert.equal(wrong.nodes.get("suggest-preview").hidden,true);
  assert.doesNotMatch(wrong.nodes.get("suggest-topic").textContent,/saved suggestion/i);
  assert.equal(wrong.nodes.get("suggest-topic").disabled,true);
  const edited=page(base,{suggestion:idea,editWhileWaiting:true});
  await edited.ready();
  edited.nodes.get("topic").value="";
  await edited.nodes.get("suggest-topic").handlers.click();
  assert.equal(edited.nodes.get("topic").value,"Edited while Gemini was working.");
  assert.equal(edited.nodes.get("suggest-preview").textContent,idea.description);
  await edited.nodes.get("apply-suggestion").handlers.click();
  assert.equal(edited.nodes.get("topic").value,idea.description);
  const switched=page(base,{suggestion:idea,active:"different"});
  await switched.ready();
  switched.nodes.get("topic").value="";
  await switched.nodes.get("suggest-topic").handlers.click();
  assert.equal(switched.nodes.get("topic").value,"");
  assert.match(switched.nodes.get("suggest-status").textContent,/workspace changed/i);
  assert.equal(switched.nodes.get("topic").disabled,false);
  assert.equal(switched.nodes.get("queue").disabled,true);
  assert.equal(switched.nodes.get("suggest-topic").disabled,true);
  assert.equal((await api("/api/runs")).runs.length,2);
  const switchedAccount=page(base,{suggestion:idea,currentScope:"first/default",activeScope:"second/default"});
  await switchedAccount.ready();
  switchedAccount.nodes.get("topic").value="";
  await switchedAccount.nodes.get("suggest-topic").handlers.click();
  assert.equal(switchedAccount.nodes.get("topic").value,"");
  assert.match(switchedAccount.nodes.get("suggest-status").textContent,/workspace changed/i);
  const spendingPage=page(base,{suggestion:idea,spendingReply:opts=>{
    assert.notEqual(opts.method,"POST");
    assert.equal(opts.headers["X-Cutline-Workspace"],"default");
    return Response.json({attempts:[
      {attempt_id:"suggestion:one",disposition:"reserved"},
      {attempt_id:"suggestion:already-exposed",disposition:"exposure"},
      {attempt_id:"fixture:other",disposition:"reserved"}
    ]},{headers:{"X-Cutline-Workspace":"default"}});
  }});
  await spendingPage.ready();
  await spendingPage.nodes.get("suggest-spend-check").handlers.click();
  assert.match(spendingPage.nodes.get("suggest-spend-status").textContent,/^1 saved suggestion reservation /);
  assert.deepEqual(spendingPage.sent,[]);
  const staleSpending=page(base,{suggestion:idea,activeScope:"someone-else",spendingReply:()=>Response.json(
    {attempts:[{attempt_id:"suggestion:private",disposition:"reserved"}]},
    {headers:{"X-Cutline-Workspace":"default"}})});
  await staleSpending.ready();
  await staleSpending.nodes.get("suggest-spend-check").handlers.click();
  assert.match(staleSpending.nodes.get("suggest-spend-status").textContent,/unavailable/i);
  assert.doesNotMatch(staleSpending.nodes.get("suggest-spend-status").textContent,/1 saved/i);
  assert.deepEqual(staleSpending.sent,[]);
  console.log("PASS: suggestion hold check is read-only and hides stale-account results");
  console.log("PASS: trend-based and original topic suggestions fill an empty field, preserve concurrent edits, reject stale workspace, and never queue a Short");
  console.log("PASS: lost acknowledgement + reload, canonical retry, changed-settings fence, intentional repeat, read-only recovery, storage fail-closed, input correction");
})().catch(error=>{console.error(error); process.exitCode=1});
