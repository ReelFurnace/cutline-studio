(() => {
  const panel = document.querySelector("main");
  const claim = document.getElementById("claim");
  const button = document.getElementById("observe");
  const result = document.getElementById("observation");
  const unavailable = "No verified caption match is available for this claim. Factual support remains inconclusive.";
  let token = 0, pending = null;
  function clear() {
    token += 1;
    pending?.abort();
    pending = null;
    result.textContent = "";
  }
  function ms(value) {
    const mins = String(Math.floor(value / 60000)).padStart(2, "0");
    const sec = String(Math.floor((value % 60000) / 1000)).padStart(2, "0");
    return mins + ":" + sec + "." + String(value % 1000).padStart(3, "0");
  }
  function current(pin) {
    return pending === pin.controller && token === pin.token &&
      claim.value === pin.claim && panel.dataset.run === pin.run &&
      panel.dataset.session === pin.session && document.visibilityState === "visible";
  }
  async function check() {
    clear();
    const controller = new AbortController();
    pending = controller;
    const pin = {controller, token, claim: claim.value, run: panel.dataset.run,
      session: panel.dataset.session};
    const query = new URLSearchParams({run: pin.run, session: pin.session, claim: pin.claim});
    try {
      const response = await fetch(panel.dataset.endpoint + "?" + query, {
        credentials: "same-origin", cache: "no-store", redirect: "error",
        signal: controller.signal, headers: {"X-Cutline-Workspace": "default", "X-Cutline-Review-Scope": "owner/default"}
      });
      if (!current(pin)) return;
      if (!response.ok || response.headers.get("X-Cutline-Workspace") !== "default" ||
          response.headers.get("X-Cutline-Review-Scope") !== "owner/default") {
        result.textContent = unavailable;
        return;
      }
      const value = await response.json();
      if (!current(pin)) return;
      const range = value?.range_ms;
      if (value?.version !== 1 || value?.scope !== "owner/default" || value?.observation !== "saved_caption_match" ||
          value?.source !== "not_assessed" || value?.spoken !== "not_assessed" || value?.on_screen !== "not_assessed" ||
          value?.independent_review_required !== true || !Array.isArray(range) || range.length !== 2 ||
          !range.every(Number.isInteger) || range[0] < 0 || range[0] >= range[1] || range[1] > 60000) {
        result.textContent = unavailable;
        return;
      }
      // Confirm the current cookie scope again after the potentially long
      // retained evidence read. The earlier 200 is not reusable auth.
      const scope = await fetch(panel.dataset.scopeEndpoint, {
        credentials: "same-origin", cache: "no-store", redirect: "error",
        signal: controller.signal, headers: {"X-Cutline-Workspace": "default", "X-Cutline-Review-Scope": "owner/default"}
      });
      if (!current(pin)) return;
      if (!scope.ok || scope.headers.get("X-Cutline-Workspace") !== "default" ||
          scope.headers.get("X-Cutline-Review-Scope") !== "owner/default") {
        result.textContent = unavailable;
        return;
      }
      const fresh = await scope.json();
      if (!current(pin)) return;
      if (fresh?.version !== 1 || fresh?.scope !== "owner/default") {
        result.textContent = unavailable;
        return;
      }
      result.textContent = "Saved caption matches the declared text at " + ms(range[0]) + "\u2013" + ms(range[1]) +
        ". Spoken words, on-screen text and factual sources were not checked. Independent review is still needed.";
    } catch {
      if (current(pin)) result.textContent = unavailable;
    } finally {
      if (pending === controller) pending = null;
    }
  }
  claim.addEventListener("change", clear);
  window.addEventListener("focus", clear);
  window.addEventListener("blur", clear);
  document.addEventListener("visibilitychange", clear);
  window.addEventListener("pagehide", clear);
  window.addEventListener("pageshow", event => { if (event.persisted) clear(); });
  button.addEventListener("click", () => { void check(); });
})();
