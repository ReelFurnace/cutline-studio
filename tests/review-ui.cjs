"use strict";
// Repository DOM harness; media decoding and native dialog rendering are not a
// browser acceptance test. Every API response comes from the real WSGI service.
const assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm"), readline = require("node:readline");
const {webcrypto} = require("node:crypto");
const [scenario, rid, selectedSession] = process.argv.slice(2), api = `/api/v3/runs/${rid}`;
const recoveryPath = api + "/offline-recovery";
const commandPath = api + "/offline-render-recovery-commands", intentPath = api + "/offline-render-recovery-intent";
let counter = 0;
const waiting = new Map(), allRequests = [];
const input = readline.createInterface({input: process.stdin});
input.on("line", line => { const item = JSON.parse(line); const done = waiting.get(item.id); waiting.delete(item.id); done(item); });
function rpc(message) {
  return new Promise(resolve => { const id = ++counter; waiting.set(id, resolve); process.stdout.write(JSON.stringify({id, ...message}) + "\n"); });
}
const tick = () => new Promise(resolve => setTimeout(resolve, 5));
async function until(predicate, description) {
  const deadline = Date.now() + 10000;
  while (!predicate()) { if (Date.now() > deadline) throw new Error(`Timed out: ${description}`); await tick(); }
}
function dom() {
  const registry = new Map(), docListeners = new Map(), windowListeners = new Map();
  let doc;
  class Node {
    constructor(tag) { this.tagName = tag.toUpperCase(); this.children = []; this.attributes = {}; this.listeners = new Map(); this.parentNode = null;
      this._text = ""; this._value = ""; this.hidden = false; this.disabled = false; this.checked = false; this.open = false; this.currentTime = 0; this.paused = true; this.loads = 0; this.pauses = 0; }
    set id(value) { this.attributes.id = value; registry.set(value, this); }
    get id() { return this.attributes.id || ""; }
    set textContent(value) { this._text = String(value); this.children = []; }
    get textContent() { return this._text + this.children.map(n => n.textContent).join(""); }
    set value(value) { this._value = String(value); this.hasValue = true; }
    get value() { return this.hasValue ? this._value : this.tagName === "SELECT" ? (this.options[0]?.value || "") : ""; }
    get options() { return this.querySelectorAll("option"); }
    append(...nodes) { for (let node of nodes) { if (typeof node === "string") { const text = new Node("text"); text.textContent = node; node = text; } node.parentNode = this; this.children.push(node); } }
    replaceChildren(...nodes) { this.children = []; this._text = ""; this.append(...nodes); }
    after(node) {
      const parent = this.parentNode;
      if (!parent) return;
      node.parentNode = parent; parent.children.splice(parent.children.indexOf(this) + 1, 0, node);
    }
    remove() {
      if (!this.parentNode) return;
      const siblings = this.parentNode.children;
      siblings.splice(siblings.indexOf(this), 1); this.parentNode = null;
    }
    setAttribute(key, value) { if (key === "id") this.id = value; else this.attributes[key] = String(value); }
    getAttribute(key) { return this.attributes[key] ?? null; }
    removeAttribute(key) { delete this.attributes[key]; if (key === "src") this.src = ""; }
    addEventListener(type, fn) { const listeners = this.listeners.get(type) || []; listeners.push(fn); this.listeners.set(type, listeners); }
    dispatch(type, extra = {}) {
      const event = {type, target: this, defaultPrevented: false, stopped: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; }, ...extra};
      let current = this;
      while (current) { for (const handler of current.listeners.get(type) || []) handler(event); if (event.stopped) break; current = current.parentNode; }
      return event;
    }
    click() { let node = this; while (node) { if (node.disabled) return; node = node.parentNode; } this.dispatch("click"); }
    querySelectorAll(tag) { return this.children.flatMap(n => [...(n.tagName.toLowerCase() === tag ? [n] : []), ...n.querySelectorAll(tag)]); }
    focus() { doc.activeElement = this; }
    pause() { this.paused = true; this.pauses++; }
    play() { throw new Error("The review client must not start playback automatically"); }
    load() { this.loads++; }
    showModal() { this.open = true; }
    close() { this.open = false; }
  }
  const root = new Node("root"), stack = [root];
  for (const token of fs.readFileSync("web/review.html", "utf8").matchAll(/<!--[\s\S]*?-->|<![^>]*>|<\/?[^>]+>|[^<]+/g)) {
    const text = token[0]; if (text.startsWith("<!")) continue;
    if (text.startsWith("</")) { stack.pop(); continue; }
    if (text.startsWith("<")) {
      const tag = text.match(/^<([\w-]+)/)?.[1]; if (!tag) continue;
      const node = new Node(tag);
      for (const attr of text.slice(tag.length + 1, -1).matchAll(/([\w-]+)(?:="([^"]*)")?/g)) {
        const [_, key, value] = attr;
        node.setAttribute(key, value || "");
        if (["hidden", "disabled", "checked", "required"].includes(key)) node[key] = true;
        else if (["value", "type", "href", "src"].includes(key)) node[key] = value || "";
      }
      stack.at(-1).append(node);
      if (!["meta", "link", "input", "img", "br", "hr", "track", "source"].includes(tag)) stack.push(node);
    } else stack.at(-1)._text += text;
  }
  const metadata = {scope: "default", account: "owner", workspace: "default", run: rid, session: ""};
  doc = {baseURI: "http://localhost/", activeElement: null, visibilityState: "visible", getElementById: id => registry.get(id), createElement: tag => new Node(tag),
    querySelector(selector) { const key = selector.match(/review-(.*)"/)[1]; return {content: metadata[key]}; },
    addEventListener(type, fn) { docListeners.set(type, fn); }};
  return {doc, metadata, registry, windowListeners, docListeners, window: {addEventListener(type, fn) { windowListeners.set(type, fn); }}};
}
function page(shared = new Map(), options = {}) {
  const state = dom(); state.storage = shared; state.requests = []; state.rehearsalCapabilityReads = 0;
  state.failNextRead = false; state.loseNextWrite = false; state.delayNextRead = false; state.releases = [];
  state.recoveryReleases = []; state.recoveryReplies = 0; state.commandReleases = [];
  const storage = {getItem: key => shared.get(key) || null, setItem(key, value) { if (state.storageBroken) throw new Error("Storage full"); shared.set(key, value); }, removeItem: key => shared.delete(key)};
  state.storageBroken = !!options.storageBroken;
  state.metadata.session = options.session || "";
  const request = async (path, opts = {}) => {
    assert.ok(path.startsWith("/api/v3/"), "only the dedicated V3 API is reachable");
    const message = {path, method: opts.method || "GET", body: opts.body, headers: opts.headers};
    state.requests.push(message); allRequests.push(message);
    assert.equal(opts.credentials, "same-origin"); assert.equal(opts.cache, "no-store");
    assert.equal(opts.headers["X-Cutline-Review-Scope"], "owner/default");
    if (state.missFactualRead && message.method === "GET" && path.endsWith("/factual-observations")) {
      state.missFactualRead = false;
      return {status: 404, ok: false, headers: {get: () => null}, json: async () => {
        state.missedFactualRead = true;
        return {code: "FACTUAL_OBSERVATIONS_UNAVAILABLE", error: "Injected absent claim read"};
      }};
    }
    if (state.failFactualRead && message.method === "GET" && path.endsWith("/factual-observations")) {
      state.failFactualRead = false;
      throw new Error("Optional factual read interrupted after Start commit");
    }
    if (state.unavailableMotion && path === "/api/v3/capabilities") throw new Error("No capability response");
    if (state.failNextRead && message.method === "GET") { state.failNextRead = false; throw new Error("Software fixture unavailable read"); }
    const hold = state.delayNextRead && message.method === "GET" && (path === "/api/v3/runs" || path === api || path.endsWith("/cost-projection"));
    if (hold) state.delayNextRead = false;
    const holdRecovery = state.delayNextRecovery && message.method === "GET" && path === recoveryPath;
    if (holdRecovery) state.delayNextRecovery = false;
    const modifyRecovery = path === recoveryPath ? state.recoveryResponse : null;
    const loseRecovery = path === recoveryPath && state.loseRecovery;
    const holdOriginalReceipt = scenario === "offline_recovery_command" &&
      message.method === "GET" && path === state.holdOriginalReceiptPath;
    if (holdOriginalReceipt) state.holdOriginalReceiptPath = null;
    const holdSeek = state.delayNextEvidence && message.method === "GET" && path.endsWith("/review-sessions/" + selectedSession);
    if (holdSeek) state.delayNextEvidence = false;
    const holdFactualPanel = state.delayFactualPanel && message.method === "GET" && path.endsWith("/factual-observations");
    if (holdFactualPanel) state.delayFactualPanel = false;
    const holdFactualReceipt = state.delayFactualReceipt && message.method === "GET"
      && path.endsWith("/factual-observations/" + state.delayFactualReceipt);
    if (holdFactualReceipt) state.delayFactualReceipt = null;
    const holdScope = state.delayNextScope && message.method === "GET" && path === "/api/v3/capabilities";
    if (holdScope) state.delayNextScope = false;
    const ambiguousScope = holdScope && state.ambiguousScope;
    const holdSave = state.delayNextReviewSave && message.method === "POST" && path.endsWith("/evidence");
    if (holdSave) state.delayNextReviewSave = false;
    const holdRehearsal = state.delayNextRehearsal && message.method === "POST" && path.endsWith("/repair-quote-rehearsal/prepare");
    if (holdRehearsal) state.delayNextRehearsal = false;
    const holdRehearsalProof = path === "/api/v3/repair-workbench"
      && state.delayRehearsalProbeAfter === state.rehearsalCapabilityReads;
    if (holdRehearsalProof) state.delayRehearsalProbeAfter = undefined;
    const rehearsalAck = scenario === "repair_rehearsal_ack_readback" && message.method === "POST"
      && path.endsWith("/repair-quote-rehearsal/acknowledge");
    if (rehearsalAck && state.loseAckBeforeDispatch) throw new Error("Fixture lost ACK before WSGI received it");
    const commandPost = path === commandPath && message.method === "POST";
    if (commandPost && state.loseBeforeCommand) {
      state.loseBeforeCommand = false;
      throw new Error("Fixture lost transport before real WSGI received the saved command");
    }
    const response = await rpc(message);
    if (holdFactualPanel || holdFactualReceipt) {
      assert.equal(response.status, 200, "the held factual response is real scoped WSGI success");
      assert.equal(response.headers["X-Cutline-Review-Scope"], "owner/default");
      const value = JSON.parse(response.body);
      assert.equal(value.run_id, rid);
      assert.ok(value.factual_observations);
      if (holdFactualReceipt) {
        assert.equal(value.factual_observation_receipt.status, "recorded");
        assert.ok(path.endsWith("/" + value.factual_observation_receipt.request_id));
      }
      await new Promise(resolve => {
        state[holdFactualPanel ? "heldFactualPanel" : "heldFactualReceipt"] = {resolve, signal: opts.signal, value};
      });
    }
    if (rehearsalAck && state.loseAckAfterCommit) {
      assert.equal(response.status, 201, "the actual WSGI acknowledgment committed");
      const value = JSON.parse(response.body), body = JSON.parse(message.body);
      assert.equal(value.status, "acknowledged");
      assert.equal(value.acknowledgement.receipt_id, body.receipt_id);
      assert.equal(value.acknowledgement.receipt_sha256, body.receipt_sha256);
      assert.equal(value.provider_dispatch_authorized, false);
      state.lostAcknowledgment = value;
      throw new Error("Fixture lost only the genuinely committed acknowledgment response");
    }
    if (rehearsalAck && state.dropRefusalBody) {
      assert.equal(response.status, 409, "fixture received an actual WSGI stale refusal");
      assert.equal(JSON.parse(response.body).code, "REPAIR_REHEARSAL_STALE");
      state.bodylessRefusalObserved = true;
      response.body = "";
    }
    if (holdOriginalReceipt) {
      // Relay the actual already-committed receipt unchanged, even if the
      // browser aborts before this synthetic transport releases its response.
      assert.equal(response.status, 200);
      assert.equal(response.headers["X-Cutline-Review-Scope"], "owner/default");
      const value = JSON.parse(response.body);
      assert.equal(value.run_id, rid);
      assert.equal(path, commandPath + "/" + value.request_id);
      assert.equal(value.outcome, "local_transition_committed");
      assert.equal(value.provider_dispatch_authorized, false);
      await new Promise(resolve => { state.heldOriginalReceipt = {resolve, signal: opts.signal}; });
    }
    if (options.heldCommandIntent && path === intentPath) {
      // Only mask the real scoped read in this negative DOM transport. The
      // native capped timeout is independently exercised in the WSGI suite.
      assert.equal(response.status, 200);
      assert.equal(JSON.parse(response.body).scope.workspace_id, "default");
      return {status: state.intentUnavailable ? 503 : 409, ok: false, headers: {get: () => null},
        json: async () => ({code: state.intentUnavailable ? "LOCAL_RECOVERY_OUTCOME_UNCONFIRMED" : "LOCAL_RECOVERY_HELD",
          error: "untrusted-fixture-detail"})};
    }
    if (commandPost && state.loseCommandAfterCommit) {
      assert.equal(response.status, 201, "an actual WSGI command committed before lost acknowledgement");
      assert.equal(JSON.parse(response.body).outcome, "local_transition_committed");
      await new Promise(resolve => state.commandReleases.push(resolve));
      throw new Error("Fixture lost acknowledgement of genuinely committed local command");
    }
    if (holdRehearsal) {
      assert.equal(response.status, 201, "delayed response came from actual WSGI commit");
      state.rehearsalSignal = opts.signal;
      await new Promise(resolve => state.releases.push(resolve));
    }
    if (holdSave) assert.ok(response.status === 200 || response.status === 201, "delayed save actually committed");
    if (scenario === "offline_recovery_status" && holdRecovery) {
      assert.equal(response.status, 200, "late proof was obtained from real scoped WSGI before its transport delay");
      assert.equal(JSON.parse(response.body).recovery.local_resume.reason_code, "READY_LOCAL_RESUME");
      await new Promise(resolve => state.recoveryReleases.push({resolve, signal: opts.signal}));
    }
    if (path === recoveryPath) {
      state.recoveryReplies++;
      if (loseRecovery) throw new Error("Fixture lost only the status response");
    }
    if (holdRehearsalProof) assert.equal(response.status, 200, "delayed workbench proof is a genuine scoped read");
    if (hold || holdSeek || holdScope || holdSave || holdRehearsalProof) await new Promise(resolve => state.releases.push(resolve));
    if (ambiguousScope) throw new Error("Fixture scope proof unavailable after transport delay");
    if (state.loseNextWrite && message.method === "POST") { state.loseNextWrite = false; throw new Error("Software fixture lost acknowledgement after server commit"); }
    return {status: response.status, ok: response.status >= 200 && response.status < 300,
      headers: {get: key => response.headers[key] || null}, json: async () => {
        const value = JSON.parse(response.body);
        if (state.mangleFactualAck && message.method === "POST" && path.endsWith("/factual-observations")) {
          assert.equal(response.status, 201);
          assert.equal(value.factual_observation_receipt.request_id, JSON.parse(message.body).request_id);
          value.factual_observation_receipt.request_id = "00000000-0000-4000-8000-000000000000";
          state.mangleFactualAck = false;
        }
        if (path === "/api/v3/repair-workbench" && response.status === 200 && value.quote_rehearsal === true) {
          state.rehearsalCapabilityReads++;
        }
        if (state.invalidHolds && value.fixture_holds) value.fixture_holds.groups[0].each_cents++;
        if (state.staleMotion && path === "/api/v3/capabilities" && value.motion_contract) {
          value.motion_contract.revision = "stale-motion-fixture";
          value.motion_contract.modes.text_to_video.size = [360, 640];
        }
        if (state.wrongTechnicalRevision && path.endsWith("/export-technical-status")) {
          value.execution_digest = "0".repeat(64); value.execution_revision_id = "execution_" + value.execution_digest;
        }
        if (state.unknownVerifyHold && path.endsWith("/export-technical-status")) value.verify_hold = "unsanitized-private-path";
        if (state.renderResourceResponse && path === api) state.renderResourceResponse(value);
        if (hold && scenario === "held_details" && path === api) {
          // This exact delayed response came from scoped WSGI. Mark JSON ingestion
          // only when the controller actually unwraps the delayed success.
          assert.equal(response.status, 200);
          assert.equal(value.id, rid);
          assert.equal(value.scope.workspace_id, "default");
          assert.equal(value.state, "hold");
          state.staleOutcomeJSONConsumed = true;
        }
        if (holdOriginalReceipt) state.originalReceiptJSONConsumed = true;
        if (scenario === "repair_rehearsal_ack_readback" && message.method === "GET"
            && path.endsWith("/repair-quote-rehearsal") && response.status === 200) {
          state.savedAcknowledgment = value;
        }
        if (modifyRecovery) modifyRecovery(value);
        if (path === intentPath && state.intentResponse && response.status === 200) state.intentResponse(value);
        if (options.malformedEvidence && path.endsWith("/review-sessions/" + selectedSession)) {
          value.evidence[0].artifact_sha256 = "0".repeat(64);
          value.evidence.push({...value.evidence[1], start_frame: -1});
        }
        if (state.invalidCosts && path.endsWith("/cost-projection")) value.revision_id = "different-revision";
        if (scenario === "future_envelope") value.api_version = "cutline.api.future";
        else if (scenario === "absent_envelope") delete value.api_version;
        return value;
      }};
  };
  const context = {document: state.doc, window: state.window, fetch: request, sessionStorage: storage, crypto: webcrypto,
    AbortController, TextEncoder, URL, setTimeout, clearTimeout, console, history: {replaceState(_state, _unused, path) { state.path = path; }}};
  if (options.observeOriginalReceiptDigest) {
    context.crypto = {
      randomUUID: webcrypto.randomUUID.bind(webcrypto),
      subtle: {async digest(...args) {
        const digest = await webcrypto.subtle.digest(...args);
        if (state.originalReceiptJSONConsumed) state.originalReceiptDigestDone = true;
        return digest;
      }}
    };
  }
  if (options.commandShared) {
    const {values, locks, tabs} = options.commandShared;
    tabs.add(state);
    state.window.isSecureContext = true;
    context.localStorage = {
      getItem: key => values.get(key) ?? null,
      setItem(key, value) {
        if (state.commandStoreBroken) throw new Error("Browser storage unavailable");
        const oldValue = values.get(key) ?? null;
        values.set(key, value);
        if (oldValue !== value) for (const tab of tabs) {
          // Node has no native StorageEvent; simulate its asynchronous
          // delivery to other windows only, not to the writer.
          if (tab === state) continue;
          setImmediate(() => tab.windowListeners.get("storage")?.({type: "storage", key, oldValue, newValue: value}));
        }
      }
    };
    if (!options.noCommandLocks) context.navigator = {locks: {async request(key, mode, task) {
      assert.deepEqual({mode: mode.mode, ifAvailable: mode.ifAvailable}, {mode: "exclusive", ifAvailable: true});
      if (locks.has(key)) return task(null);
      locks.add(key);
      try { return await task({name: key}); }
      finally { locks.delete(key); }
    }}};
  }
  vm.runInNewContext(fs.readFileSync("web/review.js", "utf8"), context);
  state.n = id => { const node = state.doc.getElementById(id); assert.ok(node, id); return node; };
  state.pending = () => JSON.parse([...shared.values()][0] || "{}").pending;
  return state;
}
const postCount = p => p.requests.filter(r => r.method === "POST").length;
const settled = p => !p.n("review-refresh").disabled;
async function loaded(p) { await until(() => /Saved state checked/.test(p.n("review-status").textContent) && settled(p), "initial state"); }
async function started(p) {
  p.n("review-start").click();
  await until(() => !p.n("review-evidence-fields").disabled && /Saved/.test(p.n("review-status").textContent), "new session");
  assert.ok(p.path.includes("session=review_session_"));
}
function observationFields(p, kind, note) {
  p.n("review-evidence-kind").value = kind; p.n("review-evidence-kind").dispatch("change");
  p.n("review-evidence-note").value = note; p.n("review-evidence-note").dispatch("input");
  p.n("review-evidence-attest").checked = true; p.n("review-evidence-attest").dispatch("input");
  assert.equal(p.n("review-evidence-attest").checked, true);
}
async function observe(p, kind) {
  observationFields(p, kind, `Software test observation for ${kind}; no human viewing is claimed.`);
  const count = postCount(p); p.n("review-evidence-form").dispatch("submit");
  await until(() => postCount(p) === count + 1 && !p.pending() && settled(p), "saved observation");
}
function ratings(p, allInconclusive = false) {
  const names = ["story_relevance", "motion_intent", "temporal_stability", "object_quality", "continuity", "pacing", "speech_intelligibility", "audio_visual_fit", "sound_intent", "caption_accuracy", "factual_support"];
  for (const name of names) {
    const select = p.n(`rating-${name}-status`), score = p.n(`rating-${name}-score`), reason = p.n(`rating-${name}-reason`);
    assert.equal(select.value, "");
    select.value = allInconclusive || name === "factual_support" ? "inconclusive" : "pass"; select.dispatch("change");
    score.value = "5"; reason.value = `Software fixture rating for ${name}; not a real human assessment.`; reason.dispatch("input");
    const fieldset = select.parentNode.parentNode.parentNode;
    for (const checkbox of fieldset.querySelectorAll("input")) if (checkbox.value.startsWith("evidence_")) { checkbox.checked = true; checkbox.dispatch("input"); }
  }
}
async function run() {
  if (["future_envelope", "absent_envelope"].includes(scenario)) {
    const p = page(); await until(() => p.n("review-error").textContent.includes("Unsupported saved response version"), "incompatible version refused");
    assert.equal(p.n("review-start").disabled, true); assert.equal(postCount(p), 0);
    process.stderr.write("PASS version refusal\n"); return;
  }
  const sharedCommand = scenario === "offline_recovery_command" ? {values: new Map(), locks: new Set(), tabs: new Set()} : null;
  const p = page(new Map(), {session: selectedSession, commandShared: sharedCommand});
  if (["factual_claim_ack", "factual_claim_ack_optional_late"].includes(scenario)) {
    const optionalFirst = scenario === "factual_claim_ack";
    const button = (text, target = p) => target.n("review-scoped-content").querySelectorAll("button").find(node => node.textContent === text);
    await loaded(p);
    p.failFactualRead = true;
    await started(p);
    await until(() => button("Check saved claim notes"), "optional factual GET is independently retryable after Start");
    assert.equal(postCount(p), 1);
    assert.ok(!p.pending(), "Start mutation is confirmed independently");
    button("Check saved claim notes").click();
    await until(() => p.n("review-scoped-content").textContent.includes("Declared claims and playback notes"), "claim panel loads without another Start");
    assert.equal(postCount(p), 1);
    await observe(p, "audio_playback");
    await until(() => button("Link claim observation"), "claim notification uses newly saved note");
    const form = button("Link claim observation").parentNode.parentNode;
    form.querySelectorAll("input").find(input => input.type === "checkbox").checked = true;
    p.mangleFactualAck = true;
    form.dispatch("submit");
    const claimKey = () => [...p.storage.keys()].find(key => key.includes(":claim-observation.v1:"));
    await until(() => p.n("review-scoped-content").textContent.includes("exact claim link could not be confirmed")
      && claimKey(), "a matching relation with the wrong request ACK cannot clear the exact pending envelope");
    const requestRaw = p.storage.get(claimKey());
    const id = JSON.parse(requestRaw).request_id;
    assert.equal(postCount(p), 3);
    assert.ok(!p.pending(), "private claim pending leaves the historical v1 storage envelope writable");
    assert.equal(p.n("review-submit-open").disabled, true, "decision cannot strand a valid private pending request");
    p.loseNextWrite = true;
    observationFields(p, "full_playback", "Generic observation and private claim pending coexist.");
    p.n("review-evidence-form").dispatch("submit");
    await until(() => /Save not confirmed/.test(p.n("review-status").textContent), "original generic evidence ACK lost independently");
    const ordinary = p.pending().body;
    assert.equal(p.storage.get(claimKey()), requestRaw);
    const reopened = page(p.storage, {session: new URL(p.path, "http://localhost").searchParams.get("session")});
    await loaded(reopened);
    assert.equal(reopened.pending().body, ordinary);
    assert.equal(p.storage.get(claimKey()), requestRaw);
    assert.equal(reopened.n("review-submit-open").disabled, true);
    const replayBefore = postCount(reopened);
    reopened.delayFactualPanel = true;
    reopened.n("review-retry").click();
    await until(() => postCount(reopened) === replayBefore + 1 && !reopened.pending() && settled(reopened),
      "original ordinary observation acknowledged by identical replay");
    await until(() => reopened.heldFactualPanel, "genuine optional panel read is still in flight after ordinary replay");
    assert.equal(reopened.requests.filter(r => r.method === "POST").at(-1).body, ordinary);
    assert.equal(p.storage.get(claimKey()), requestRaw);
    await until(() => button("Check saved claim link", reopened), "private pending check survives the independent ordinary Review replay");
    const count = postCount(reopened);
    reopened.delayFactualReceipt = id;
    button("Check saved claim link", reopened).click();
    await until(() => reopened.heldFactualReceipt, "explicit Check reaches the exact recorded WSGI receipt");
    const {api_version: originalVersion, ...originalFields} = JSON.parse(requestRaw);
    assert.equal(originalVersion, "cutline.api.v3");
    assert.deepEqual(reopened.heldFactualReceipt.value.factual_observation_receipt, {...originalFields, status: "recorded"});
    assert.equal(reopened.heldFactualPanel.signal.aborted, true, "explicit Check preempts optional panel hydration");
    assert.equal(reopened.heldFactualReceipt.signal.aborted, false);
    // Relay the old successful panel response anyway, even though its signal
    // was aborted. Test both response orders across real, separate sessions.
    if (optionalFirst) {
      reopened.heldFactualPanel.resolve(); await tick(); await tick();
      assert.equal(p.storage.get(claimKey()), requestRaw);
      assert.match(reopened.n("review-scoped-content").textContent, /Checking the saved request without sending it/);
    }
    reopened.heldFactualReceipt.resolve();
    await until(() => !claimKey() && /Claim observation linked/.test(reopened.n("review-status").textContent),
      "exact scoped receipt clears only the private pending envelope");
    if (!optionalFirst) {
      reopened.heldFactualPanel.resolve(); await tick(); await tick();
      assert.equal(claimKey(), undefined);
      assert.match(reopened.n("review-status").textContent, /Claim observation linked/);
      assert.equal(button("Check saved claim link", reopened), undefined);
    }
    assert.equal(postCount(reopened), count, "checking the receipt never sends another POST");
    assert.ok(reopened.requests.some(r => r.method === "GET" && r.path.endsWith("/factual-observations/" + id)));
    assert.equal(reopened.n("review-submit-open").disabled, false);
    assert.match(reopened.n("review-scoped-content").textContent, /Source support: Inconclusive/);
    ratings(reopened, true);
    reopened.failFactualRead = true;
    reopened.n("review-ratings-form").dispatch("submit");
    assert.equal(reopened.n("review-confirm").open, true, reopened.n("review-error").textContent);
    reopened.n("review-ratings-attest").checked = true;
    reopened.n("review-ratings-attest").dispatch("change"); reopened.n("review-confirm-save").click();
    await until(() => !reopened.n("review-result").hidden && button("Check saved claim notes", reopened),
      "Submit acknowledged independently of its unavailable optional claim readback");
    assert.equal(postCount(reopened), count + 1);
    assert.ok(!reopened.pending());
    reopened.missFactualRead = true;
    button("Check saved claim notes", reopened).click();
    await until(() => button("Refresh saved review", reopened), "known exact panel uses a neutral hold on 404");
    assert.equal(postCount(reopened), count + 1);
    const held = button("Refresh saved review", reopened).parentNode;
    assert.match(held.textContent, /Claim notes unavailable/);
    assert.doesNotMatch(held.textContent, /Note linked|The marker crossed at twenty-four seconds/);
    assert.equal(button("Link claim observation", reopened), undefined);
    button("Refresh saved review", reopened).click();
    await until(() => /Note linked/.test(reopened.n("review-scoped-content").textContent),
      "submitted Review restores current claim panel with an explicit scope-checked read");
    assert.equal(postCount(reopened), count + 1);
    assert.equal(button("Link claim observation", reopened), undefined);

    const unseen = page();
    await loaded(unseen);
    unseen.missFactualRead = true;
    await started(unseen);
    await until(() => unseen.missedFactualRead, "a fresh session receives its first optional 404");
    await tick();
    assert.equal(postCount(unseen), 1);
    assert.equal(button("Refresh saved review", unseen), undefined, "never-loaded claim panel 404 remains silent");
    assert.equal(button("Check saved claim notes", unseen), undefined);
    assert.doesNotMatch(unseen.n("review-scoped-content").textContent, /Claim notes unavailable/);
    process.stderr.write("PASS factual claim readback and exact request receipt\n"); return;
  }
  if (scenario === "scope_index_refresh") {
    const list = p.n("review-runs"), boundary = p.n("review-scoped-content");
    await until(() => /Saved video list checked/.test(p.n("review-status").textContent) && settled(p), "initial scoped index");
    assert.equal(boundary.hidden, false);
    const original = list.children[0];
    assert.ok(original.querySelectorAll("a").length);
    p.delayNextRead = true; p.n("review-refresh").click();
    await until(() => p.releases.length === 1, "old actual index 200 intentionally retained");
    const originalMedia = p.n("normalization-original-video"), resultMedia = p.n("normalization-result-video");
    originalMedia.paused = false; resultMedia.paused = false;
    p.unavailableMotion = true; p.windowListeners.get("focus")();
    assert.equal(boundary.hidden, true, "scope uncertainty covers the sibling workbenches");
    assert.equal(originalMedia.paused, true, "old source media paused");
    assert.equal(resultMedia.paused, true, "old copy media paused");
    await until(() => /could not be checked/.test(p.n("review-status").textContent), "ambiguous identity proof");
    p.releases.shift()();
    await until(() => settled(p), "old index read released its busy state");
    assert.equal(boundary.hidden, true);
    assert.equal(p.n("review-index").hidden, true);
    assert.equal(list.children[0], original, "old response never rerenders index");
    assert.match(p.n("review-status").textContent, /could not be checked/);
    p.unavailableMotion = false;
    // Capability alone cannot restore a previously invalidated display.
    p.windowListeners.get("focus")(); await tick(); await tick();
    assert.equal(boundary.hidden, true);
    p.n("review-refresh").click();
    await until(() => /Saved video list checked/.test(p.n("review-status").textContent) && settled(p), "explicit fresh scoped list");
    assert.equal(boundary.hidden, false);
    assert.notEqual(list.children[0], original);
    assert.equal(postCount(p), 0);
    process.stderr.write("PASS scope_index_refresh: authentic old Index response fenced, unrelated private media paused.\n");
    return;
  }
  await loaded(p);
  if (scenario === "evidence_jumps") {
    const video = p.n("review-video"), result = p.n("review-result-dimensions"), status = p.n("review-evidence-playback-status");
    assert.match(video.src, /workspace_scope=default&review_scope=owner%2Fdefault$/);
    assert.equal(video.children[0].tagName, "TRACK");
    assert.equal(video.children[0].kind, "captions");
    video.dispatch("play"); video.dispatch("timeupdate"); video.dispatch("ended");
    assert.equal(postCount(p), 0, "playback cannot fabricate an attestation");
    const [failure, uncertain, noEvidence] = result.children;
    const jump = failure.querySelectorAll("button").at(0);
    const later = uncertain.querySelectorAll("button").at(0);
    assert.match(jump.textContent, /00:07\.467 to 00:07\.500 \(frames 224 to 225, end excluded\)/);
    assert.equal(jump.getAttribute("aria-controls"), "review-video");
    assert.equal(later.disabled, false);
    assert.match(failure.textContent, /<b>fixture observation<\/b>/);
    assert.equal(failure.querySelectorAll("b").length, 0);
    assert.match(noEvidence.textContent, /No linked playback evidence/);
    assert.equal(noEvidence.querySelectorAll("button").length, 0);
    video.readyState = 0; video.duration = 15; video.currentTime = 0;
    video.currentSrc = new URL(video.src, "http://localhost/").href;
    jump.click();
    const sessionPath = api + "/review-sessions/" + selectedSession;
    await until(() => p.requests.filter(r => r.path === sessionPath).length === 2, "fresh persisted observation");
    await tick();
    assert.equal(video.currentTime, 0, "no pre-metadata seek");
    video.readyState = 1; video.dispatch("loadedmetadata");
    await until(() => video.currentTime === 224 / 30, "exact frame seek");
    assert.equal(p.doc.activeElement, video);
    assert.equal(video.paused, true);
    assert.equal(p.n("review-evidence-attest").checked, false);
    assert.match(status.textContent, /Playback positioned at 00:07\.467/);

    const bad = page(new Map(), {session: selectedSession, malformedEvidence: true});
    await loaded(bad);
    assert.equal(bad.n("review-result-dimensions").querySelectorAll("button").length, 0);
    assert.equal(bad.n("review-evidence-list").querySelectorAll("button").length, 0);
    assert.equal(postCount(bad), 0);

    // Revalidation suspends controls/media immediately, then a valid latest
    // scope response restores the same reviewed page without auto-playing.
    video.paused = false;
    const pauses = video.pauses;
    p.delayNextScope = true; p.windowListeners.get("focus")();
    assert.equal(p.n("review-detail").hidden, true);
    assert.equal(video.pauses, pauses + 1);
    assert.equal(later.disabled, true);
    const beforeProbe = p.requests.length;
    later.click();
    assert.equal(p.requests.length, beforeProbe, "no jumps while the identity is uncertain");
    await until(() => p.releases.length === 1, "delayed same-scope identity proof");
    p.releases.shift()();
    await until(() => !p.n("review-detail").hidden && !later.disabled, "same-scope detail restored");
    assert.equal(video.paused, true);
    assert.equal(video.currentTime, 224 / 30);

    // The old awaited Review GET really returned 200 before the workspace
    // changed. Release it before the capability refusal, not after it.
    p.delayNextEvidence = true; later.click();
    await until(() => p.releases.length === 1, "delayed genuine evidence read");
    await rpc({control: "switch_workspace"});
    p.delayNextScope = true; p.windowListeners.get("focus")();
    assert.equal(p.n("review-detail").hidden, true);
    assert.equal(later.disabled, true);
    await until(() => p.releases.length === 2, "delayed real fresh scope denial");
    p.releases.shift()(); video.dispatch("loadedmetadata"); await tick(); await tick();
    assert.equal(video.currentTime, 224 / 30, "old 200 cannot seek while capability denial is still pending");
    assert.equal(p.n("review-detail").hidden, true, "no old review is shown before denial arrives");
    p.releases.shift()();
    await until(() => /Review paused/.test(p.n("review-status").textContent), "fresh scope mismatch");
    assert.equal(video.src, ""); assert.equal(video.children.length, 0);
    assert.equal(video.currentTime, 224 / 30, "late check did not seek to next interval");
    assert.equal(later.disabled, true);
    assert.equal(postCount(p), 0);
    process.stderr.write("PASS completed evidence jumps, including real scope loss and old 200 fencing.\n");
    return;
  } else if (scenario === "technical_export") {
    const button = p.n("review-technical-read"), status = p.n("review-technical-status"), proof = p.n("review-technical-evidence");
    assert.equal(p.n("review-technical").hidden, false);
    assert.equal(p.requests.some(r => r.path.endsWith("/export-technical-status")), false);
    button.click();
    await until(() => /passed for this exact saved export/.test(status.textContent), "retained technical pass");
    assert.match(proof.textContent, /Assessed executionexecution_[a-f0-9]{64}/);
    assert.match(proof.textContent, /Verify revisionasset_[a-f0-9]{32}/);
    assert.match(proof.textContent, /Visual sampling\d+ samples across the video, not a continuous check/);
    assert.match(proof.textContent, /Audio coverageSound detected.*final words were not checked/);
    assert.match(proof.textContent, /Not establishedContinuous black or frozen footage checks/);
    assert.equal(postCount(p), 0);
    p.wrongTechnicalRevision = true;
    button.click();
    await until(() => /No pass is shown/.test(status.textContent), "stale technical proof refused");
    assert.equal(proof.textContent, "");
    p.wrongTechnicalRevision = false;
    button.click();
    await until(() => /passed for this exact saved export/.test(status.textContent), "current proof restored");
    await rpc({control: "switch_workspace"});
    p.windowListeners.get("focus")();
    await until(() => /Review paused/.test(p.n("review-status").textContent), "technical evidence cleared on scope change");
    assert.equal(proof.textContent, "");
    assert.equal(p.n("review-technical").hidden, true);
    assert.equal(postCount(p), 0);
    process.stderr.write("PASS technical export: real WSGI/Verify, refused obsolete proof and scope change.\n");
    return;
  }
  if (scenario === "repair_quote_impact") {
    const check = p.n("repair-quote-check"), status = p.n("repair-quote-status"),
      error = p.n("repair-error"), prepare = p.n("repair-rehearsal-prepare");
    await until(() => !check.disabled && p.rehearsalCapabilityReads >= 2, "selected repair is current");
    check.click();
    await until(() => /A new export needs review/.test(status.textContent), "authoritative selected impact");
    assert.match(status.textContent, /Needs reassessment: shot_0\. Preserved shots: shot_1\./);
    assert.doesNotMatch(status.textContent, /Replacement candidates:|Removed from proposal:/);
    assert.match(status.textContent, /No verified maximum cost.*Paid replacements cannot start.*previous export is retained/);
    const selectionReads = () => p.requests.filter(r => r.method === "GET" && r.path === api + "/repair-selection").length;
    for (const reason of ["old selection token", "different workspace", "inconsistent impact"]) {
      const before = p.rehearsalCapabilityReads, beforeSelection = selectionReads();
      p.n("review-refresh").click();
      await loaded(p);
      // A normal refresh reuses discovery, but rereads the exact selection
      // and freshly proves the scoped workbench before the next quote check.
      await until(() => !check.disabled && selectionReads() > beforeSelection
        && p.rehearsalCapabilityReads > before, "fresh saved selection and scoped proof");
      assert.equal(selectionReads(), beforeSelection + 1);
      assert.equal(p.rehearsalCapabilityReads, before + 1);
      check.click();
      await until(() => /changed or no longer verifies/.test(error.textContent), reason + " must be refused");
      assert.equal(status.textContent, "");
      assert.equal(p.n("repair-impact").textContent, "");
      assert.equal(prepare.disabled, true);
      assert.equal(check.disabled, true);
    }
    assert.equal(postCount(p), 0);
    process.stderr.write("PASS selected repair impact: exact scoped read-only result and three inconsistent responses refused.\n");
    return;
  }
  if (scenario === "repair_rehearsal_ack_readback") {
    const section = p.n("repair-rehearsal"), check = p.n("repair-quote-check"), prep = p.n("repair-rehearsal-prepare"),
      confirm = p.n("repair-rehearsal-confirm"), ack = p.n("repair-rehearsal-ack"),
      note = p.n("repair-rehearsal-status"), hold = p.n("repair-status");
    const readbacks = () => p.requests.filter(r => r.method === "GET" && r.path.endsWith("/repair-quote-rehearsal"));
    const prepare = async () => {
      await until(() => !check.disabled && p.rehearsalCapabilityReads >= 2, "fresh rehearsal capability");
      check.click();
      await until(() => !section.hidden && !prep.disabled, "verified current basis");
      prep.click();
      await until(() => /Exact test receipt prepared/.test(note.textContent) && !confirm.disabled, "prepared receipt");
      assert.equal(ack.disabled, true);
      confirm.checked = true; confirm.dispatch("change");
      assert.equal(ack.disabled, false);
    };
    await prepare();
    p.loseAckAfterCommit = true;
    ack.click();
    await until(() => /Offline acknowledgment recorded/.test(note.textContent), "original ACK recovered via GET");
    assert.equal(readbacks().length, 1);
    assert.deepEqual(p.savedAcknowledgment.acknowledgement, p.lostAcknowledgment.acknowledgement);
    assert.equal(p.savedAcknowledgment.receipt_sha256, p.lostAcknowledgment.receipt_sha256);
    assert.equal(postCount(p), 2, "only one Prepare and one ACK POST");
    assert.equal(ack.disabled, true);

    p.loseAckAfterCommit = false;
    await prepare();
    p.loseAckBeforeDispatch = true;
    ack.click();
    await until(() => /could not be confirmed/.test(hold.textContent), "prepared state is not successful ACK proof");
    assert.equal(readbacks().length, 2);
    assert.equal(p.savedAcknowledgment.status, "prepared");
    assert.notEqual(p.savedAcknowledgment.receipt_sha256, p.lostAcknowledgment.receipt_sha256);
    assert.equal(section.hidden, true);
    assert.equal(ack.disabled, true);
    ack.dispatch("click"); prep.dispatch("click"); await tick();
    assert.equal(postCount(p), 4, "no automatic or stale repeat after either readback");
    assert.equal(readbacks().length, 2, "one scoped readback per ambiguous ACK");

    p.loseAckBeforeDispatch = false;
    await prepare();
    p.dropRefusalBody = true;
    ack.click();
    await until(() => /could not be verified/.test(hold.textContent), "definitive response remains visible without a body");
    assert.equal(p.bodylessRefusalObserved, true);
    assert.equal(readbacks().length, 2, "no fallback read after definitive HTTP refusal");
    assert.equal(postCount(p), 6);
    assert.equal(section.hidden, true);
    assert.equal(ack.disabled, true);
    process.stderr.write("PASS scoped repair ACK: real commit read back, unsent ACK unconfirmed, 409 not retried.\n");
    return;
  }
  if (scenario === "repair_rehearsal_scope") {
    const section = p.n("repair-rehearsal"), check = p.n("repair-quote-check"), prep = p.n("repair-rehearsal-prepare"),
      ack = p.n("repair-rehearsal-ack"), note = p.n("repair-rehearsal-status");
    const workbenchChecks = () => p.rehearsalCapabilityReads;
    await until(() => !check.disabled && workbenchChecks() >= 2, "base and fresh scoped workbench capabilities");
    await tick(); check.click();
    await until(() => !section.hidden && !prep.disabled, "rehearsal is available for the exact selected basis");
    p.delayNextRehearsal = true;
    const before = postCount(p);
    prep.click();
    await until(() => p.releases.length && p.rehearsalSignal, "delayed actual saved receipt");
    p.unavailableMotion = true;
    p.windowListeners.get("focus")();
    await until(() => /Saved state could not be checked/.test(p.n("review-status").textContent), "transient capability failure");
    assert.equal(p.rehearsalSignal.aborted, true, "only the rehearsal fetch was cancelled");
    assert.equal(section.hidden, true);
    p.releases.shift()(); await tick(); await tick();
    assert.equal(postCount(p), before + 1);
    assert.equal(section.hidden, true); assert.equal(note.textContent, "");
    // Force entry callbacks as well as checking the disabled controls.
    prep.dispatch("click"); ack.dispatch("click"); await tick();
    assert.equal(postCount(p), before + 1);
    p.unavailableMotion = false;
    p.windowListeners.get("focus")(); await tick(); await tick();
    prep.dispatch("click"); ack.dispatch("click"); await tick();
    assert.equal(postCount(p), before + 1, "a later successful generic capability response is not a scoped refresh");
    const previousChecks = workbenchChecks();
    // Refresh now rereads discovery capability and then proves the exact
    // current workbench. Do not use the first read to enable the old basis.
    p.delayRehearsalProbeAfter = previousChecks + 1;
    p.n("review-refresh").click(); await loaded(p);
    await until(() => p.releases.length === 1, "fresh dedicated workbench proof deliberately pending");
    const beforeQuote = p.requests.filter(r => r.path.endsWith("/repair-quote-basis")).length;
    assert.equal(workbenchChecks(), previousChecks + 1, "only fresh discovery has completed");
    assert.equal(check.disabled, true); assert.equal(prep.disabled, true);
    check.dispatch("click"); prep.dispatch("click"); await tick();
    assert.equal(p.requests.filter(r => r.path.endsWith("/repair-quote-basis")).length, beforeQuote);
    assert.equal(postCount(p), before + 1);
    p.releases.shift()();
    await until(() => workbenchChecks() >= previousChecks + 2 && !check.disabled,
      "fresh scoped selected-workbench proof");
    check.click();
    await until(() => !prep.disabled && !section.hidden, "selected basis revalidated");
    prep.click();
    await until(() => /Exact test receipt prepared/.test(note.textContent), "new receipt after refresh");
    assert.equal(postCount(p), before + 2);
    assert.equal(ack.disabled, true, "no automatic acknowledgment");
    p.windowListeners.get("pagehide")();
    assert.equal(section.hidden, true);
    process.stderr.write("PASS rehearsal scope: actual WSGI with delayed client acknowledgment.\n");
    return;
  }
  if (["technical_verify_hold", "technical_caption_hold"].includes(scenario)) {
    const button = p.n("review-technical-read"), note = p.n("review-technical-status"), proof = p.n("review-technical-evidence");
    button.click();
    const message = scenario === "technical_caption_hold" ? /saved captions do not match this video/ : /48 kHz stereo AAC audio track/;
    await until(() => message.test(note.textContent), "actual Verify rejection reason");
    assert.match(proof.textContent, /Assessed executionexecution_[a-f0-9]{64}/);
    assert.doesNotMatch(proof.textContent, /Verify revision|Saved video revision/);
    p.unknownVerifyHold = true;
    button.click();
    await until(() => /run is on hold/.test(note.textContent), "unrecognised Verify reason is not displayed");
    assert.doesNotMatch(note.textContent, /unsanitized-private-path/);
    assert.equal(postCount(p), 0);
    process.stderr.write("PASS actual Verify hold remains read-only and revision-scoped.\n");
    return;
  }
  if (["costs", "fixture_holds", "unavailable_holds"].includes(scenario)) {
    const button = p.n("review-cost-read"), note = p.n("review-cost-status"), amounts = p.n("review-costs");
    assert.equal(button.disabled, false); assert.equal(amounts.textContent, "");
    button.click(); button.click();
    await until(() => /Offline record/.test(note.textContent), "read costs");
    assert.equal(p.requests.filter(r => r.path.endsWith("/cost-projection")).length, 1);
    assert.match(amounts.textContent, /Settled.*\$0.00/); assert.match(amounts.textContent, /No paid quote/);
    if (scenario === "costs") {
      assert.doesNotMatch(note.textContent, /Hold details unavailable/);
      assert.doesNotMatch(amounts.textContent, /Offline example/);
      assert.match(amounts.textContent, /Motion profile.*Text-only, 720 × 1280, 3–15 seconds/);
      assert.match(amounts.textContent, /Paid generation.*Account access and a complete spending quote are not verified/);
      for (const flag of ["unavailableMotion", "staleMotion"]) {
        p[flag] = true; button.click();
        await until(() => /Offline record/.test(note.textContent), "read numeric costs without matching motion metadata");
        assert.match(amounts.textContent, /Settled.*\$0.00/);
        assert.doesNotMatch(amounts.textContent, /Motion profile|Paid generation|360 × 640/);
        p[flag] = false;
      }
    }
    if (scenario === "fixture_holds") {
      assert.match(amounts.textContent, /Still reserved.*\$4\.54/);
      assert.match(amounts.textContent, /Motion · 6 × \$0\.64.*\$3\.90/);
      assert.match(amounts.textContent, /Narration · \$0\.70.*acceptance, not a charge.*\$3\.84/);
      assert.doesNotMatch(amounts.textContent, /private_synthetic_receipt|synthetic-pin/);
      p.invalidHolds = true; button.click();
      await until(() => /Hold details unavailable/.test(note.textContent), "inconsistent forecast withheld");
      p.invalidHolds = false;
    }
    if (scenario !== "costs") {
      assert.match(note.textContent, /Hold details unavailable for this run/);
      assert.doesNotMatch(note.textContent, /Costs unavailable/);
      assert.match(amounts.textContent, /Settled.*\$0\.00.*Still reserved.*\$4\.54.*Past approvals.*\$4\.54/);
      assert.doesNotMatch(amounts.textContent, /Offline example|Motion ·|Narration ·|\$3\.84|\$3\.90/);
    }
    for (const flag of ["failNextRead", "invalidCosts"]) {
      p[flag] = true; button.click(); assert.equal(amounts.textContent, "");
      await until(() => /Costs unavailable/.test(note.textContent), "invalid costs held");
      assert.equal(amounts.textContent, ""); p[flag] = false;
    }
    p.delayNextRead = true; button.click();
    await until(() => p.releases.length === 1, "cost read pending");
    p.n("review-refresh").click(); await loaded(p); p.releases.shift()();
    await new Promise(resolve => setTimeout(resolve, 10));
    assert.equal(amounts.textContent, ""); assert.equal(note.textContent, "");
    for (const delayed of [false, true]) {
      p.delayNextRead = delayed; button.click();
      await until(() => delayed ? p.releases.length === 1 : amounts.textContent !== "", "old costs visible or pending");
      p.failNextRead = true;
      if (delayed) p.docListeners.get("visibilitychange")();
      else p.windowListeners.get("focus")();
      await until(() => button.disabled && /could not be checked/.test(p.n("review-error").textContent), "scope unavailable");
      if (delayed) { p.releases.shift()(); await new Promise(resolve => setTimeout(resolve, 10)); }
      assert.equal(amounts.textContent, ""); assert.equal(note.textContent, "");
      p.n("review-refresh").click(); await loaded(p);
    }
    p.delayNextRead = true; p.n("review-refresh").click();
    await until(() => p.releases.length === 1, "canonical read pending");
    p.failNextRead = true; p.windowListeners.get("focus")();
    await until(() => /could not be checked/.test(p.n("review-error").textContent), "scope lost during refresh");
    p.releases.shift()(); await until(() => settled(p), "old canonical read finished");
    assert.equal(button.disabled, true);
    p.windowListeners.get("focus")(); await tick(); await tick();
    assert.equal(button.disabled, true, "capabilities alone cannot restore cost access");
    p.n("review-refresh").click(); await loaded(p);
    assert.equal(button.disabled, false);
    assert.equal(postCount(p), 0); process.stderr.write("PASS read-only costs\n"); return;
  }
  if (scenario === "offline_recovery_command") {
    const status = target => target.n("recovery-command-status").textContent;
    const send = target => target.n("recovery-command-send");
    const check = target => target.n("recovery-command-check");
    const dispatches = target => target.requests.filter(r => r.method === "POST");
    const ready = target => !send(target).disabled && !send(target).hidden;
    const openTab = options => page(new Map(), {commandShared: sharedCommand, ...options});
    const weak = openTab({noCommandLocks: true});
    await loaded(weak);
    await until(() => !weak.n("review-recovery").hidden, "ordinary recovery still renders without Web Locks");
    assert.equal(weak.n("recovery-command").hidden, true);
    assert.equal(dispatches(weak).length, 0);

    const held = openTab({heldCommandIntent: true});
    await loaded(held);
    await until(() => /No local resume command is available/.test(status(held)), "held command is visible as status only");
    assert.match(held.n("review-recovery-reason").textContent, /Checking does not start a render/);
    assert.equal(held.n("recovery-command").hidden, false);
    assert.equal(send(held).hidden, true);
    assert.equal(send(held).disabled, true);
    assert.doesNotMatch(status(held), /untrusted-fixture-detail/);
    check(held).click();
    await until(() => /No local resume command is available/.test(status(held)), "checking the held command stays read-only");
    held.intentUnavailable = true;
    check(held).click();
    await until(() => /Could not check local recovery/.test(status(held)), "failed read is not a confirmed hold");
    assert.equal(send(held).hidden, true);
    assert.doesNotMatch(status(held), /untrusted-fixture-detail/);
    assert.equal(sharedCommand.values.size, 0);
    assert.equal(dispatches(held).length, 0);

    await until(() => ready(p), "explicit local command after genuine scoped intent");
    p.commandStoreBroken = true;
    send(p).click();
    await until(() => /was not submitted/.test(status(p)), "unpersisted command stopped");
    assert.equal(dispatches(p).length, 0);
    p.commandStoreBroken = false;
    check(p).click(); await until(() => ready(p), "fresh exact intent after storage becomes available");
    const observer = openTab();
    await loaded(observer);
    await until(() => ready(observer), "other tab has a fresh intent before the first write");
    p.loseBeforeCommand = true; send(p).click();
    await until(() => /not proven rejected/.test(status(p)), "unknown loss leaves exact saved bytes");
    await until(() => /changed in another tab/.test(status(observer)), "first write invalidates other tab through a storage event");
    assert.equal(ready(observer), false);
    send(observer).dispatch("click"); await tick();
    assert.equal(dispatches(observer).length, 0, "the stale other tab cannot submit");
    const saved = [...sharedCommand.values.values()][0];
    assert.equal(sharedCommand.values.size, 1);
    assert.equal(dispatches(p).length, 1);
    assert.equal(dispatches(p)[0].body, saved);
    const requestID = JSON.parse(saved).request_id;
    assert.match(requestID, /^rr_[a-f0-9]{32}$/);

    const a = openTab(), b = openTab();
    for (const tab of [a, b]) {
      await loaded(tab);
      await until(() => /request is saved/.test(status(tab)), "reloaded workspace reads pending bytes, not a new action");
      assert.equal(ready(tab), false);
      assert.equal(dispatches(tab).length, 0);
      check(tab).click();
      await until(() => ready(tab), "real unknown outcome plus matching fresh held intent permits an explicit retry");
      assert.equal(send(tab).textContent, "Retry the same local command");
      assert.match(status(tab), /Only the exact saved local command can be retried/);
      assert.ok(tab.requests.some(r => r.method === "GET" && r.path === commandPath + "/" + requestID));
    }
    // A changed scoped intent during a status check cannot offer a retry.
    a.intentResponse = value => { value.incarnation = "0".repeat(64); };
    check(a).click();
    await until(() => /No retry is available from this check/.test(status(a)), "changed intent is status only");
    assert.equal(ready(a), false);
    assert.equal(send(a).hidden, true);
    assert.equal([...sharedCommand.values.values()][0], saved);
    assert.equal(dispatches(a).length, 0);
    // A malformed intent is an unavailable second read, not a confirmed refusal.
    a.intentResponse = value => { value.incarnation = null; };
    check(a).click();
    await until(() => /Current local recovery availability could not be checked/.test(status(a)),
                "verified original unknown survives a malformed fresh intent");
    assert.match(status(a), /This request is not proven rejected/);
    assert.equal(send(a).hidden, true);
    assert.equal([...sharedCommand.values.values()][0], saved);
    assert.equal(dispatches(a).length, 0);
    a.intentResponse = null;
    check(a).click(); await until(() => ready(a), "matching exact intent restores only original-byte retry");
    // A changed (even well-shaped) intent returned only inside the action
    // lock cannot swap the original saved request or make a POST.
    a.intentResponse = value => { value.incarnation = "0".repeat(64); };
    send(a).click();
    await until(() => /not proven rejected/.test(status(a)), "stale proof stopped inside original scope");
    assert.equal(dispatches(a).length, 0);
    a.intentResponse = null;
    check(a).click(); await until(() => ready(a), "fresh matching status restores only the same retry");
    a.loseCommandAfterCommit = true;
    send(a).click(); send(b).click();
    await until(() => a.commandReleases.length === 1, "one real WSGI commit with transport acknowledgement held");
    await until(() => /Another tab/.test(status(b)), "duplicate tab cannot acquire command authority");
    assert.equal(dispatches(a).length, 1);
    assert.equal(dispatches(a)[0].body, saved);
    assert.equal(dispatches(b).length, 0);
    a.commandReleases.shift()();
    await until(() => /not proven rejected/.test(status(a)), "lost ack still does not produce a browser success");
    assert.equal([...sharedCommand.values.values()][0], saved);

    const reopened = openTab({observeOriginalReceiptDigest: true});
    await loaded(reopened);
    await until(() => /request is saved/.test(status(reopened)), "queued original run has an unresolved local record");
    assert.equal(ready(reopened), false);
    check(reopened).click();
    await until(() => /Local recovery was recorded/.test(status(reopened)), "exact matching authoritative receipt");
    assert.equal(ready(reopened), false);
    assert.equal(dispatches(reopened).length, 0);

    const outcomePath = commandPath + "/" + requestID;
    reopened.holdOriginalReceiptPath = outcomePath;
    check(reopened).click();
    await until(() => Boolean(reopened.heldOriginalReceipt), "genuine original receipt delayed after ordinary Check");
    const late = reopened.heldOriginalReceipt;
    assert.equal(late.signal.aborted, false);
    assert.equal(reopened.originalReceiptJSONConsumed, undefined);
    const statusNode = reopened.n("recovery-command-status"), writesAfterScope = [];
    const statusAccessor = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(statusNode), "textContent");
    Object.defineProperty(statusNode, "textContent", {
      get() { return statusAccessor.get.call(this); },
      set(value) { writesAfterScope.push(value); statusAccessor.set.call(this, value); }
    });
    await rpc({control: "switch_workspace"});
    const firstAfterScope = reopened.requests.length;
    reopened.windowListeners.get("focus")();
    assert.equal(reopened.n("recovery-command").hidden, true);
    await until(() => /Review paused/.test(reopened.n("review-status").textContent), "real scope rejection");
    assert.equal(late.signal.aborted, true);
    const readsBeforeRelease = reopened.requests.length;
    assert.deepEqual(reopened.requests.slice(firstAfterScope).map(r => [r.method, r.path]), [
      ["GET", "/api/v3/capabilities"]
    ]);
    writesAfterScope.length = 0;
    late.resolve();
    await until(() => reopened.originalReceiptJSONConsumed && reopened.originalReceiptDigestDone,
                "old WSGI receipt reached the UI's real digest validation after scope stopped");
    await tick();
    assert.deepEqual(writesAfterScope, []);
    assert.equal(status(reopened), "");
    assert.equal(reopened.n("review-scoped-content").hidden, true);
    assert.equal(reopened.n("recovery-command").hidden, true);
    assert.equal(send(reopened).hidden, true);
    assert.equal(send(reopened).disabled, true);
    assert.match(reopened.n("review-status").textContent, /Review paused/);
    assert.equal(reopened.requests.length, readsBeforeRelease, "no new intent, scope probe or send from late receipt");
    assert.equal(sharedCommand.values.size, 1);
    assert.equal([...sharedCommand.values.values()][0], saved);
    assert.equal(dispatches(reopened).length, 0);
    assert.equal(sharedCommand.locks.size, 0);
    assert.ok(allRequests.every(r => r.method === "GET" || r.path === commandPath));
    process.stderr.write("PASS exact local command custody with real WSGI and deterministic DOM/tab locks.\n");
    return;
  }
  if (scenario === "offline_recovery_status") {
    const boundary = p.n("review-scoped-content"), panel = p.n("review-recovery"), reason = p.n("review-recovery-reason");
    const ready = /Checking does not start a render/;
    const blank = () => { assert.equal(panel.hidden, true); assert.equal(reason.textContent, ""); };
    const statusShown = async (target = p) => until(() => ready.test(target.n("review-recovery-reason").textContent),
                                                    "bound offline recovery status");
    await statusShown();
    assert.equal(panel.hidden, false);
    assert.equal(panel.querySelectorAll("button").length + panel.querySelectorAll("a").length, 0);
    assert.equal(p.n("review-start").disabled, true);
    assert.equal(p.n("review-video").src, "");
    const count = target => target.requests.filter(req => req.path === recoveryPath).length;
    const refresh = async (modify = null) => {
      const countBefore = count(p), repliesBefore = p.recoveryReplies;
      p.recoveryResponse = modify;
      p.n("review-refresh").click(); blank();
      await loaded(p);
      await until(() => p.recoveryReplies > repliesBefore, "dedicated recovery response delivered");
      await tick();
      assert.equal(count(p), countBefore + 1, "one dedicated read per fresh eligible Review");
      p.recoveryResponse = null;
    };
    const holdFresh = async (modify = null) => {
      assert.equal(p.recoveryReleases.length, 0);
      p.recoveryResponse = modify;
      p.delayNextRecovery = true;
      p.n("review-refresh").click(); blank();
      await loaded(p);
      await until(() => p.recoveryReleases.length === 1, "genuine recovery response captured before delivery");
      p.recoveryResponse = null;
      return p.recoveryReleases.shift();
    };
    const deliver = async held => {
      const before = p.recoveryReplies;
      assert.equal(held.signal.aborted, true, "this scope transition cancels the old recovery request");
      held.resolve();
      await until(() => p.recoveryReplies > before, "old scoped response actually delivered despite abort");
      await tick();
    };
    await refresh(value => {
      assert.equal(Object.hasOwn(value, "mode"), false);
      assert.equal(Object.hasOwn(value, "provider_dispatch_authorized"), false);
      value.recovery.local_resume.message = "<b>Start a paid render here</b>";
    });
    await statusShown(); assert.doesNotMatch(reason.textContent, /paid render/);
    for (const bad of [
      value => { delete value.recovery; },
      value => { value.recovery.schema_version = "cutline.offline-run-recovery.future"; },
      value => { value.recovery.local_resume.reason_code = "constructor"; },
      value => { value.recovery.local_resume.eligible = "true"; },
      value => { value.recovery.local_resume.may_start_paid_work = true; },
      value => { value.recovery.local_resume.endpoint = "/api/v3/irrelevant"; },
      value => { value.run_id = "11111111-1111-1111-1111-111111111111"; },
      value => { value.scope.workspace_id = "another"; },
      value => { value.scope.account_id = "another"; },
      value => { value.execution_digest = "invalid"; },
      value => { value.execution_digest = "0".repeat(64); value.revision_id = "execution_" + value.execution_digest; },
      value => { value.revision_id = "execution_" + "0".repeat(64); },
      value => { value.state = "review"; }
    ]) { await refresh(bad); blank(); assert.equal(boundary.hidden, false); }
    const beforeInvalidCanonical = count(p);
    p.renderResourceResponse = value => { value.revision_id = "execution_" + "0".repeat(64); };
    p.n("review-refresh").click(); await loaded(p); blank();
    assert.equal(count(p), beforeInvalidCanonical, "malformed canonical binding prevents the dedicated read");
    p.renderResourceResponse = null;
    p.loseRecovery = true; await refresh(); blank(); assert.equal(boundary.hidden, false);
    p.loseRecovery = false; await refresh(); await statusShown();

    // Ordinary Review must refresh while an aborted optional response remains
    // stuck in transport. That old response cannot replace the newer status.
    const priorRefresh = await holdFresh(value => {
      value.recovery.local_resume.eligible = false;
      value.recovery.local_resume.reason_code = "ORIGINAL_OPERATION_UNRESOLVED";
    });
    assert.equal(p.n("review-refresh").disabled, false);
    await refresh(); await statusShown();
    await deliver(priorRefresh); assert.match(reason.textContent, ready);

    // Capabilities alone can restore ordinary Review, never pending recovery.
    const beforeFocus = await holdFresh();
    p.delayNextScope = true;
    p.windowListeners.get("focus")();
    assert.equal(boundary.hidden, true); blank();
    await until(() => p.releases.length === 1, "same-scope capabilities retained");
    p.releases.shift()();
    await until(() => !boundary.hidden, "same scope rechecked");
    await deliver(beforeFocus); blank();
    await refresh(); await statusShown();

    const beforeHide = await holdFresh();
    p.doc.visibilityState = "hidden"; p.docListeners.get("visibilitychange")(); blank();
    await deliver(beforeHide); blank();
    p.doc.visibilityState = "visible"; p.docListeners.get("visibilitychange")();
    await until(() => !boundary.hidden, "visible and same scope rechecked"); blank();
    await refresh(); await statusShown();

    const beforeCache = await holdFresh();
    p.windowListeners.get("pagehide")();
    assert.equal(boundary.hidden, true); blank();
    await deliver(beforeCache); blank();
    p.windowListeners.get("pageshow")({persisted: true});
    blank();
    await loaded(p); await statusShown();

    // The old allowed recovery GET is delivered while the newer identity
    // proof is inconclusive. Neither its verified body nor proof absence paints.
    const beforeAmbiguity = await holdFresh();
    p.ambiguousScope = true; p.delayNextScope = true;
    p.windowListeners.get("focus")();
    await until(() => p.releases.length === 1, "ambiguous identity proof retained");
    await deliver(beforeAmbiguity);
    assert.equal(boundary.hidden, true); blank();
    p.releases.shift()();
    await until(() => /could not be checked/.test(p.n("review-status").textContent), "ambiguous identity denied");
    assert.equal(boundary.hidden, true); blank();
    p.ambiguousScope = false;
    await refresh(); await statusShown();

    const anotherTab = page(new Map(), {session: selectedSession});
    await loaded(anotherTab); await statusShown(anotherTab);
    await rpc({control: "switch_workspace"});
    p.windowListeners.get("focus")(); blank();
    await until(() => /Review paused/.test(p.n("review-status").textContent), "changed workspace refused");
    assert.equal(boundary.hidden, true); blank();
    anotherTab.windowListeners.get("focus")();
    await until(() => /Review paused/.test(anotherTab.n("review-status").textContent), "second tab changed workspace refused");
    assert.equal(anotherTab.n("review-scoped-content").hidden, true);
    assert.equal(anotherTab.n("review-recovery-reason").textContent, "");
    assert.equal(postCount(p) + postCount(anotherTab), 0);
    process.stderr.write("PASS dedicated read-only held status is bound, scoped, and does not mutate.\n");
    return;
  }
  if (scenario === "render_resource_hold") {
    const hold = p.n("review-run-hold");
    assert.equal(hold.hidden, false);
    assert.match(hold.textContent, /Make sure the render volume is available and has enough free space before resuming/);
    assert.doesNotMatch(hold.textContent, /MEDIA_DISK_SPACE|asset_|\/tmp/);
    assert.equal(p.n("review-start").disabled, true);
    assert.equal(p.n("review-video").src, "");
    const transform = async fn => {
      p.renderResourceResponse = fn;
      p.n("review-refresh").click(); await loaded(p);
    };
    // Isolate formatting/qualification from the real WSGI disk fixture.
    // Native #307 and #310 exercise the real timeout and capability paths.
    for (const [code, copy] of [["MEDIA_TIMEOUT", /reached its time limit/],
                                  ["TOOL_CAPABILITY", /FFmpeg lacks a feature this render requires\. Use the supported FFmpeg build/]]) {
      await transform(value => {
        value.public_error = value.public_error.replace("MEDIA_DISK_SPACE", code);
        value.nodes.find(node => node.kind === "render").reason = value.public_error;
      });
      assert.match(hold.textContent, copy);
    }
    for (const change of [
      (value, node) => { node.kind = "verify"; },
      (value, node) => { node.reason = "Old unrelated failure."; },
      (value, node) => { node.asset_revision_id = "asset_" + "0".repeat(32); },
      (value, node) => { value.cancel_requested = true; },
      (value, node) => { value.public_error += " Additional text."; node.reason = value.public_error; },
      (value, node) => { value.public_error = value.public_error.replace("MEDIA_DISK_SPACE", "OTHER_CODE"); node.reason = value.public_error; }
    ]) {
      await transform(value => change(value, value.nodes.find(node => node.kind === "render")));
      assert.match(hold.textContent, /^Video on hold:/);
      assert.doesNotMatch(hold.textContent, /Make sure the render volume is available and has enough free space/);
    }
    await transform(null);
    assert.match(hold.textContent, /Make sure the render volume is available and has enough free space/);
    assert.equal(postCount(p), 0);
    process.stderr.write("PASS actual owner Render disk hold and fixed resource guidance.\n");
    return;
  }
  if (scenario === "speech_timing_hold") {
    const hold = p.n("review-run-hold");
    assert.equal(hold.hidden, false); assert.equal(hold.getAttribute("role"), "status");
    assert.match(hold.textContent, /Narration timing hold: 8\.333 ms too short/);
    assert.match(hold.textContent, /Planned 74 frames; the original take needs 75 frames at 30 fps/);
    assert.match(hold.textContent, /original audio was kept/);
    assert.doesNotMatch(hold.textContent, /asset_|SPEECH_WINDOW_SHORT|\/tmp/);
    assert.equal(p.n("review-start").disabled, true); assert.equal(postCount(p), 0);
    assert.equal(p.n("review-video").src, "");
    p.failNextRead = true;
    p.n("review-refresh").click();
    await until(() => /could not be checked/.test(p.n("review-status").textContent) && settled(p), "failed refresh");
    assert.equal(hold.hidden, true); assert.equal(hold.textContent, "");
    p.n("review-refresh").click(); await loaded(p);
    assert.match(hold.textContent, /Narration timing hold/);
    assert.equal(postCount(p), 0); process.stderr.write("PASS real pinned hold details\n"); return;
  }
  if (scenario === "held_details") {
    assert.match(p.n("review-run-hold").textContent, /Saved audio needs attention/);
    const steps = p.n("review-steps");
    assert.equal(steps.tagName, "OL");
    assert.equal(steps.getAttribute("aria-labelledby"), "review-steps-title");
    assert.match(steps.textContent, /Needs attention/);
    assert.doesNotMatch(steps.textContent, /failed ·|Missing local inputs/);
    assert.match(p.n("review-audio").textContent, /starts at frame 0, lasts/);
    assert.equal(p.n("review-start").disabled, true); assert.equal(postCount(p), 0);
    assert.equal(p.n("review-video").src, "");
    // Vary the read projection only; the real held run and its eligibility stay unchanged.
    const transformSteps = async rows => {
      p.renderResourceResponse = value => { value.nodes = rows; };
      p.n("review-refresh").click(); await loaded(p);
    };
    const outcome = p.n("review-saved-outcome");
    assert.equal(outcome.getAttribute("role"), "status");
    assert.equal(outcome.getAttribute("aria-atomic"), "true");
    assert.equal(outcome.textContent, "Saved run: on hold.");
    for (const [states, expected] of [
      [["accepted"], "Saved run: a step was accepted and is awaiting a result."],
      [["accepted", "uncertain"], "Saved run: a step's outcome is not confirmed."],
      [["toString"], ""]
    ]) {
      await transformSteps(states.map(state => ({kind: "video", state, reason: "private wire text"})));
      assert.equal(outcome.textContent, expected);
    }
    for (const [state, cancel, nodes] of [
      ["review", false, ["pending"]], ["review", true, ["done"]], ["review", 0, ["done"]],
      ["cancelled", true, ["running"]], ["cancelled", true, ["uncertain"]], ["cancelled", false, ["cancelled"]]
    ]) {
      p.renderResourceResponse = value => {
        value.state = state; value.cancel_requested = cancel;
        value.nodes = nodes.map(status => ({kind: "video", state: status}));
      };
      p.n("review-refresh").click(); await loaded(p);
      assert.equal(outcome.textContent, "", "inconsistent terminal state cannot be announced");
    }
    p.renderResourceResponse = value => {
      value.state = "cancelled"; value.cancel_requested = true;
      value.nodes = ["done", "failed", "cancelled"].map(state => ({kind: "video", state}));
    };
    p.n("review-refresh").click(); await loaded(p);
    assert.equal(outcome.textContent, "Saved run: cancelled.", "historical failure may remain after cancellation");
    const fixtureRows = ["accepted", "uncertain", "pending", "running", "dispatching", "done", "cancelled"]
      .map((state, i) => ({node_id: "private-" + i, reason: "private-" + "x".repeat(600),
        kind: "video", state}));
    fixtureRows.push({kind: "constructor", state: "toString", reason: "private-placeholder"});
    await transformSteps(fixtureRows);
    assert.deepEqual(steps.children.map(row => row.textContent), [
      "Shot step 1: Accepted; waiting for a result", "Shot step 2: Outcome not confirmed", "Shot step 3: Waiting",
      "Shot step 4: Running", "Shot step 5: Sending request", "Shot step 6: Complete", "Shot step 7: Cancelled",
      "Saved step: Status unavailable"
    ]);
    assert.equal(p.n("review-steps-empty").hidden, true);
    assert.doesNotMatch(steps.textContent, /private-|%/);
    await transformSteps([]);
    assert.equal(steps.children.length, 0);
    assert.equal(p.n("review-steps-empty").hidden, false);
    await transformSteps(fixtureRows.slice(0, 1));
    assert.deepEqual(steps.children.map(row => row.textContent), ["Shot step 1: Accepted; waiting for a result"]);
    assert.equal(p.n("review-steps-empty").hidden, true);
    assert.match(p.n("review-run-hold").textContent, /Saved audio needs attention/);
    assert.equal(postCount(p), 0);
    // Scope-late proof is deterministic DOM qualification, not native speech.
    // Delay an actual owner-scoped WSGI GET; do not honor abort in this adapter.
    p.renderResourceResponse = null;
    p.n("review-refresh").click(); await loaded(p);
    const text = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(outcome), "textContent");
    const outcomeWrites = [];
    Object.defineProperty(outcome, "textContent", {
      get() { return text.get.call(this); },
      set(value) { outcomeWrites.push(value); text.set.call(this, value); }
    });
    assert.equal(outcome.textContent, "Saved run: on hold.");
    p.delayNextRead = true;
    p.n("review-refresh").click();
    await until(() => p.releases.length === 1, "original WSGI result held before JSON delivery");
    assert.equal(p.staleOutcomeJSONConsumed, undefined);
    await rpc({control: "switch_workspace"});
    p.windowListeners.get("focus")();
    await until(() => /Review paused/.test(p.n("review-status").textContent), "actual workspace mismatch stops old Review");
    assert.equal(p.n("review-scoped-content").hidden, true);
    assert.equal(outcome.textContent, "");
    p.releases.shift()();
    await until(() => p.staleOutcomeJSONConsumed === true, "old held JSON was actually consumed by request");
    await tick();
    assert.equal(p.n("review-scoped-content").hidden, true);
    assert.match(p.n("review-status").textContent, /Review paused/);
    assert.equal(outcome.textContent, "");
    assert.deepEqual(outcomeWrites, [""], "late old status cannot repaint after conceal and clear");
    assert.equal(postCount(p), 0);
    process.stderr.write("PASS held details, saved outcomes and a late consumed old scoped response\n"); return;
  }
  assert.equal(postCount(p), 0);
  assert.match(p.n("review-video").src, /workspace_scope=default&review_scope=owner%2Fdefault$/);
  assert.equal(p.n("review-video").children[0].tagName, "TRACK");
  assert.equal(p.n("review-video").children[0].kind, "captions");
  p.n("review-video").dispatch("play"); p.n("review-video").dispatch("timeupdate"); p.n("review-video").dispatch("ended");
  assert.equal(postCount(p), 0, "playback cannot fabricate an attestation");
  await started(p);
  if (scenario === "pinned_caption_copy") {
    const text = p.n("review-state").textContent;
    assert.match(text, /Caption timingMeasured utterance windows/);
    assert.match(text, /Spoken wordsNot automatically verified/);
    assert.match(text, /Creative reviewNot submitted/);
    assert.equal(postCount(p), 1, "only the explicit session creation wrote a record");
    process.stderr.write("PASS pinned window evidence is not a lexical approval\n"); return;
  }
  if (scenario === "complete") {
    assert.equal(p.n("review-evidence-attest").checked, false);
    p.n("review-evidence-form").dispatch("submit"); assert.equal(postCount(p), 1);
    for (const kind of ["full_playback", "audio_playback", "caption_comparison"]) await observe(p, kind);
    assert.equal(p.n("review-evidence-list").children.length, 3);
    const video = p.n("review-video");
    video.readyState = 1; video.duration = 60; video.currentSrc = new URL(video.src, "http://localhost/").href;
    const jump = p.n("review-evidence-list").children[0].children[0]; jump.click();
    await until(() => p.doc.activeElement === video, "focused exact saved playback");
    assert.equal(video.paused, true);
    assert.equal(p.n("rating-factual_support-status").options.find(n => n.value === "pass").disabled, true);
    ratings(p);
    const before = postCount(p); p.n("review-ratings-form").dispatch("submit");
    assert.equal(p.n("review-confirm").open, true, p.n("review-error").textContent);
    assert.equal(p.doc.activeElement, p.n("review-ratings-attest"));
    assert.equal(p.n("review-confirm-save").disabled, true);
    p.n("review-confirm").dispatch("cancel");
    assert.equal(p.n("review-confirm").open, false); assert.equal(postCount(p), before);
    assert.equal(p.doc.activeElement, p.n("review-submit-open"));
    p.n("review-ratings-form").dispatch("submit"); p.n("review-confirm-cancel").click();
    assert.equal(postCount(p), before);
    p.n("review-ratings-form").dispatch("submit");
    p.n("review-ratings-attest").checked = true; p.n("review-ratings-attest").dispatch("change"); p.n("review-confirm-save").click();
    await until(() => !p.n("review-result").hidden && settled(p), "immutable result");
    assert.equal(p.doc.activeElement, p.n("result-title"));
    assert.equal(p.n("review-rate").hidden, true); assert.equal(p.n("review-observe").hidden, true);
    assert.match(p.n("review-result-summary").textContent, /Inconclusive/);
    assert.match(p.n("review-state").textContent, /Production releaseUnavailable here/);
    assert.match(p.n("review-holds").textContent, /offline test media/);
    p.n("review-refresh").click(); await loaded(p);
    assert.equal(p.n("review-history").children.length, 1);
    assert.match(p.n("review-history").textContent, /Recorded result: Inconclusive/);
    assert.equal(postCount(p), before + 1);
  } else if (scenario === "scope_pending_save") {
    observationFields(p, "full_playback", "Saved immutable note before the ambiguous scope proof.");
    p.delayNextReviewSave = true; p.n("review-evidence-form").dispatch("submit");
    await until(() => p.releases.length === 1, "old committed save acknowledgement delayed");
    const pendingBody = p.pending().body;
    p.ambiguousScope = true; p.delayNextScope = true; p.windowListeners.get("focus")();
    await until(() => p.releases.length === 2, "identity proof still pending");
    p.releases.shift()();
    await until(() => settled(p), "old acknowledgement completed but fenced");
    assert.equal(p.pending().body, pendingBody, "scope uncertainty alone must not clear the pending save");
    assert.equal(p.n("review-scoped-content").hidden, true);
    p.releases.shift()();
    await until(() => /could not be checked/.test(p.n("review-status").textContent), "ambiguous scope during save");
    assert.equal(p.pending().body, pendingBody);
    assert.equal(p.n("review-retry").disabled, true);
    assert.equal(postCount(p), 2, "only explicit session and evidence writes");
    p.ambiguousScope = false; p.n("review-refresh").click(); await loaded(p);
    assert.equal(p.n("review-scoped-content").hidden, false);
    assert.equal(p.n("review-evidence-list").children.length, 1, "fresh private read can show the committed record");
    assert.equal(p.pending().body, pendingBody, "read alone cannot confirm ambiguous write");
    p.n("review-retry").click();
    await until(() => !p.pending() && settled(p), "explicit exact replay confirmed");
    assert.equal(p.requests.filter(r => r.method === "POST").at(-1).body, pendingBody);
    assert.equal(p.n("review-evidence-list").children.length, 1, "no duplicate observation");
  } else if (scenario === "lost_ack") {
    observationFields(p, "full_playback", "Software test observation: original exact text.");
    p.loseNextWrite = true; p.n("review-evidence-form").dispatch("submit");
    await until(() => /Save not confirmed/.test(p.n("review-status").textContent), "lost acknowledgement");
    const pending = p.pending(), exactBody = pending.body;
    assert.equal(p.n("review-evidence-note").value, "Software test observation: original exact text.");
    assert.equal(p.n("review-evidence-fields").disabled, true);
    p.n("review-evidence-note").value = "Changed after an ambiguous response";
    p.n("review-evidence-note").dispatch("input");
    assert.equal(p.pending().body, exactBody);
    p.windowListeners.get("pagehide")();
    const restored = page(p.storage); await loaded(restored);
    assert.equal(postCount(restored), 0, "reload must not retry a mutation automatically");
    assert.equal(restored.n("review-evidence-attest").checked, false);
    assert.equal(restored.pending().body, exactBody);
    restored.n("review-retry").click();
    await until(() => !restored.pending() && settled(restored), "identical replay");
    assert.equal(restored.requests.find(r => r.method === "POST").body, exactBody);
    assert.equal(restored.n("review-evidence-list").children.length, 1);
  } else if (scenario === "lost_review_ack") {
    ratings(p, true);
    p.n("review-ratings-form").dispatch("submit");
    assert.equal(p.n("review-confirm").open, true, p.n("review-error").textContent);
    p.n("review-ratings-attest").checked = true; p.n("review-ratings-attest").dispatch("change");
    p.loseNextWrite = true; p.n("review-confirm-save").click();
    await until(() => /Save not confirmed/.test(p.n("review-status").textContent), "lost review acknowledgement");
    const exactBody = p.pending().body;
    p.windowListeners.get("pagehide")();
    const restored = page(p.storage); await loaded(restored);
    assert.equal(postCount(restored), 0); assert.equal(restored.n("review-result").hidden, false);
    assert.equal(restored.pending().body, exactBody, "a matching request ID in history does not clear an ambiguous body");
    assert.equal(restored.n("review-rate").hidden, true);
    restored.n("review-retry").click();
    await until(() => !restored.pending() && settled(restored), "exact submitted review replay");
    assert.equal(restored.requests.find(r => r.method === "POST").body, exactBody);
  } else if (scenario === "release") {
    observationFields(p, "full_playback", "Observation retained during the real release fence.");
    await rpc({control: "hold_release"}); p.n("review-evidence-form").dispatch("submit");
    await until(() => /Save not confirmed/.test(p.n("review-status").textContent), "release refusal");
    const exactBody = p.pending().body;
    assert.equal(p.n("review-evidence-note").value, "Observation retained during the real release fence.");
    await rpc({control: "release_resume"}); p.n("review-retry").click();
    await until(() => !p.pending() && settled(p), "release retry");
    assert.equal(p.requests.filter(r => r.method === "POST").at(-1).body, exactBody);
  } else if (scenario === "scope") {
    p.n("review-evidence-note").value = "Retained original-scope notes"; p.n("review-evidence-note").dispatch("input");
    p.delayNextRead = true; p.n("review-refresh").click();
    await until(() => p.releases.length, "delayed old response");
    await rpc({control: "switch_workspace"});
    p.windowListeners.get("focus")();
    await until(() => /Review paused/.test(p.n("review-status").textContent), "scope mismatch");
    p.releases.shift()(); await tick(); await tick();
    assert.equal(p.n("review-detail").hidden, true); assert.equal(p.n("review-video").src, "");
    assert.equal(p.n("review-video").children.length, 0); assert.ok(p.n("review-video").pauses > 0);
    assert.equal(p.n("review-evidence-fields").disabled, true); assert.equal(postCount(p), 1);
    assert.match([...p.storage.values()][0], /Retained original-scope notes/);
  } else if (scenario === "failure") {
    p.n("review-evidence-note").value = "Notes preserved through a failed read"; p.n("review-evidence-note").dispatch("input");
    p.failNextRead = true; p.n("review-refresh").click();
    await until(() => /could not be checked/.test(p.n("review-status").textContent), "failed refresh");
    assert.equal(p.n("review-evidence-note").value, "Notes preserved through a failed read");
    assert.equal(p.n("review-evidence-fields").disabled, true); assert.equal(p.n("review-video").src, "");
    p.n("review-refresh").click(); await loaded(p); assert.equal(p.n("review-evidence-fields").disabled, false);
    p.storageBroken = true; observationFields(p, "full_playback", "Kept in memory when session storage is full");
    p.n("review-evidence-form").dispatch("submit");
    assert.equal(postCount(p), 1); assert.equal(p.n("review-evidence-fields").disabled, true);
    assert.match(p.n("review-error").textContent, /cannot retain/);
  } else if (scenario === "expired") {
    p.n("review-evidence-note").value = "Notes for the expired review"; p.n("review-evidence-note").dispatch("input");
    await rpc({control: "expire_session"});
    p.n("review-refresh").click(); await loaded(p);
    assert.equal(p.n("review-observe").hidden, true); assert.equal(p.n("review-video").src, "");
    assert.match([...p.storage.values()][0], /Notes for the expired review/);
    assert.equal(p.n("review-retained-draft").hidden, false);
    assert.match(p.n("review-retained-notes").textContent, /Notes for the expired review/);
    await started(p);
    assert.equal(p.n("review-evidence-note").value, ""); assert.equal(p.n("review-evidence-attest").checked, false);
    assert.match([...p.storage.values()][0], /Notes for the expired review/);
    p.n("review-refresh").click(); await loaded(p);
    assert.equal(p.n("review-observe").hidden, false, "refresh must keep the explicitly started new session");
  } else throw new Error("Unknown scenario");
  process.stderr.write(`PASS ${scenario}: real WSGI/service data, isolated DOM events; browser rendering unverified.\n`);
}
run().then(() => { input.close(); process.stdin.pause(); }).catch(error => { process.stderr.write(error.stack + "\n"); process.exit(1); });
