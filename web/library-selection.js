/* Same-tab exact Library handoff. Holds only comparison metadata; no playback or mutation. */
(() => {
  "use strict";
  const runPattern = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
  const hashPattern = /^[a-f0-9]{64}$/;
  const scope = "owner/default";
  const prefix = "cutline.library-export-handoff.v1:";
  const lifetime = 30000;
  const hold = "This saved export could not be checked. Return to the Library and choose it again.";
  const open = document.getElementById("library-selection-open");
  if (open) {
    const status = document.getElementById("library-selection-status");
    const run = open.dataset.run, digest = open.dataset.selection;
    open.removeAttribute("data-selection");
    if (!status || !runPattern.test(run ?? "") || !hashPattern.test(digest ?? "")) return;
    open.disabled = false;
    open.addEventListener("click", () => {
      open.disabled = true;
      let key;
      try {
        const nonce = crypto.randomUUID();
        if (!runPattern.test(nonce)) throw new Error();
        key = prefix + nonce;
        const now = Date.now();
        sessionStorage.setItem(key, JSON.stringify({run, digest, scope, issued: now}));
        location.assign("/library/review/" + run + "?handoff=" + nonce);
      } catch (_) {
        try { if (key) sessionStorage.removeItem(key); } catch (_) {}
        status.textContent = hold;
        open.disabled = false;
      }
    });
    addEventListener("pageshow", event => {
      if (event.persisted) {
        open.disabled = true;
        status.textContent = "Reload the Library to check the current saved export.";
      }
    });
    return;
  }
  const status = document.getElementById("library-selection-review");
  if (!status) return;
  const run = status.dataset.run, clean = "/library/review/" + run;
  const query = new URLSearchParams(location.search);
  const nonces = query.getAll("handoff");
  const controller = new AbortController();
  let active = true;
  function stop() {
    active = false;
    controller.abort();
    status.textContent = hold;
  }
  addEventListener("pagehide", stop);
  addEventListener("pageshow", event => { if (event.persisted) stop(); });
  document.addEventListener("visibilitychange", () => { if (document.hidden) stop(); });
  async function check() {
    try {
      if (!runPattern.test(run ?? "") || location.pathname !== clean || location.hash ||
          query.size !== 1 || nonces.length !== 1 || !runPattern.test(nonces[0])) throw new Error();
      const key = prefix + nonces[0];
      const raw = sessionStorage.getItem(key);
      sessionStorage.removeItem(key);
      history.replaceState(null, "", clean);
      if (!raw || raw.length > 512 || document.hidden) throw new Error();
      const entry = JSON.parse(raw), age = Date.now() - entry?.issued;
      if (entry?.run !== run || entry.scope !== scope || typeof entry.digest !== "string" ||
          !hashPattern.test(entry.digest) || !Number.isSafeInteger(entry.issued) ||
          age < 0 || age > lifetime) throw new Error();
      status.textContent = "Checking the exact saved export…";
      const response = await fetch("/api/v3/runs/" + run + "/library-export-selection", {
        credentials: "same-origin", cache: "no-store", redirect: "error", signal: controller.signal,
        headers: {"X-Cutline-Workspace": "default", "X-Cutline-Review-Scope": scope,
          "X-Cutline-Library-Selection": entry.digest},
      });
      if (!response.ok || response.headers.get("X-Cutline-Workspace") !== "default" ||
          response.headers.get("X-Cutline-Review-Scope") !== scope) throw new Error();
      const value = await response.json();
      if (value.schema_version !== "cutline.library-export-selection.v1" ||
          value.run_id !== run || value.scope?.account_id !== "owner" || value.scope?.workspace_id !== "default" ||
          value.selection_digest !== entry.digest || !Number.isSafeInteger(value.duration_frames) ||
          value.duration_frames <= 0 || value.fps !== 30) throw new Error();
      if (active && !document.hidden) {
        status.textContent = "The exact saved revision was verified (" +
          (value.duration_frames / value.fps).toFixed(2) +
          " seconds). Playback and download are not available in this selection check.";
      }
    } catch (_) { stop(); }
  }
  void check();
})();
