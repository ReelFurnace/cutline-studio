"use strict";
(() => {
  const body=document.body, sidebar=document.getElementById("studio-sidebar");
  const toggle=document.getElementById("sidebar-collapse");
  if (!sidebar||!toggle) return;
  const mobile=matchMedia("(max-width: 720px)");
  let compact=false,open=false;
  try {compact=localStorage.getItem("reelfurnace.sidebar")==="compact";} catch {}
  function render() {
    body.classList.toggle("nav-compact",!mobile.matches&&compact);
    body.classList.toggle("nav-open",mobile.matches&&open);
    const expanded=mobile.matches?open:!compact;
    const label=expanded?"Collapse sidebar":"Expand sidebar";
    toggle.setAttribute("aria-expanded",String(expanded));
    toggle.setAttribute("aria-label",label);
    toggle.title=label;
    toggle.lastElementChild.textContent=label;
  }
  function close(focus=false) {
    if (!open) return;
    open=false;render();
    if (focus) toggle.focus();
  }
  toggle.addEventListener("click",()=>{
    if (mobile.matches) open=!open;
    else {
      compact=!compact;
      try {localStorage.setItem("reelfurnace.sidebar",compact?"compact":"expanded");} catch {}
    }
    render();
  });
  document.addEventListener("keydown",event=>{
    if (!event.defaultPrevented&&event.key==="Escape"&&open) close(true);
  });
  document.addEventListener("click",event=>{
    if (!sidebar.contains(event.target)) close();
  });
  mobile.addEventListener("change",()=>{open=false;render();});
  render();
})();
