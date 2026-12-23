/* Same-tab exact Library handoff and read-only private saved playback. */
(() => {
  "use strict";
  const runPattern = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
  const hashPattern = /^[a-f0-9]{64}$/;
  const scope = "owner/default";
  const prefix = "cutline.library-export-handoff.v1:";
  const lifetime = 30000;
  const hold = "This saved export could not be checked. Return to the Library and choose it again.";
  const inventory = document.getElementById("library-v3-inventory");
  if (inventory) {
    const list = document.getElementById("library-v3-rows");
    const note = document.getElementById("library-v3-status");
    const next = document.getElementById("library-v3-next");
    const restart = document.getElementById("library-v3-restart");
    const cursorPattern = /^v1\.[1-9][0-9]{0,18}\.[1-9][0-9]{0,11}\.[a-f0-9-]{36}\.[a-f0-9]{64}$/;
    const states = {queued: "Queued", running: "Running", hold: "On hold", review: "Review", cancelled: "Cancelled"};
    let cursor = null, request = null;
    const clearPage = message => {
      cursor = null;
      list.replaceChildren();
      note.textContent = message;
      next.hidden = true;
      restart.hidden = false;
    };
    async function showPage(mark = null, trigger = null) {
      if (request) return;
      const controller = new AbortController();
      const returnFocus = trigger !== null && document.activeElement === trigger;
      let focusTarget = null;
      request = controller;
      list.inert = true;
      list.setAttribute("aria-busy", "true");
      next.disabled = restart.disabled = true;
      note.textContent = "Loading saved V3 runs…";
      try {
        const headers = {"X-Cutline-Workspace": "default", "X-Cutline-Review-Scope": scope};
        if (mark !== null) headers["X-Cutline-Library-Cursor"] = mark;
        const response = await fetch("/api/v3/library-inventory", {cache: "no-store", credentials: "same-origin",
          redirect: "error", signal: controller.signal, headers});
        if (!response.ok || response.headers.get("X-Cutline-Review-Scope") !== scope ||
            response.headers.get("X-Cutline-Workspace") !== "default") throw new Error();
        const data = await response.json();
        if (request !== controller) return;
        if (data.schema_version !== "cutline.library-v3-inventory.v1" ||
            data.scope?.account_id !== "owner" || data.scope?.workspace_id !== "default" ||
            !Array.isArray(data.runs) || data.runs.length > 30 ||
            !(data.next_cursor === null || (typeof data.next_cursor === "string" && cursorPattern.test(data.next_cursor)))) {
          throw new Error();
        }
        const ids = new Set();
        const rows = data.runs.map(row => {
          if (typeof row?.run_id !== "string" || !runPattern.test(row.run_id) || ids.has(row.run_id) ||
              !Object.hasOwn(states, row.state) || !["check_required", "not_ready"].includes(row.export_status) ||
              !(row.selection_pin === null || (typeof row.selection_pin === "string" && hashPattern.test(row.selection_pin)))) {
            throw new Error();
          }
          ids.add(row.run_id);
          const li = document.createElement("li"), title = document.createElement("span");
          li.dataset.run = row.run_id;
          title.textContent = "Run " + row.run_id.slice(0, 8) + " · " + states[row.state];
          li.append(title);
          if (row.export_status === "check_required" && row.selection_pin) {
            const action = document.createElement("button");
            action.type = "button";
            action.textContent = "Check saved export";
            action.setAttribute("aria-label", "Check saved export for " + title.textContent);
            action.addEventListener("click", () => {
              action.disabled = true;
              let key;
              try {
                const nonce = crypto.randomUUID();
                if (!runPattern.test(nonce)) throw new Error();
                key = prefix + nonce;
                sessionStorage.setItem(key, JSON.stringify({run: row.run_id, digest: row.selection_pin,
                  mode: "inventory", scope, issued: Date.now()}));
                location.assign("/library/review/" + row.run_id + "?handoff=" + nonce);
              } catch (_) {
                try { if (key) sessionStorage.removeItem(key); } catch (_) {}
                note.textContent = hold;
                action.disabled = false;
              }
            });
            li.append(" ", action);
          } else if (row.state === "review") {
            li.append(" · No complete saved export registered");
          }
          return li;
        });
        cursor = data.next_cursor;
        list.replaceChildren(...rows);
        note.textContent = rows.length ? "Listed from saved metadata. Files are checked only when selected."
          : "No saved V3 runs on this page.";
        next.hidden = cursor === null;
        restart.hidden = mark === null;
        focusTarget = rows[0]?.querySelector("button") ?? rows[0] ?? note;
      } catch (_) {
        if (request === controller) {
          clearPage("This page could not be checked. Start again to reload saved V3 runs.");
          focusTarget = restart;
        }
      } finally {
        if (request === controller) {
          request = null;
          list.inert = false;
          list.removeAttribute("aria-busy");
          next.disabled = restart.disabled = false;
          if (returnFocus && focusTarget && (document.activeElement === trigger || document.activeElement === document.body)) {
            if (focusTarget.matches("li,p")) focusTarget.tabIndex = -1;
            focusTarget.focus();
          }
        }
      }
    }
    next.addEventListener("click", () => { if (cursor !== null) void showPage(cursor, next); });
    restart.addEventListener("click", () => { void showPage(null, restart); });
    addEventListener("pagehide", () => {
      request?.abort();
      request = null;
      clearPage("Start again to check the current workspace.");
      list.inert = false;
      list.removeAttribute("aria-busy");
      restart.disabled = false;
    });
    void showPage();
    return;
  }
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
    const actions = ["poster", "video", "captions", "download-video", "download-captions"];
    const exportData = value.export;
    const name = (revision, ext) => "reelfurnace-" + run + "-" + revision + "." + ext;
    if (!actions.every(action => value.media?.[action] === base + action) ||
        !Number.isSafeInteger(exportData?.width) || exportData.width <= 0 ||
        !Number.isSafeInteger(exportData?.height) || exportData.height <= 0 ||
        exportData.frame_count !== value.duration_frames || exportData.fps !== value.fps ||
        exportData.video_format !== "MP4" || exportData.captions_format !== "WebVTT" ||
        exportData.video_filename !== name(revisions[0], "mp4") ||
        exportData.captions_filename !== name(revisions[1], "vtt")) throw new Error();

    mediaPanel = document.createElement("section");
    mediaPanel.className = "review-playback panel";
    mediaPanel.setAttribute("aria-label", "Verified saved export");
    player = document.createElement("video");
    player.controls = true;
    player.preload = "metadata";
    player.playsInline = true;
    player.poster = value.media.poster;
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
    const details = document.createElement("dl");
    details.id = "library-selection-export-details";
    for (const [label, value] of [
      ["Video file", exportData.video_filename], ["Video format", "MP4"],
      ["Frame dimensions", exportData.width + " × " + exportData.height],
      ["Duration", (exportData.frame_count / exportData.fps).toFixed(2) + " seconds"],
      ["Caption file", exportData.captions_filename], ["Caption format", "WebVTT"],
      ["Technical verification", "Passed for this saved revision"],
      ["Creative approval", "Not assessed here"], ["Release", "Private offline export only"],
    ]) {
      const key = document.createElement("dt"), description = document.createElement("dd");
      key.textContent = label;
      description.textContent = value;
      details.append(key, description);
    }
    mediaPanel.append(player, details, links);
    status.after(mediaPanel);
    player.src = value.media.video;
    status.textContent = "Exact saved export verified (" +
      (value.duration_frames / value.fps).toFixed(2) + " seconds). Creative approval is not assessed here.";
  }
  function stop() {
    if (player) {
      player.pause();
      player.removeAttribute("src");
      player.removeAttribute("poster");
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
      const fromInventory = entry.mode === "inventory";
      if (!fromInventory && entry.mode !== undefined) throw new Error();
      const pinHeader = fromInventory ? "X-Cutline-Library-Inventory" : "X-Cutline-Library-Selection";
      status.textContent = "Checking the exact saved export…";
      const response = await fetch("/api/v3/runs/" + run + "/library-export-selection", {
        credentials: "same-origin", cache: "no-store", redirect: "error", signal: controller.signal,
        headers: {"X-Cutline-Workspace": "default", "X-Cutline-Review-Scope": scope,
          [pinHeader]: entry.digest},
      });
      if (!response.ok || response.headers.get("X-Cutline-Workspace") !== "default" ||
          response.headers.get("X-Cutline-Review-Scope") !== scope) throw new Error();
      const value = await response.json();
      if (value.schema_version !== "cutline.library-export-selection.v1" ||
          value.run_id !== run || value.scope?.account_id !== "owner" || value.scope?.workspace_id !== "default" ||
          (fromInventory ? value.inventory_pin : value.selection_digest) !== entry.digest ||
          !Number.isSafeInteger(value.duration_frames) ||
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
