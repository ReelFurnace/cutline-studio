"use strict";
(() => {
  const body=document.body, sidebar=document.getElementById("studio-sidebar");
  const menu=document.getElementById("sidebar-menu"), toggle=document.getElementById("sidebar-collapse");
  if (!sidebar || !menu || !toggle) return;
  const mobile=matchMedia("(max-width: 720px)");
  let compact=false, open=false;
  try {compact=localStorage.getItem("reelfurnace.sidebar")==="compact";} catch {}
  function render() {
    body.classList.toggle("nav-compact",!mobile.matches && compact);
    body.classList.toggle("nav-open",mobile.matches && open);
    const expanded=mobile.matches ? open : !compact;
    menu.setAttribute("aria-expanded",String(mobile.matches && open));
    menu.setAttribute("aria-label",open ? "Close navigation" : "Open navigation");
    const label=expanded ? "Collapse sidebar" : "Expand sidebar";
    toggle.setAttribute("aria-expanded",String(expanded));
    toggle.setAttribute("aria-label",label);
    toggle.title=label;
    toggle.firstElementChild.textContent=expanded ? "«" : "»";
    toggle.lastElementChild.textContent=label;
  }
  menu.addEventListener("click",()=>{open=!open;render();});
  toggle.addEventListener("click",()=>{
    if (mobile.matches) open=!open;
    else {
      compact=!compact;
      try {localStorage.setItem("reelfurnace.sidebar",compact ? "compact" : "expanded");} catch {}
    }
    render();
  });
  document.addEventListener("keydown",event=>{
    if (event.key==="Escape" && open) {open=false;render();menu.focus();}
  });
  document.addEventListener("click",event=>{
    if (open && !sidebar.contains(event.target) && !menu.contains(event.target)) {open=false;render();}
  });
  mobile.addEventListener("change",()=>{open=false;render();});
  render();
})();
