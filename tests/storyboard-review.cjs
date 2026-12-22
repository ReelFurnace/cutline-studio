"use strict";
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const [base,rid,auth]=process.argv.slice(2);
const route="/api/runs/"+rid;

function element(tag) {
  const e={tag,id:"",children:[],attrs:{},handlers:new Map(),textTracks:[{mode:"hidden"}],
    isConnected:true,open:false,readyState:2,duration:8,_time:0,hidden:false,paused:true,
    setAttribute(k,v){this.attrs[k]=v;},removeAttribute(k){delete this.attrs[k];},
    addEventListener(k,fn){this.handlers.set(k,fn);},removeEventListener(k){this.handlers.delete(k);},
    append(...children){for(const child of children){child.parentNode=this;this.children.push(child);}},
    replaceChildren(...children){this.children=[];this.append(...children);},
    get childElementCount(){return this.children.length;},
    get firstElementChild(){return this.children[0];},
    get lastElementChild(){return this.children.at(-1);},
    replaceWith(newNode){const i=this.parentNode.children.indexOf(this);this.parentNode.children[i]=newNode;newNode.parentNode=this.parentNode;},
    querySelector(selector){return selector==="video"?this.children.find(x=>x.tag==="video"):null;},
    set src(url){this._src=url;queueMicrotask(()=>this.handlers.get("loadeddata")?.());},
    get src(){return this._src;},
    set currentTime(value){this._time=value;queueMicrotask(()=>this.handlers.get("seeked")?.());},
    get currentTime(){return this._time;},
    getContext(){return {drawImage:video=>{this.thumbnailTime=video.currentTime;}};},
    contains(node){return this===node||this.children.some(child=>child.contains(node));},
    load(){this.unloaded=true;},scrollIntoView(){},focus(){this.hasFocus=true;},showModal(){this.open=true;},close(){this.open=false;}
  };
  return e;
}
const nodes=Object.fromEntries(["connection","run-title","run-detail","run-recovery-status","error","replacement","replace-cancel","replace-heading","replace-confirm","replacement-quote"].map(id=>[id,element("native")]));
const videos=[], requests=[];
const context={document:{querySelector:()=>null,getElementById:id=>nodes[id],createElement:tag=>{
      const node=element(tag);if(tag==="video") videos.push(node);return node;}},
    location:{pathname:"/runs/"+rid},navigator:{},setInterval(){},setTimeout,clearTimeout,URL,
    fetch:(path,options)=>{requests.push([path,options.method||"GET",options.body]);return fetch(base+path,{
      ...options,headers:{...options.headers,Authorization:"Basic "+auth}
    });}};
(async()=>{
  const response=await fetch(base+route,{headers:{Authorization:"Basic "+auth}});
  const data=await response.json();
  assert.equal(data.storyboard.length,4);
  assert.deepEqual(data.storyboard.map(x=>x.start),[0,2,4,6]);
  assert.ok(!JSON.stringify(data).includes("never-public"));
  assert.equal(await fetch(base+route+"/video").then(x=>x.status),401);
  assert.equal(await fetch(base+route+"/video",{headers:{Authorization:"Basic "+auth,Range:"bytes=0-3"}})
    .then(async x=>[x.status,await x.text()]).then(x=>x.join(":")),"206:offl");
  vm.runInNewContext(fs.readFileSync("web/studio.js","utf8"),context);
  for(let i=0;i<50&&!videos.length;i++) await new Promise(r=>setTimeout(r,10));
  const player=videos[0], body=nodes["run-detail"];
  const board=body.lastElementChild.children.find(x=>x.className==="storyboard");
  assert.ok(board);
  assert.equal(board.children[0].textContent,"Storyboard");
  assert.equal(body.lastElementChild.children[0],board);
  context.navigator.connection={saveData:true};
  board.open=true;
  await board.handlers.get("toggle")();
  assert.equal(videos.length,1);
  assert.match(board.children[2].textContent,/Thumbnails are unavailable/i);
  assert.equal(board.lastElementChild.children[0].children[1].type,"button");
  delete context.navigator.connection;
  assert.equal(player.src,route+"/video");
  player.currentTime=.25;
  board.open=true;
  await board.handlers.get("toggle")();
  const cards=board.lastElementChild.children;
  assert.deepEqual(cards.map(card=>card.firstElementChild.thumbnailTime),[1,3,5,7]);
  assert.deepEqual(cards.map(card=>card.firstElementChild.hidden),[false,false,false,false]);
  assert.equal(player.currentTime,.25);
  assert.equal(player.paused,true);
  assert.equal(videos.length,2);
  assert.equal(videos[1].src,player.src);
  assert.equal(videos[1].unloaded,true);
  assert.equal(board.children[2].hidden,true);
  const jump=cards[2].children[1];
  assert.equal(jump.attrs["aria-controls"],"run-video-preview");
  jump.onclick();
  assert.equal(player.currentTime,4);
  assert.equal(player.hasFocus,true);
  assert.equal(player.paused,true);
  data.state="approved";
  context.result=data;
  vm.runInNewContext("render(result)",context);
  assert.equal(body.lastElementChild.children.find(x=>x.className==="storyboard"),board);
  assert.equal(board.open,true);
  context.held={...data,state:"hold",mode:"live",exposure:10,cap:550,
      public_error:"Script output invalid",steps:[{name:"script",state:"rejected"}],
      replacement:{name:"script",ceiling:10,kind:"script_output"},
      actions:{resume:{eligible:false,message:"Review the paid replacement."},
        replace:{eligible:true,message:"Explicit confirmation is required.",quote:{name:"script",ceiling:10,kind:"script_output",quote_id:"a".repeat(64)}}}};
  // This synthetic held response models the older server as a whole. Mixing
  // its unversioned quote with a newer envelope must not authorise replacement.
  for(const key of ["api_version","execution_schema","execution_revision_id","action_version"]) delete context.held[key];
  vm.runInNewContext("liveEnabled=true; render(held)",context);
  const retry=body.lastElementChild.children.find(n=>n.className==="buttons").children[0];
  assert.match(retry.textContent,/Retry script/);
  retry.onclick();
  assert.equal(nodes.replacement.open,true);
  assert.match(nodes["replacement-quote"].textContent,/\$0\.10/);
  assert.match(nodes["replacement-quote"].textContent,/continues within your original run cap/);
  vm.runInNewContext('render({...held,replacement:null,steps:[{name:"script",state:"uncertain"}],actions:{resume:{eligible:false,message:"Gemini may already have accepted the request. Reconcile its original exposure before retrying."},replace:{eligible:false}}})',context);
  assert.match(nodes["run-recovery-status"].textContent,/already have accepted/);
  assert.ok(!body.lastElementChild.children.some(n=>n.className==="buttons"));
  assert.ok(requests.every(([,method])=>method==="GET"));
  // Go back to the real stored run. Actual authenticated WSGI handlers must
  // accept the exact version the current reader saw for both local actions.
  await context.refresh();
  const look=(root,label)=>root.textContent===label?root:root.children.map(n=>look(n,label)).find(Boolean);
  const version=data.action_version;
  assert.equal(version,"cutline.saved-action.v1");
  await look(body,"MP4 with captions").onclick();
  assert.ok(look(body,"Download captioned MP4"));
  await look(body,"Approve Short").onclick();
  const after=await fetch(base+route,{headers:{Authorization:"Basic "+auth}}).then(r=>r.json());
  assert.equal(after.state,"approved");
  assert.deepEqual(requests.filter(r=>r[1]==="POST").map(([r,,b])=>[r,JSON.parse(b)]),
    [[route+"/video-captioned",{action_version:version}],[route+"/approve",{action_version:version}]]);
  console.log("PASS: completed storyboard points, same protected video source, independent thumbnails, seek and persistence.");
})().catch(e=>{console.error(e);process.exitCode=1;});
