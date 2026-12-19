"use strict";
(() => {
  const choices=new Map();
  let openChoice=null,invalidFocusQueued=false;
  const visibleViewport=()=>({
    width:document.documentElement.clientWidth,
    top:window.visualViewport?.offsetTop||0,
    height:window.visualViewport?.height||document.documentElement.clientHeight,
  });
  const el=(tag,cls)=>{const node=document.createElement(tag);node.className=cls;return node;};
  function polishSelect(select) {
    if (select.multiple||select.size>1||choices.has(select)||!("showPopover" in HTMLElement.prototype)) return;
    const wrap=el("div","choice"), trigger=el("button","choice-trigger");
    const caption=el("span","choice-label"), popup=el("div","choice-popup"), feedback=el("p","choice-error");
    const caret=document.createElementNS("http://www.w3.org/2000/svg","svg");
    caret.setAttribute("class","choice-caret");caret.setAttribute("viewBox","0 0 20 20");caret.setAttribute("aria-hidden","true");
    const path=document.createElementNS(caret.namespaceURI,"path");
    path.setAttribute("d","m5 7.5 5 5 5-5");path.setAttribute("stroke","currentColor");path.setAttribute("fill","none");path.setAttribute("stroke-width","1.5");caret.append(path);
    const id=select.id+"-chooser";
    trigger.id=id;trigger.type="button";trigger.setAttribute("role","combobox");trigger.setAttribute("aria-haspopup","listbox");
    trigger.setAttribute("aria-expanded","false");trigger.setAttribute("aria-controls",id+"-list");
    popup.id=id+"-list";popup.setAttribute("role","listbox");popup.setAttribute("popover","auto");
    feedback.id=id+"-error";feedback.hidden=true;
    feedback.setAttribute("role","status");
    const textLabel=select.getAttribute("aria-label")||Array.from(select.labels||[]).map(label=>label.textContent.trim()).join(" ")||select.name||"Choose an option";
    trigger.setAttribute("aria-label",textLabel);popup.setAttribute("aria-label",textLabel);
    const described=select.getAttribute("aria-describedby");
    const describe=()=>trigger.setAttribute("aria-describedby",[described,feedback.hidden?"":feedback.id].filter(Boolean).join(" "));
    describe();
    for (const label of select.labels||[]) label.addEventListener("click",event=>{
      if (wrap.contains(event.target)) return;
      event.preventDefault();trigger.focus();
    });
    trigger.append(caption,caret);
    select.before(wrap);wrap.append(select,trigger,popup,feedback);
    select.classList.add("choice-native");select.tabIndex=-1;select.setAttribute("aria-hidden","true");
    let entries=[],active=-1,typeahead="",typedAt=0,signature="";
    const canChoose=o=>!o.hidden&&!o.disabled&&!o.parentElement?.disabled;
    const present=()=>popup.matches(":popover-open");
    function position() {
      if (!present()) return;
      const r=trigger.getBoundingClientRect(), v=visibleViewport(), bottom=v.top+v.height;
      if (r.bottom<v.top||r.top>bottom) {close();return;}
      const below=bottom-r.bottom-6,above=r.top-v.top-6,up=above>below&&below<210;
      const maxHeight=Math.max(44,Math.min(272,up?above:below));
      const width=Math.max(0,Math.min(r.width,v.width-12));
      popup.style.width=width+"px";
      popup.style.left=Math.max(6,Math.min(r.left,v.width-width-6))+"px";
      popup.style.maxHeight=maxHeight+"px";
      const height=Math.min(popup.scrollHeight+2,maxHeight);
      popup.style.top=Math.max(v.top+5,up?r.top-height-5:r.bottom+5)+"px";
    }
    function mark(index,scroll=false) {
      active=index;
      entries.forEach(({row,option},i)=>{
        row.toggleAttribute("data-active",i===index);
        row.setAttribute("aria-selected",String(option.index===select.selectedIndex));
      });
      const entry=entries[index];
      if (entry&&present()) {
        trigger.setAttribute("aria-activedescendant",entry.row.id);
        if (scroll) {
          const r=entry.row.getBoundingClientRect(),p=popup.getBoundingClientRect();
          if (r.top<p.top) popup.scrollTop-=p.top-r.top;
          else if (r.bottom>p.bottom) popup.scrollTop+=r.bottom-p.bottom;
        }
      } else trigger.removeAttribute("aria-activedescendant");
    }
    function sync() {
      const opts=Array.from(select.options);
      const next=JSON.stringify(opts.map(o=>[o.label,o.value,canChoose(o),o.hidden]));
      trigger.disabled=select.matches(":disabled")||!opts.some(canChoose);
      trigger.setAttribute("aria-required",String(select.required));
      caption.textContent=opts[select.selectedIndex]?.label||"No options available";
      trigger.title=caption.textContent;
      const visible=opts.filter(o=>!o.hidden);
      if (next!==signature) {
        signature=next;
        entries=visible.map(option=>{
          const row=el("div","choice-option");
          row.id=id+"-option-"+option.index;row.setAttribute("role","option");
          row.setAttribute("aria-disabled",String(!canChoose(option)));
          row.textContent=option.label;
          return {option,row};
        });
        popup.replaceChildren(...entries.map(x=>x.row));
        active=entries.findIndex(x=>x.option.index===select.selectedIndex&&canChoose(x.option));
      } else {
        // Saving settings may replace every option with an identical new node.
        // Keep the rows to preserve focus, but never keep detached options.
        entries.forEach((entry,index)=>{entry.option=visible[index];});
      }
      if (trigger.disabled&&present()) close();
      if (!feedback.hidden&&select.validity.valid) {
        feedback.hidden=true;trigger.removeAttribute("aria-invalid");describe();
      }
      mark(active);
      position();
    }
    function close() {
      if (present()) popup.hidePopover();
      if (openChoice===api) openChoice=null;
      trigger.setAttribute("aria-expanded","false");trigger.removeAttribute("aria-activedescendant");
      active=-1;typeahead="";
    }
    function find(start,direction) {
      for (let i=start;i>=0&&i<entries.length;i+=direction) if (canChoose(entries[i].option)) return i;
      return -1;
    }
    function show(direction=1) {
      sync();
      if (trigger.disabled||present()) return;
      openChoice?.close();
      popup.showPopover();openChoice=api;
      trigger.setAttribute("aria-expanded","true");
      const selected=entries.findIndex(x=>x.option.index===select.selectedIndex&&canChoose(x.option));
      position();
      mark(selected>=0?selected:find(direction===1?0:entries.length-1,direction),true);
    }
    function choose(index) {
      const entry=entries[index];
      if (!entry||!canChoose(entry.option)||trigger.disabled) return;
      if (select.options[entry.option.index]!==entry.option) {sync();return;}
      const changed=select.selectedIndex!==entry.option.index;
      select.selectedIndex=entry.option.index;close();sync();trigger.focus();
      if (changed) {
        select.dispatchEvent(new Event("input",{bubbles:true}));
        select.dispatchEvent(new Event("change",{bubbles:true}));
      }
    }
    const api={sync,close,position};
    choices.set(select,api);
    popup.addEventListener("toggle",()=>{if (!present()) close();});
    popup.addEventListener("click",event=>{
      const index=entries.findIndex(x=>x.row===event.target.closest('[role="option"]'));
      if (index>=0) choose(index);
    });
    trigger.addEventListener("click",()=>present()?close():show());
    trigger.addEventListener("keydown",event=>{
      const key=event.key;
      if (key==="Tab") {close();return;}
      if (key==="Escape"&&present()) {
        event.preventDefault();event.stopPropagation();close();return;
      }
      if (["ArrowDown","ArrowUp","Home","End","Enter"," "].includes(key)) {
        event.preventDefault();
        if (!present()) {show(key==="ArrowUp"||key==="End"?-1:1);return;}
        if (key==="Enter"||key===" ") {choose(active);return;}
        const forward=key==="ArrowDown"||key==="Home";
        const start=key==="Home"?0:key==="End"?entries.length-1:active<0?(forward?0:entries.length-1):active+(forward?1:-1);
        const index=find(start,forward?1:-1);
        if (index>=0) mark(index,true);
        return;
      }
      if (key.length===1&&!event.ctrlKey&&!event.metaKey&&!event.altKey) {
        event.preventDefault();show();
        const now=Date.now();typeahead=now-typedAt>650?key.toLocaleLowerCase():typeahead+key.toLocaleLowerCase();typedAt=now;
        const search=[active,...entries.map((_,i)=>(active+1+i)%entries.length)];
        const index=search.find(i=>entries[i]&&canChoose(entries[i].option)&&entries[i].option.label.toLocaleLowerCase().startsWith(typeahead));
        if (index!==undefined) mark(index,true);
      }
    });
    select.addEventListener("invalid",event=>{
      event.preventDefault();sync();
      trigger.setAttribute("aria-invalid","true");feedback.hidden=false;
      feedback.textContent=select.validationMessage||"Choose an option.";describe();
      if (!invalidFocusQueued&&!trigger.disabled) {
        invalidFocusQueued=true;queueMicrotask(()=>{invalidFocusQueued=false;trigger.focus();});
      }
    });
    for (const event of ["input","change","reelfurnace:choice-sync"]) select.addEventListener(event,sync);
    const observer=new MutationObserver(sync);
    observer.observe(select,{childList:true,subtree:true,characterData:true,attributes:true,attributeFilter:["disabled","selected","value","required","label","hidden"]});
    let parent=select.parentElement;
    while (parent) {
      if (parent.tagName==="FIELDSET") observer.observe(parent,{attributes:true,attributeFilter:["disabled"]});
      parent=parent.parentElement;
    }
    sync();
  }
  function polishPassword(input) {
    const wrap=el("div","password-field"),button=el("button","password-toggle");
    button.type="button";
    button.setAttribute("aria-controls",input.id);
    input.before(wrap);wrap.append(input,button);
    function setShown(show){
      input.type=show?"text":"password";
      button.textContent=show?"Hide":"Show";
      button.setAttribute("aria-label",show?"Hide key":"Show key");
      button.setAttribute("aria-pressed",String(show));
    }
    setShown(false);
    button.addEventListener("click",()=>setShown(input.type==="password"));
    input.addEventListener("reelfurnace:conceal",()=>setShown(false));
  }
  // The Director must keep its length select and all submit/recovery controls native.
  const directorIntentsOnly=document.currentScript?.hasAttribute("data-director-intent-pickers");
  const selector=directorIntentsOnly?"main #director-narration,main #director-factual":"main select[id]";
  for (const select of document.querySelectorAll(selector)) polishSelect(select);
  if (!directorIntentsOnly) {
    for (const input of document.querySelectorAll('main input[type="password"][id]')) polishPassword(input);
  }
  document.addEventListener("reset",()=>queueMicrotask(()=>choices.forEach(choice=>choice.sync())));
  window.addEventListener("resize",()=>openChoice?.position());
  window.addEventListener("scroll",()=>openChoice?.position(),{passive:true});
  window.visualViewport?.addEventListener("resize",()=>openChoice?.position());
})();
