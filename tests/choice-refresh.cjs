"use strict";
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
class Node {
  constructor(tag="") {
    this.tagName=tag;this.children=[];this.attrs={};this.events={};this.classList={add(){}};
    this.style={};this.validity={valid:true};this.scrollHeight=100;
  }
  setAttribute(k,v){this.attrs[k]=v;}
  removeAttribute(k){delete this.attrs[k];}
  toggleAttribute(k,on){if(on)this.attrs[k]="";else delete this.attrs[k];}
  getAttribute(k){return this.attrs[k]??null;}
  append(...nodes){this.children.push(...nodes);nodes.forEach(n=>n.parentElement=this);}
  replaceChildren(...nodes){this.children=[];this.append(...nodes);}
  before(node){this.wrapper=node;}
  getBoundingClientRect(){return {left:10,top:20,bottom:66,width:180};}
  addEventListener(k,fn){(this.events[k]??=[]).push(fn);}
  dispatchEvent(e){for (const fn of this.events[e.type]??[]) fn(e);}
  matches(selector){return selector===":popover-open"&&this.open===true;}
  showPopover(){this.open=true;}
  hidePopover(){this.open=false;}
  focus(){}
}
const select=new Node("SELECT");
Object.assign(select,{id:"models",labels:[],selectedIndex:0,name:"model"});
const makeOptions=()=>["one","two","three"].map((value,index)=>({
  value,label:value,index,parentElement:select,hidden:false,disabled:false,
}));
select.options=makeOptions();
const document={querySelectorAll(selector){return selector.includes("select")?[select]:[];},
  createElement:tag=>new Node(tag),createElementNS:(_ns,tag)=>new Node(tag),addEventListener(){},
  documentElement:{clientWidth:320,clientHeight:650}};
vm.runInNewContext(fs.readFileSync("web/controls.js","utf8"),{document,window:{addEventListener(){}},
  HTMLElement:Node,Event,MutationObserver:class {observe(){}},queueMicrotask});
const [,trigger,popup]=select.wrapper.children;
let values=[];
select.addEventListener("change",()=>values.push(select.options[select.selectedIndex].value));
function refresh() {
  // The HTML option index is zero once the original option is detached.
  for (const option of select.options) {option.parentElement=null;option.index=0;}
  select.options=makeOptions();
  select.dispatchEvent(new Event("reelfurnace:choice-sync"));
}
refresh();
trigger.dispatchEvent(new Event("click"));
popup.dispatchEvent({type:"click",target:{closest:()=>popup.children[1]}});
assert.equal(select.selectedIndex,1);
refresh();
for (const key of ["ArrowDown","End","Enter"])
  trigger.dispatchEvent({type:"keydown",key,preventDefault(){}});
assert.deepEqual(values,["two","three"]);
assert.equal(trigger.children[0].textContent,"three");
console.log("PASS: click and keyboard submit the intended selection after identical options are refreshed.");
