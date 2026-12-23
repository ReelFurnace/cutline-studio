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
  let active = true, mediaPanel = null, player = null;
  function showMedia(value) {
    const roles = ["video", "captions", "timeline", "verify"];
    const revisions = roles.map(role => value.artifacts?.[role]?.revision_id);
    if (!revisions.every(id => typeof id === "string" && /^asset_[a-f0-9]{32}$/.test(id))) throw new Error();
    const base = "/api/v3/runs/" + run + "/library-export-media/" + revisions.join("/") + "/";
    const actions = ["video", "captions", "download-video", "download-captions"];
    if (!actions.every(action => value.media?.[action] === base + action)) throw new Error();

    mediaPanel = document.createElement("section");
    mediaPanel.className = "review-playback panel";
    mediaPanel.setAttribute("aria-label", "Verified saved export");
    player = document.createElement("video");
    player.controls = true;
    player.preload = "metadata";
    player.playsInline = true;
    player.setAttribute("aria-label", "Exact saved video");
    const track = document.createElement("track");
    track.kind = "captions";
    track.label = "Saved captions";
    track.src = value.media.captions;
    player.addEventListener("error", stop, {once: true});
    track.addEventListener("error", stop, {once: true});
    player.append(track);
    const links = document.createElement("ul");
    for (const [action, label] of [["download-video", "Download MP4"], ["download-captions", "Download captions (VTT)"]]) {
      const item = document.createElement("li"), link = document.createElement("a");
      link.href = value.media[action];
      link.textContent = label;
      item.append(link);
      links.append(item);
    }
    mediaPanel.append(player, links);
    status.after(mediaPanel);
    player.src = value.media.video;
    status.textContent = "Exact saved export verified (" +
      (value.duration_frames / value.fps).toFixed(2) + " seconds). Creative approval is not assessed here.";
  }
  function stop() {
    if (player) {
      player.pause();
      player.removeAttribute("src");
      player.replaceChildren();
      player.load();
      player = null;
    }
    mediaPanel?.remove();
    mediaPanel = null;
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
        if (value.media !== undefined) showMedia(value);
      }
    } catch (_) { stop(); }
  }
  void check();
})();
