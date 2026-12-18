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

/* A one-use private draft handoff. Never a generation or consent path. */
(() => {
  "use strict";
  const TTL = 5 * 60_000, MAX_OPEN = 16;
  const leaseKey = "cutline.plan-handoff.leases.v1";
  const lockName = "cutline.plan-handoff.v1";
  const id = /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/;
  const workspaceId = /^(default|[a-f0-9]{32})$/;
  const scopeKey = scope => "cutline.plan-handoff.input.v1:owner/" + scope;
  const unavailable = () => new Error("The private brief handoff cannot be verified.");
  const available = () => isSecureContext && typeof navigator.locks?.request === "function"
    && typeof crypto.randomUUID === "function";
  const validBrief = brief => typeof brief === "string" && brief.length <= 750 && brief.trim().length >= 4;
  function locked(fn) {
    if (!available()) throw unavailable();
    return navigator.locks.request(lockName, fn);
  }
  async function verify(scope) {
    if (!workspaceId.test(scope || "")) throw unavailable();
    const identity = "owner/" + scope;
    const response = await fetch("/api/v3/director/create-brief-handoff", {
      method: "GET", cache: "no-store", credentials: "same-origin", redirect: "error",
      headers: {"X-Cutline-Workspace": scope, "X-Cutline-Review-Scope": identity},
    });
    if (!response.ok || response.headers.get("X-Cutline-Workspace") !== scope
        || response.headers.get("X-Cutline-Review-Scope") !== identity) throw unavailable();
    const value = await response.json();
    if (value?.version !== 1 || value.eligible !== true
        || value.account_id !== "owner" || value.workspace_id !== scope) throw unavailable();
  }
  function leases(now) {
    const stored = localStorage.getItem(leaseKey);
    if (stored === null) return {};
    if (stored.length > 1600) throw unavailable();
    const value = JSON.parse(stored);
    if (!value || Array.isArray(value) || typeof value !== "object"
        || Object.entries(value).some(([nonce, expiry]) => !id.test(nonce) || !Number.isSafeInteger(expiry)))
      throw unavailable();
    const active = Object.fromEntries(Object.entries(value).filter(([, expiry]) => expiry > now && expiry <= now + TTL));
    if (Object.keys(active).length !== Object.keys(value).length) localStorage.setItem(leaseKey, JSON.stringify(active));
    return active;
  }
  function nonce(path, hash) {
    const value = hash?.startsWith("#create-brief=") ? hash.slice("#create-brief=".length) : "";
    return path === "/director" && id.test(value) ? value : null;
  }
  function stage(scope, brief, canStage) {
    if (!validBrief(brief)) throw unavailable();
    return locked(async () => {
      await verify(scope);
      if (!canStage()) throw unavailable();
      const now = Date.now(), active = leases(now), token = crypto.randomUUID();
      if (!id.test(token) || Object.hasOwn(active, token) || Object.keys(active).length >= MAX_OPEN)
        throw unavailable();
      const expiry = now + TTL;
      // Cross-tab storage contains only random, expiring one-use leases. The
      // brief itself is confined to this tab's session and never in navigation.
      active[token] = expiry;
      localStorage.setItem(leaseKey, JSON.stringify(active));
      try {
        sessionStorage.setItem(scopeKey(scope), JSON.stringify({version: 1, scope, token, expiry, brief}));
      } catch (error) {
        delete active[token];
        localStorage.setItem(leaseKey, JSON.stringify(active));
        throw error;
      }
      const params = new URLSearchParams({workspace_scope: scope, review_scope: "owner/" + scope});
      return "/director?" + params + "#create-brief=" + token;
    });
  }
  function apply(scope, token, canApply, use) {
    if (!id.test(token || "")) throw unavailable();
    return locked(async () => {
      await verify(scope);
      if (!canApply()) throw unavailable();
      const now = Date.now(), key = scopeKey(scope), raw = sessionStorage.getItem(key);
      if (!raw || raw.length > 4800) throw unavailable();
      const input = JSON.parse(raw), active = leases(now);
      if (input?.scope === scope && input.token === token && Number.isSafeInteger(input.expiry) && input.expiry <= now)
        sessionStorage.removeItem(key);
      if (!input || input.version !== 1 || input.scope !== scope || input.token !== token
          || !Number.isSafeInteger(input.expiry) || input.expiry <= now
          || !Object.hasOwn(active, token) || active[token] !== input.expiry || !validBrief(input.brief))
        throw unavailable();
      // One lease across copies of sessionStorage. Remove it while holding the
      // origin-wide lock, then clear this tab's transient entry before applying.
      delete active[token];
      localStorage.setItem(leaseKey, JSON.stringify(active));
      sessionStorage.removeItem(key);
      use(input.brief);
    });
  }
  window.CutlinePlanHandoff = Object.freeze({available, apply, stage, nonce, verify});
})();
