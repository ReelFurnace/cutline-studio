"use strict";
// Repository DOM harness for imported planning; media decoding and native dialog rendering are not a
// browser acceptance test. Every API response comes from the real WSGI service.
const assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm"), readline = require("node:readline");
const {webcrypto} = require("node:crypto");
const [scenario, initialJob] = process.argv.slice(2);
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
    get value() { return this.hasValue ? this._value : this.tagName === "SELECT" ? (this.options[0]?.value || "") : this.tagName === "TEXTAREA" ? this._text.trim() : ""; }
    get options() { return this.querySelectorAll("option"); }
    append(...nodes) { for (let node of nodes) { if (typeof node === "string") { const text = new Node("text"); text.textContent = node; node = text; } node.parentNode = this; this.children.push(node); } }
    replaceChildren(...nodes) { this.children = []; this._text = ""; this.append(...nodes); }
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
    play() { throw new Error("The director client must not start playback automatically"); }
    load() { this.loads++; }
    showModal() { this.open = true; }
    close() { this.open = false; }
  }
  const root = new Node("root"), stack = [root];
  for (const token of fs.readFileSync("web/director.html", "utf8").matchAll(/<!--[\s\S]*?-->|<![^>]*>|<\/?[^>]+>|[^<]+/g)) {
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
  const metadata = {scope: "default", account: "owner", workspace: "default", job: initialJob || "", plan: ""};
  doc = {activeElement: null, visibilityState: "visible", getElementById: id => registry.get(id), createElement: tag => new Node(tag),
    querySelector(selector) { const key = selector.match(/director-(.*)"/)[1]; return {content: metadata[key]}; },
    addEventListener(type, fn) { docListeners.set(type, fn); }};
  return {doc, metadata, registry, windowListeners, docListeners, window: {addEventListener(type, fn) { windowListeners.set(type, fn); }}};
}
function page(shared = new Map(), options = {}) {
  const state = dom(); state.storage = shared; state.requests = [];
  state.failNextRead = false; state.loseNextWrite = false; state.delayNextRead = false; state.releases = [];
  const storage = {getItem: key => shared.get(key) || null, removeItem: key => shared.delete(key),
    setItem(key, value) { if (state.storageBroken) throw new Error("Storage full"); shared.set(key, value); }};
  state.storageBroken = !!options.storageBroken;
  state.metadata.job = options.job ?? initialJob ?? ""; state.metadata.plan = options.plan || "";
  state.metadata["duration-actions"] = options.durationEpoch ? "on" : "off";
  state.metadata["duration-authority-epoch"] = options.durationEpoch;
  const request = async (path, opts = {}) => {
    assert.ok(path.startsWith("/api/v3/"), "only the dedicated V3 API is reachable");
    const message = {path, method: opts.method || "GET", body: opts.body, headers: opts.headers};
    state.requests.push(message); allRequests.push(message);
    assert.equal(opts.credentials, "same-origin"); assert.equal(opts.cache, "no-store");
    assert.equal(opts.headers["X-Cutline-Review-Scope"], "owner/default");
    if (state.failNextRead && message.method === "GET") { state.failNextRead = false; throw new Error("Software fixture unavailable read"); }
    const durationProposal = path === "/api/v3/director/duration-proposal";
    const mutateProposal = durationProposal ? state.mutateNextProposal : null;
    if (durationProposal) state.mutateNextProposal = null;
    const hold = state.delayNextRead && message.method === "GET" || durationProposal && state.delayNextProposal;
    if (durationProposal) state.delayNextProposal = false;
    if (hold && message.method === "GET") state.delayNextRead = false;
    if (state.dropBeforePath === path) {
      state.dropBeforePath = null; throw new Error("Software fixture did not deliver the request");
    }
    const response = await rpc(message);
    if (hold) await new Promise(resolve => state.releases.push(resolve));
    if (state.loseNextWrite && message.method === "POST" && (!state.losePath || path === state.losePath)) {
      state.loseNextWrite = false;
      if (state.inspectDroppedWrite) {
        const inspect = state.inspectDroppedWrite; state.inspectDroppedWrite = null;
        state.droppedWriteEvidence = inspect(response, message);
      }
      throw new Error("Software fixture withheld the write response");
    }
    if (state.inspectDeliveredWrite && message.method === "POST" && path === state.inspectDeliveredPath)
      state.inspectDeliveredWrite(response);
    return {status: response.status, ok: response.status >= 200 && response.status < 300,
      headers: {get: key => response.headers[key] || null}, json: async () => {
        const value = JSON.parse(response.body);
        if (mutateProposal) mutateProposal(value);
        if (scenario === "future_envelope") value.api_version = "cutline.api.future";
        else if (scenario === "absent_envelope") delete value.api_version;
        if (path === "/api/v3/director/jobs" || path.endsWith("/review")) {
          if (scenario === "preflight_absent" && path.endsWith("/review")) delete value.planning_preflight;
          if (scenario === "preflight_authority_conflict" && value.planning_preflight)
            value.planning_preflight.provider_dispatch_authorized = true;
          if (scenario === "preflight_future" && value.planning_preflight)
            value.planning_preflight.schema_version = "cutline.director-preflight.future";
          if (scenario === "preflight_false_profile" && value.planning_preflight)
            value.planning_preflight.profile = null;
          if (scenario === "preflight_numeric_claim" && value.planning_preflight)
            value.planning_preflight.paid_estimate.cents = 0;
          if (scenario === "preflight_same_shape_other_profile" && value.planning_preflight)
            value.planning_preflight.profile.provider = "different-provider";
          if (scenario === "preflight_extra_state" && value.planning_preflight)
            value.planning_preflight.authorized_exposure.currency = "USD";
          if (scenario === "preflight_future_held_state" && path.endsWith("/review"))
            value.state = "future_invalid_state";
          if (scenario === "preflight_wrong_conditioning_path" && path.endsWith("/review")) {
            value.can_prepare = false;
            value.preview_findings = [{code:"OFFLINE_CONDITIONING_UNSUPPORTED", path:"$.assets", message:"Fixture only"}];
          }
        }
        return value;
      }};
  };
  const context = {document: state.doc, window: state.window, fetch: request, sessionStorage: storage, crypto: webcrypto,
    AbortController, TextEncoder, URL, setTimeout, clearTimeout, console, history: {replaceState(_state, _unused, path) { state.path = path; }}};
  vm.runInNewContext(fs.readFileSync("web/director.js", "utf8"), context);
  state.n = id => { const node = state.doc.getElementById(`director-${id}`); assert.ok(node, id); return node; };
  state.pending = () => JSON.parse([...shared.values()][0] || "{}").pending;
  return state;
}
const postCount = p => p.requests.filter(r => r.method === "POST").length;
const posts = p => p.requests.filter(r => r.method === "POST");
const fill = (p, fixture) => {
  const brief = fixture.brief;
  for (const [id, value] of Object.entries({brief: brief.brief, genre: brief.genre, audience: brief.audience,
    narration: brief.narration, factual: brief.factual_mode, target: String(brief.duration_policy.target_frames / 30),
    maximum: String(brief.duration_policy.maximum_frames / 30), "minimum-mode": brief.duration_policy.minimum_frames === null ? "off" : "on",
    minimum: brief.duration_policy.minimum_frames === null ? "" : String(brief.duration_policy.minimum_frames / 30),
    sources: JSON.stringify(brief.sources), modes: JSON.stringify(brief.required_video_modes), response: JSON.stringify(fixture.candidate)})) p.n(id).value = value;
  p.n("minimum-mode").dispatch("change");
};
const ready = p => until(() => !p.n("import-fields").disabled, "authenticated plan reads complete");
const settled = p => until(() => !p.pending() && !p.n("import-fields").disabled && !p.n("detail").hidden, "explicit save acknowledged and selected detail read");
async function imported(p, fixture) {
  fill(p, fixture); p.n("import-form").dispatch("submit"); await settled(p);
  assert.match(p.n("state").textContent, /valid_draft/);
}
async function prepared(p) {
  p.n("local-confirm").checked = true; p.n("local-confirm").dispatch("change");
  assert.equal(p.n("prepare").disabled, false); p.n("prepare").click(); await settled(p);
  assert.equal(p.n("admit").disabled, false);
}
async function main() {
  const fixture = JSON.parse((await rpc({control: "fixture"})).body);
  if (["future_envelope", "absent_envelope"].includes(scenario)) {
    const p = page(); await until(() => p.n("error").textContent.includes("Unsupported saved response version"), "incompatible version refused");
    assert.equal(p.n("import-fields").disabled, true); assert.equal(postCount(p), 0);
  } else if (scenario === "import_review") {
    const p = page(); await ready(p);
    assert.equal(postCount(p), 0);
    fill(p, fixture); p.n("factual").value = "";
    p.n("import-form").dispatch("submit"); await tick();
    assert.equal(postCount(p), 0); assert.equal(p.doc.activeElement, p.n("error"));
    p.n("factual").value = fixture.brief.factual_mode; p.n("import-form").dispatch("submit"); await settled(p);
    assert.equal(postCount(p), 2); assert.equal(p.n("shots").children.length, fixture.candidate.manifest.shots.length);
    assert.match(p.n("audio").textContent, /crosses 3 visual cuts/);
    assert.match(p.n("audio").textContent, /Intentional silence/);
    assert.match(p.n("state").textContent, /Unverified supplied material/);
    assert.match(p.n("state").textContent, /Disabled/);
    const job = JSON.parse(posts(p)[1].body);
    assert.equal(job.brief.duration_policy.minimum_frames, null);
    assert.equal(job.brief.duration_policy.target_frames, 900);
    assert.equal(job.brief.duration_policy.maximum_frames, 1800);
    assert.deepEqual(JSON.parse(job.responses[0]), fixture.candidate);
    assert.equal(p.n("admit").disabled, true);
    p.n("refresh").click(); await ready(p); assert.equal(postCount(p), 2);
    assert.equal(p.doc.activeElement, p.n("state-title"));
    assert.equal(p.n("sources-view").querySelectorAll("script").length, 0);
  } else if (["prism_control", "prism_reversed", "adjacent_claims"].includes(scenario)) {
    const p = page(); await ready(p);
    const [first, second] = p.n("claims").children;
    const compare = row => {
      const [details] = row.querySelectorAll("details");
      const [summary] = details.querySelectorAll("summary");
      assert.match(summary.textContent, /Compare sources, shots and speech/);
      details.open = true; details.dispatch("toggle");
      const text = details.textContent;
      assert.equal(details.querySelectorAll("script").length, 0);
      assert.equal(details.querySelectorAll("a").length, 0);
      details.open = false; details.dispatch("toggle");
      assert.equal(details.textContent, summary.textContent);
      return text;
    };
    const a = compare(first), b = compare(second);
    assert.equal((a.match(/Full narration text/g) || []).length, 1, "one take crossing two shots");
    assert.match(a, /shot_1.*shot_2/);
    assert.doesNotMatch(a, /shot_3/);
    if (scenario === "adjacent_claims") {
      assert.match(a, /<script>fixture/);
      assert.match(a, /First passage/);
      assert.doesNotMatch(a, /Next passage/);
      assert.match(second.textContent, /No supplied source/);
      assert.match(b, /No planned speech overlaps/);
      assert.doesNotMatch(b, /Full narration text/);
      assert.match(p.n("claims").textContent, /No claim links.*Next passage/);
    } else {
      assert.match(a, /different wavelengths refract by different amounts/);
      assert.doesNotMatch(a, /prism_demo/);
      assert.match(second.textContent, /Violet bends more than red in this prism/);
      assert.match(b, /prism_demo.*violet ray deviates more than the red ray/);
      assert.match(b, /event_3: Compare the outgoing paths.*shot_3.*violet bends farther than red/);
      assert.doesNotMatch(b, /visible_light|shot_4|audio_silence/);
      assert.match(b, /Full narration text.*audio_voice.*720 frames/);
      assert.match(b, scenario === "prism_control" ? /Violet bends more than red\./ : /Red bends more than violet\./);
      assert.match(p.n("state").textContent, /Unverified supplied material/);
    }
    assert.equal(postCount(p), 0);
    assert.equal(p.n("prepare").disabled, true);
  } else if (scenario === "saved_rejection_action") {
    const p = page(); await ready(p);
    assert.match(p.n("state").textContent, /rejected/);
    const findings = p.n("issues").children.map(row => row.textContent);
    assert.ok(findings.includes("CLAIM_MAP_REQUIRED: A nonfiction draft needs an explicit claim/source map. ($.claims) — Map material claims to supplied source IDs or label them as inference for review."), JSON.stringify(findings));
    assert.ok(findings.some(row => row.startsWith("CORRECTION_EXHAUSTED:") && row.includes("Review the retained findings and revise the brief")), JSON.stringify(findings));
    p.n("local-confirm").checked = true; p.n("local-confirm").dispatch("change");
    assert.equal(p.n("prepare").disabled, true); assert.equal(postCount(p), 0);
  } else if (scenario === "compile_hold") {
    const p = page(); await ready(p);
    const timeline = fixture.candidate.manifest.timeline;
    for (const track of [timeline.video, timeline.audio]) [track[0], track[1]] = [track[1], track[0]];
    await imported(p, fixture);
    const issues = p.n("issues").textContent;
    for (const track of ["audio", "video"]) {
      assert.ok(issues.includes(track.toUpperCase() + "_PLACEMENT_ORDER"), issues);
      assert.ok(issues.includes("$.timeline." + track + "[1].start_frame"), issues);
      assert.ok(issues.includes("Reorder the " + track + " placements"), issues);
    }
    p.n("local-confirm").checked = true; p.n("local-confirm").dispatch("change");
    assert.equal(p.n("prepare").disabled, true); p.n("prepare").click();
    assert.equal(postCount(p), 2);
  } else if (scenario === "duration_import") {
    const p = page(); await ready(p); fill(p, fixture);
    // The import must never invent bounds for a response or silently lower a floor.
    const originalResponse = p.n("response").value;
    p.n("minimum-mode").value = "on"; p.n("minimum-mode").dispatch("change");
    for (const [floor, diagnostic] of [
      ["45", /minimum is 45 s.*preferred length is 30 s.*original brief/i],
      ["61", /offline preview.*60 seconds.*not shortened/i],
    ]) {
      p.n("minimum").value = floor; p.n("import-form").dispatch("submit"); await tick();
      assert.match(p.n("error").textContent, diagnostic);
      assert.equal(p.n("minimum").value, floor); assert.equal(p.n("target").value, "30");
      assert.equal(p.n("maximum").value, "60"); assert.equal(p.n("response").value, originalResponse);
      assert.equal(postCount(p), 0); assert.equal(p.pending(), null);
    }
    // An actual saved 45 s plan with a nondefault original maximum still imports unchanged.
    const sample = JSON.parse(fs.readFileSync("tests/fixtures/v3_director/corpus.json", "utf8"))
      .cases.find(entry => entry.id === "documentary_workshop_45");
    const policy = {minimum_frames: 1350, target_frames: 1350, maximum_frames: 1650};
    sample.candidate.manifest.duration_policy = {...policy}; sample.brief.duration_policy = {...policy};
    await imported(p, sample);
    const job = JSON.parse(posts(p)[1].body);
    assert.deepEqual(job.brief.duration_policy, policy); assert.equal(job.responses[0], JSON.stringify(sample.candidate));
    assert.equal(postCount(p), 2);
    const counts = JSON.parse((await rpc({control: "counts"})).body);
    assert.equal(counts.runs, 0); assert.equal(counts.money, 0);
  } else if (scenario === "dynamic_constraints") {
    const corpus = JSON.parse(fs.readFileSync("tests/fixtures/v3_director/corpus.json", "utf8")).cases;
    const storage = new Map(), p = page(storage); await ready(p);
    const cases = [["silent_window_30", 2], ["science_prism_30", 4], ["science_water_cycle_30", 7]];
    for (const [id, size] of cases) {
      const sample = corpus.find(entry => entry.id === id);
      fill(p, sample);
      if (size === 4) {
        p.n("minimum-mode").value = "on"; p.n("minimum-mode").dispatch("change");
        assert.equal(p.n("minimum").disabled, false);
        p.n("minimum").value = "61";
        p.n("minimum-mode").value = "off"; p.n("minimum-mode").dispatch("change");
        assert.equal(p.n("minimum").disabled, true);
        for (const invalid of ["0", "1e3", "0.001", "10000.01"]) {
          p.n("quote-cap").value = invalid; p.n("import-form").dispatch("submit"); await tick();
          assert.match(p.n("error").textContent, /Planning budget.*Nothing was sent/);
          assert.equal(p.doc.activeElement, p.n("error"));
          assert.equal(p.n("response").value, JSON.stringify(sample.candidate));
          assert.equal(postCount(p), 2);
        }
      }
      p.n("quote-cap").value = size === 4 ? "5.07" : "";
      p.n("import-form").dispatch("submit"); await settled(p);
      assert.match(p.n("state").textContent, new RegExp("30\\.00 s \\(900 frames\\) · " + size + " shots"));
      assert.match(p.n("state").textContent, /Paid generation estimateUnavailable/);
      assert.match(p.n("state").textContent, /Authorized paid exposureNo paid spending authorized/);
      assert.match(p.n("profile-help").textContent, /720 × 1280 portrait plan using synthetic local media/);
      assert.match(p.n("audio").textContent, /Intentional silence/);
      assert.equal(p.n("shots").children.length, size);
      assert.equal(p.n("admit").disabled, true);
      const body = JSON.parse(posts(p).at(-1).body);
      assert.equal(body.brief.duration_policy.minimum_frames, null, "off does not send the remembered minimum");
      assert.equal(body.quote_ceiling_cents, size === 4 ? 507 : null);
      assert.match(p.n("state").textContent, size === 4 ? /\$5\.07 USD · not spending approval/ : /Planning budget ceilingNot set/);
      const durations = sample.candidate.manifest.timeline.video.map(shot => shot.duration_frames);
      assert.equal(durations.reduce((sum, n) => sum + n, 0), 900);
      if (size > 2) assert.ok(new Set(durations).size > 1);
      assert.deepEqual(p.n("shots").children.map(row => row.children[1].textContent.match(/\(([0-9]+) frames\)/)[1]), durations.map(String));
      if (size === 4) assert.match(p.n("audio").textContent, /crosses 3 visual cuts/);
    }
    const counts = JSON.parse((await rpc({control: "counts"})).body);
    assert.equal(counts.contexts, 3); assert.equal(counts.jobs, 3);
    assert.equal(counts.runs, 0); assert.equal(counts.money, 0); assert.equal(postCount(p), 6);
  } else if (scenario === "legacy_minimum") {
    const stored = {identity:"owner/default", version:1, form:{minimum:"30"}, timing:{}, pending:null,
      selected:{job:"", plan:"", run:"", timing:""}};
    const storage = new Map([["cutline.director-ui.v1:owner/default", JSON.stringify(stored)]]);
    const p = page(storage); await ready(p);
    assert.equal(p.n("minimum-mode").value, "on");
    assert.equal(p.n("minimum").value, "30");
    assert.equal(p.n("minimum").disabled, false);
    assert.equal(postCount(p), 0);
    p.n("minimum-mode").value = "off"; p.n("minimum-mode").dispatch("change");
    const q = page(storage); await ready(q);
    assert.equal(q.n("minimum-mode").value, "off");
    assert.equal(q.n("minimum").value, "30");
    assert.equal(q.n("minimum").disabled, true);
    assert.equal(postCount(q), 0);
  } else if (scenario === "native_duration_exact_retry") {
    const config = JSON.parse((await rpc({control:"nativeDuration"})).body);
    const storage = new Map(), options = {durationEpoch:config.epoch}, p = page(storage,options);
    const prefix = "/api/v3/director/";
    const writes = (page, action) => posts(page).filter(r => r.path === prefix + action);
    await ready(p); fill(p,fixture);
    p.n("no-preferred-length").checked = true; p.n("no-preferred-length").dispatch("change");
    p.n("duration-proposal-check").click();
    await until(() => !p.n("duration-freeze").disabled,"checked optional-duration draft");
    p.dropBeforePath = prefix + "draft-freeze";
    p.n("duration-freeze").click();
    await until(() => !p.n("duration-retry").disabled,"same-page exact retry");
    assert.equal(writes(p,"draft-freeze").length,1);
    const originalFreeze = writes(p,"draft-freeze")[0];
    // A reloaded page has the lookup metadata but no retryable original bytes.
    const gone = page(new Map(storage),options); await ready(gone);
    assert.ok(gone.n("duration-retry").disabled && gone.n("duration-retry").hidden);
    gone.n("duration-receipt").click();
    await until(() => /no longer has the original request bytes/.test(gone.n("duration-actions-status").textContent),"missing receipt stays unresolved");
    assert.equal(writes(gone,"draft-freeze").length,0);
    assert.equal(gone.n("duration-new-draft").disabled,true);
    p.n("duration-receipt").click();
    await until(() => !p.n("duration-retry").disabled,"404 did not clear original pointer");
    assert.equal(p.n("duration-new-draft").disabled,true);
    assert.equal(writes(p,"draft-freeze").length,1);
    const brief = p.n("brief"), originalBrief = brief.value;
    brief.value += " Edited locally"; brief.dispatch("input");
    assert.ok(p.n("duration-retry").disabled);
    brief.value = originalBrief; brief.dispatch("input");
    p.n("duration-proposal-check").click();
    await until(() => !p.n("duration-retry").disabled,"identical original draft checked again");
    p.n("duration-retry").click();
    await until(() => !p.n("duration-adopt").disabled,"same-ID Freeze saved");
    assert.equal(writes(p,"draft-freeze").length,2);
    assert.deepEqual(writes(p,"draft-freeze")[1], originalFreeze);

    // The next request really commits; deliberately withhold its returned 201.
    p.loseNextWrite = true; p.losePath = prefix + "duration-adoption";
    p.inspectDroppedWrite = e => e.status;
    p.n("duration-adopt").click();
    await until(() => !p.n("duration-retry").disabled && p.droppedWriteEvidence === 201,"genuinely committed adoption with withheld response");
    const originalAdoption = writes(p,"duration-adoption")[0];
    p.n("duration-retry").click();
    await until(() => /Saved duration:/.test(p.n("duration-actions-status").textContent),"same-ID adoption replay verified");
    assert.equal(writes(p,"duration-adoption").length,2);
    assert.deepEqual(writes(p,"duration-adoption")[1], originalAdoption);
    assert.ok(p.n("duration-retry").disabled && p.n("duration-retry").hidden);

    const restarted = page(new Map(storage),options); await ready(restarted);
    const writesBefore = writes(restarted,"duration-adoption").length;
    restarted.n("duration-receipt").click();
    await until(() => /Previous saved duration:/.test(restarted.n("duration-actions-status").textContent),"same stored receipt after reinitialization");
    assert.equal(writes(restarted,"duration-adoption").length,writesBefore);
  } else if (scenario === "duration_proposal_current_and_reload") {
    const storage = new Map(), first = page(storage);
    await ready(first); fill(first, fixture);
    assert.equal(first.n("duration-proposal-panel").hidden, false);
    first.n("no-preferred-length").checked = true;
    first.n("no-preferred-length").dispatch("change");
    assert.equal(first.n("import-save").disabled, true);
    const p = page(storage);
    await ready(p);
    assert.equal(p.n("no-preferred-length").checked, true);
    assert.equal(p.n("import-save").disabled, true);
    p.n("import-form").dispatch("submit");
    assert.equal(postCount(p), 0);
    const response = p.n("response"), savedResponse = response.value;
    const oversized = savedResponse + 'अ"'.repeat(55000);
    assert.ok(oversized.length < 262144);
    assert.ok(new TextEncoder().encode(JSON.stringify(oversized)).length > 262144);
    const beforeSizeError = [p.n("brief").value, p.n("sources").value, p.pending()];
    p.n("duration-proposal-check").focus();
    response.value = oversized;
    p.n("duration-proposal-check").click();
    assert.match(p.n("duration-proposal-status").textContent,
      /too large to preview.*Shorten the brief, saved response or source excerpts.*Nothing was sent/);
    assert.equal(response.value, oversized);
    assert.deepEqual([p.n("brief").value, p.n("sources").value, p.pending()], beforeSizeError);
    assert.equal(p.doc.activeElement, p.n("duration-proposal-check"));
    assert.equal(postCount(p), 0);
    response.value = savedResponse;
    for (const mutate of [x => { x.preview_digest = [x.preview_digest]; },
        x => { x.scope = {...x.scope, extra: true}; }]) {
      p.mutateNextProposal = mutate; p.n("duration-proposal-check").click();
      await until(() => /could not be checked/.test(p.n("duration-proposal-status").textContent), "forged typed proposal refused");
      assert.doesNotMatch(p.n("duration-proposal-status").textContent, /plan proposes/);
    }
    // A finishes after B despite having been aborted while hidden. Its
    // mutated length is valid in shape/range, so only freshness can reject it.
    p.delayNextProposal = true;
    p.mutateNextProposal = x => { x.proposed_preferred_frames = 451; };
    p.n("duration-proposal-check").click();
    await until(() => p.releases.length === 1, "old proposal reaches the server");
    p.doc.visibilityState = "hidden";
    p.docListeners.get("visibilitychange")();
    assert.equal(p.n("duration-proposal-status").textContent, "");
    assert.equal(p.n("duration-proposal-check").disabled, true);
    p.doc.visibilityState = "visible";
    p.docListeners.get("visibilitychange")();
    await ready(p);
    p.n("duration-proposal-check").click();
    await until(() => /plan proposes/.test(p.n("duration-proposal-status").textContent), "new valid proposal visible");
    const current = p.n("duration-proposal-status").textContent;
    p.releases.shift()(); await tick(); await tick();
    assert.equal(p.n("duration-proposal-status").textContent, current);
    assert.doesNotMatch(current, /451 frames/);
    assert.equal(p.pending(), null);
    assert.equal(postCount(p), 4);
    assert.ok(posts(p).every(r => r.path === "/api/v3/director/duration-proposal"
      && JSON.parse(r.body).duration_intent.preferred_frames === null));
    p.n("no-preferred-length").checked = false;
    p.n("no-preferred-length").dispatch("change");
    assert.equal(p.n("import-save").disabled, false);
    assert.equal(postCount(p), 4);

    const foreign = page();
    await ready(foreign); fill(foreign, fixture);
    foreign.n("no-preferred-length").checked = true;
    foreign.n("no-preferred-length").dispatch("change");
    foreign.mutateNextProposal = x => { x.scope.workspace_id = "elsewhere"; };
    foreign.n("duration-proposal-check").click();
    await until(() => /account or workspace changed/.test(foreign.n("status").textContent), "foreign body under valid header refused");
    assert.equal(foreign.n("duration-proposal-status").textContent, "");
    assert.equal(postCount(foreign), 1);
  } else if (scenario === "preflight_default_legacy_copy") {
    const p = page(); await ready(p);
    fill(p, fixture); p.n("modes").value = JSON.stringify(["reference_to_video"]);
    p.n("import-form").dispatch("submit"); await settled(p);
    assert.match(p.n("issues").textContent, /UNSUPPORTED_REQUIREMENT/);
    assert.match(p.n("profile-help").textContent, /720 × 1280 portrait plan using synthetic local media/);
    assert.match(p.n("state").textContent, /Paid generation estimateUnavailable for this offline draft; no spending authorization/);
    assert.doesNotMatch(p.n("state").textContent, /Authorized paid exposure/);
    assert.equal(p.n("edit-constraint").hidden, true);
    assert.equal(postCount(p), 2);
  } else if (["preflight_future_held_state", "preflight_wrong_conditioning_path"].includes(scenario)) {
    const p = page(); await ready(p);
    fill(p, fixture);
    if (scenario === "preflight_future_held_state") p.n("modes").value = JSON.stringify(["reference_to_video"]);
    p.n("import-form").dispatch("submit"); await settled(p);
    assert.match(p.n("state").textContent, /Authorized paid exposureNo paid spending authorized/);
    assert.equal(p.n("edit-constraint").hidden, true);
    p.n("edit-constraint-focus").click();
    assert.notEqual(p.doc.activeElement, p.n("response"));
    assert.notEqual(p.doc.activeElement, p.n("modes"));
    assert.equal(postCount(p), 2);
  } else if (["preflight_absent", "preflight_authority_conflict", "preflight_future", "preflight_false_profile",
      "preflight_numeric_claim", "preflight_same_shape_other_profile", "preflight_extra_state"].includes(scenario)) {
    const p = page(); await ready(p);
    fill(p, fixture); p.n("modes").value = JSON.stringify(["reference_to_video"]);
    p.n("import-form").dispatch("submit"); await settled(p);
    assert.match(p.n("state").textContent, /invalid_request/);
    assert.match(p.n("issues").textContent, /UNSUPPORTED_REQUIREMENT/);
    assert.match(p.n("profile-help").textContent, /hasn’t been verified/);
    assert.match(p.n("state").textContent, /Paid generation estimateNot verified/);
    assert.match(p.n("state").textContent, /Authorized paid exposureNot verified/);
    assert.ok(!p.n("state").textContent.includes("$0.00"));
    assert.equal(p.n("edit-constraint").hidden, true);
    p.n("edit-constraint-focus").click();
    assert.notEqual(p.doc.activeElement, p.n("modes"));
    assert.equal(postCount(p), 2);
  } else if (scenario === "scoped_preflight_focus") {
    const p = page(); await ready(p);
    assert.match(p.n("profile-help").textContent, /720 × 1280 portrait plan using synthetic local media/);
    fill(p, fixture); p.n("modes").value = JSON.stringify(["reference_to_video"]);
    const modes = p.n("modes").value, brief = p.n("brief").value, savedResponse = p.n("response").value;
    p.n("import-form").dispatch("submit"); await settled(p);
    assert.match(p.n("state").textContent, /invalid_request/);
    assert.match(p.n("issues").textContent, /UNSUPPORTED_REQUIREMENT/);
    assert.match(p.n("state").textContent, /Authorized paid exposureNo paid spending authorized/);
    assert.equal(p.n("edit-constraint").hidden, false);
    p.n("edit-constraint-focus").click();
    assert.equal(p.doc.activeElement, p.n("modes"));
    assert.equal(p.n("source-options").open, true);
    assert.equal(p.n("modes").value, modes);
    assert.equal(p.n("brief").value, brief);
    assert.equal(p.n("response").value, savedResponse);
    assert.equal(postCount(p), 2);
    assert.equal(p.n("prepare").disabled, true);
    assert.equal(p.n("admit").disabled, true);
    // Start a distinct explicit import, lose the context ACK, and try the old
    // affordance. The view may still have a hold; the retained command wins.
    p.loseNextWrite = true;
    p.n("import-form").dispatch("submit");
    await until(() => !p.n("error").hidden && !!p.pending(), "held review’s new pending import");
    const pending = p.pending(), before = postCount(p);
    assert.equal(p.n("edit-constraint").hidden, true);
    p.n("edit-constraint-focus").click();
    assert.deepEqual(p.pending(), pending);
    assert.equal(postCount(p), before);
  } else if (scenario === "known_video_over_budget") {
    const p = page(); await ready(p);
    const baseline = JSON.parse((await rpc({control:"counts"})).body);
    fill(p, fixture);
    p.n("quote-cap").value = "0.01"; p.n("quote-cap").dispatch("change");
    const brief = p.n("brief").value, raw = p.n("response").value;
    p.n("import-form").dispatch("submit"); await settled(p);
    assert.deepEqual(posts(p).map(x=>x.path), ["/api/v3/director/contexts","/api/v3/director/jobs"]);
    const input = JSON.parse(posts(p)[1].body);
    assert.equal(input.quote_ceiling_cents, 1);
    assert.equal(input.brief.brief, brief); assert.equal(input.responses[0], raw);
    assert.match(p.n("state").textContent, /Saved staterejected/);
    assert.match(p.n("state").textContent, /\$0\.01 USD · not spending approval/);
    assert.match(p.n("state").textContent, /Paid generation estimateUnavailable/);
    assert.match(p.n("state").textContent, /Authorized paid exposureNo paid spending authorized/);
    assert.ok(p.n("issues").children.some(row => row.textContent.includes("ESTIMATE_EXCEEDS_BUDGET")
      && row.textContent.includes("known video-output estimate alone exceeds the caller's ceiling")));
    assert.match(p.n("edit-constraint-help").textContent, /not a complete quote or spending approval/);
    assert.equal(p.n("shots").children.length, 0);
    assert.equal(p.n("edit-constraint").hidden, false);
    p.n("edit-constraint-focus").click();
    assert.equal(p.doc.activeElement, p.n("quote-cap"));
    assert.equal(p.n("quote-cap").value, "0.01");
    assert.equal(p.n("response").value, raw); assert.equal(p.n("brief").value, brief);
    p.n("local-confirm").checked = true; p.n("local-confirm").dispatch("change");
    p.n("prepare").click(); p.n("admit").click(); await tick();
    assert.equal(p.n("prepare").disabled, true); assert.equal(p.n("admit").disabled, true);
    assert.equal(postCount(p), 2);
    p.n("quote-cap").value = "2.00"; p.n("quote-cap").dispatch("change");
    p.n("refresh").click(); await ready(p);
    assert.equal(postCount(p), 2); assert.equal(p.pending(), null);
    assert.equal(p.n("quote-cap").value, "2.00"); assert.equal(p.n("response").value, raw);
    assert.match(p.n("state").textContent, /\$0\.01 USD · not spending approval/);
    assert.match(p.n("state").textContent, /Saved staterejected/);
    const counts = JSON.parse((await rpc({control:"counts"})).body);
    assert.deepEqual(counts, {...baseline, contexts:baseline.contexts+1, jobs:baseline.jobs+1});
  } else if (["unsupported_capability", "absent_manifest_target"].includes(scenario)) {
    const p = page(); await ready(p);
    const manifest = fixture.candidate.manifest;
    if (scenario === "unsupported_capability") manifest.shots[0].generation.capability_id = "unsupported-fixture";
    else delete manifest.duration_policy.target_frames;
    fill(p, fixture);
    const originalResponse = p.n("response").value, originalBrief = p.n("brief").value;
    p.n("import-form").dispatch("submit"); await settled(p);
    assert.match(p.n("state").textContent, /rejected/);
    const expected = scenario === "unsupported_capability" ? "UNKNOWN_CAPABILITY" : "MISSING_FIELD";
    const path = scenario === "unsupported_capability" ? "$.shots[0].generation.capability_id" : "$.duration_policy.target_frames";
    assert.ok(p.n("issues").children.some(row => row.textContent.includes(expected) && row.textContent.includes(path)),
      p.n("issues").textContent);
    assert.equal(p.n("brief").value, originalBrief);
    assert.equal(p.n("response").value, originalResponse);
    assert.equal(JSON.parse(posts(p).at(-1).body).responses[0], originalResponse);
    assert.equal(p.n("shots").children.length, 0);
    assert.equal(p.n("edit-constraint").hidden, false);
    p.n("edit-constraint-focus").click();
    assert.equal(p.doc.activeElement, p.n("response"));
    assert.equal(postCount(p), 2);
    p.n("local-confirm").checked = true; p.n("local-confirm").dispatch("change");
    assert.equal(p.n("prepare").disabled, true);
    assert.equal(p.n("admit").disabled, true);
    assert.equal(postCount(p), 2);
    assert.equal(p.pending(), null);
    const counts = JSON.parse((await rpc({control: "counts"})).body);
    assert.equal(counts.jobs, 1); assert.equal(counts.plans, 0); assert.equal(counts.runs, 0); assert.equal(counts.money, 0);
  } else if (scenario === "rollback_context") {
    const counts = async () => JSON.parse((await rpc({control: "counts"})).body);
    const storage = new Map(), p = page(storage);
    await ready(p); fill(p, fixture);
    const before = await counts(), contextPath = "/api/v3/director/contexts", jobPath = "/api/v3/director/jobs";
    await rpc({control: "rollback_next_context"});
    p.n("import-form").dispatch("submit");
    await until(() => !!p.pending() && !p.n("error").hidden, "precommit context refusal retains exact pending input");
    const pending = p.pending();
    assert.equal(pending.kind, "context");
    assert.deepEqual(posts(p).map(x => x.path), [contextPath]);
    assert.equal(posts(p)[0].body, pending.body);
    assert.equal(p.n("revise").hidden, true);
    assert.equal(p.n("import-save").disabled, true);
    assert.match(p.n("error").textContent, /Could not confirm whether this save finished/);
    assert.deepEqual(await counts(), before);
    p.n("brief").value = "Edited during context rollback.";
    p.n("brief").dispatch("input");
    assert.deepEqual(p.pending(), pending);
    p.windowListeners.get("pagehide")();

    const q = page(storage);
    await ready(q);
    q.n("refresh").click();
    await ready(q);
    assert.equal(postCount(q), 0);
    assert.equal(q.n("brief").value, "Edited during context rollback.");
    assert.deepEqual(q.pending(), pending);
    assert.equal(q.n("revise").hidden, true);

    let committedContext;
    q.inspectDeliveredPath = contextPath;
    q.inspectDeliveredWrite = response => { committedContext = response; };
    q.n("retry").click();
    await settled(q);
    assert.deepEqual(posts(q).map(x => x.path), [contextPath, jobPath]);
    assert.equal(posts(q)[0].body, pending.body);
    assert.equal(committedContext?.status, 201);
    const context = JSON.parse(committedContext.body);
    assert.equal(context.replayed, false);
    assert.equal(context.input.request_id, JSON.parse(pending.body).request_id);
    assert.equal(context.source_status, "supplied_unverified");
    assert.equal(posts(q)[1].body, JSON.stringify({api_version: "cutline.api.v3", ...pending.continuation,
      source_context_revision_id: context.revision_id}));
    assert.deepEqual(await counts(), {...before, contexts: before.contexts + 1, jobs: before.jobs + 1});
  } else if (["lost_context", "lost_job", "lost_context_floor_off", "lost_job_floor_off"].includes(scenario)) {
    const storage = new Map(), p = page(storage); await ready(p); fill(p, fixture);
    const floorWasOff = scenario.endsWith("_floor_off");
    const oldPolicy = {...fixture.brief.duration_policy, minimum_frames: floorWasOff ? null : 450};
    fixture.brief.duration_policy = {...oldPolicy}; fixture.candidate.manifest.duration_policy = {...oldPolicy};
    fill(p, fixture); p.n("quote-cap").value = "6.03";
    p.loseNextWrite = true; p.losePath = scenario.startsWith("lost_context") ? "/api/v3/director/contexts" : "/api/v3/director/jobs";
    p.n("import-form").dispatch("submit"); await until(() => !p.n("error").hidden && !!p.pending(), "lost import acknowledgement retained");
    const pending = p.pending(), originalBody = pending.body, savedStage = pending.kind;
    assert.equal(p.doc.activeElement, p.n("error"));
    assert.match(p.n("error").textContent, /Could not confirm whether this save finished.*Refresh saved state.*Retry the same save/);
    assert.doesNotMatch(p.n("error").textContent, /Software fixture|withheld the write response/);
    assert.match(p.n("pending-note").textContent, /This save is unconfirmed.*original request and inputs/);
    assert.equal(p.n("revise").hidden, true);
    p.n("minimum-mode").value = floorWasOff ? "on" : "off"; p.n("minimum-mode").dispatch("change");
    p.n("minimum").value = "25"; p.n("minimum").dispatch("change");
    p.n("target").value = "40"; p.n("target").dispatch("change");
    p.n("maximum").value = "50"; p.n("maximum").dispatch("change");
    p.n("quote-cap").value = "2.00";
    p.n("brief").value = "Edited after the original request was sent."; p.n("brief").dispatch("input");
    assert.equal(p.pending().body, originalBody);
    assert.equal(p.n("import-save").disabled, true);
    p.windowListeners.get("pagehide")();
    {
      await rpc({control: "switch_real_workspace"});
      const foreign = page(storage);
      await until(() => /account or workspace changed/i.test(foreign.n("status").textContent), "real alternate workspace halts stale tab");
      foreign.n("retry").click();
      assert.equal(postCount(foreign), 0);
      assert.equal(foreign.n("index").hidden, true);
      assert.equal(foreign.n("detail").hidden, true);
      assert.deepEqual(foreign.pending(), pending);
      await rpc({control: "restore_real_workspace"});
    }
    const q = page(storage); await ready(q); assert.equal(postCount(q), 0);
    assert.equal(q.n("brief").value, "Edited after the original request was sent.");
    q.n("refresh").click(); await ready(q); assert.equal(postCount(q), 0);
    assert.equal(q.pending().kind, savedStage); assert.equal(q.pending().body, originalBody);
    q.n("retry").click(); await settled(q);
    assert.equal(posts(q)[0].body, originalBody);
    const originalJob = JSON.parse(posts(q).at(-1).body);
    assert.equal(originalJob.brief.brief, fixture.brief.brief);
    assert.deepEqual(originalJob.brief.duration_policy, oldPolicy);
    assert.equal(originalJob.quote_ceiling_cents, 603);
    assert.match(q.n("state").textContent, /\$6\.03 USD · not spending approval/);
    assert.equal(q.n("minimum-mode").value, floorWasOff ? "on" : "off");
    assert.equal(q.n("minimum").value, "25");
    assert.equal(q.n("target").value, "40");
    assert.equal(q.n("maximum").value, "50");
    assert.equal(q.n("quote-cap").value, "2.00");
    const counts = JSON.parse((await rpc({control: "counts"})).body);
    assert.equal(counts.contexts, 1); assert.equal(counts.jobs, 1); assert.equal(counts.runs, 0);
    assert.match(q.n("brief-view").textContent, /Explain a prism/);
  } else if (scenario === "lost_preview_admission") {
    const storage = new Map(), p = page(storage); await ready(p); await imported(p, fixture);
    p.n("local-confirm").checked = true; p.n("local-confirm").dispatch("change");
    p.loseNextWrite = true; p.n("prepare").click(); await until(() => !p.n("error").hidden && !!p.pending(), "lost preview acknowledgement");
    const preview = p.pending().body, job = p.pending().job;
    p.windowListeners.get("pagehide")(); const q = page(storage, {job}); await ready(q); assert.equal(postCount(q), 0);
    q.n("retry").click(); await settled(q); assert.equal(posts(q)[0].body, preview);
    assert.equal(q.n("admit").disabled, true, "confirmation is not auto-restored on a new page");
    q.n("local-confirm").checked = true; q.n("local-confirm").dispatch("change");
    const selectedPlan = JSON.parse([...storage.values()][0]).selected.plan;
    q.losePath = "/api/v3/director/execution-plans/" + selectedPlan + "/admit";
    q.inspectDroppedWrite = (response, message) => {
      const receipt = JSON.parse(response.body);
      const request = JSON.parse(message.body);
      return message.method === "POST" && message.path === q.losePath && request.confirmed_offline === true
        && request.api_version === "cutline.api.v3" && message.headers["X-Cutline-Workspace"] === "default"
        && message.headers["X-Cutline-Review-Scope"] === "owner/default"
        && response.status === 201 && response.headers["X-Cutline-Workspace"] === "default"
        && response.headers["X-Cutline-Review-Scope"] === "owner/default" && receipt.api_version === "cutline.api.v3"
        && receipt.plan_id === selectedPlan && receipt.replayed === false && receipt.source_reviewed === false
        && receipt.provider_dispatch_authorized === false && receipt.production_qualified === false
        && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(receipt.id || "")
        ? {run: receipt.id, plan: selectedPlan, requestID: request.request_id} : null;
    };
    q.loseNextWrite = true; q.n("admit").click();
    await until(() => q.n("error").textContent.includes("Could not confirm whether this save finished") &&
      !q.n("retry").disabled, "initial admission committed with its response withheld");
    const admission = q.pending().body, plan = q.pending().plan;
    const requestID = JSON.parse(admission).request_id, confirmed = q.droppedWriteEvidence;
    assert.ok(confirmed && confirmed.plan === plan && confirmed.requestID === requestID,
      "must observe a genuine 201 non-authorizing offline run receipt before withholding it");
    assert.equal(q.pending().rejected, undefined); assert.equal(q.n("revise").hidden, true);
    const admitted = JSON.parse((await rpc({control: "counts"})).body);
    assert.equal(admitted.runs, 1); assert.equal(admitted.admissions, 1); assert.equal(admitted.money, 0);

    // These two storage-only diagnostics are synthetic corrupt/old metadata on
    // a genuinely committed pending command, not prior backend refusals.
    const [storageKey, committedRaw] = [...storage.entries()][0];
    const diagnosis = "Fixture-only prior diagnostic, not a real reply";
    const archived = {request_id: requestID, kind: "admit", diagnosis};
    for (const copiedMarker of [false, true]) {
      const copied = JSON.parse(committedRaw);
      copied.pending.rejected = diagnosis;
      if (copiedMarker) copied.pending.rejectionAuthority = {version: 1, kind: "admit", request_id: requestID};
      const older = new Map([[storageKey, JSON.stringify(copied)]]);
      const oldTab = page(older, {job, plan});
      assert.equal(oldTab.n("revise").hidden, true);
      await ready(oldTab);
      assert.equal(postCount(oldTab), 0); assert.match(oldTab.n("run-state").textContent, /queued/);
      assert.ok(oldTab.requests.some(row => row.method === "GET" && row.path === "/api/v3/runs/" + confirmed.run));
      assert.equal(oldTab.n("revise").hidden, true); assert.equal(oldTab.n("revise").disabled, true);
      assert.equal(oldTab.pending().body, admission);
      assert.equal(oldTab.pending().rejected, undefined); assert.equal(oldTab.pending().rejectionAuthority, undefined);
      assert.deepEqual(JSON.parse(older.get(storageKey)).lastRetriedRejection, archived);
    }
    q.windowListeners.get("pagehide")(); const r = page(storage, {job, plan}); await ready(r);
    assert.equal(postCount(r), 0); assert.match(r.n("run-state").textContent, /queued/);
    assert.equal(r.n("revise").hidden, true); assert.equal(r.pending().rejected, undefined);
    r.n("refresh").click(); await ready(r);
    assert.equal(postCount(r), 0); assert.equal(r.n("revise").hidden, true); assert.equal(r.pending().body, admission);
    assert.equal(r.n("admit").disabled, true); r.n("retry").click(); await settled(r);
    assert.equal(posts(r)[0].body, admission);
    assert.ok(r.requests.some(row => row.method === "GET" && row.path === "/api/v3/runs/" + confirmed.run));
    assert.ok(JSON.parse(storage.get(storageKey)).selected.run === confirmed.run,
      "explicit replay must retain the confirmed run");
    assert.equal(JSON.parse(storage.get(storageKey)).lastRetriedRejection, undefined);
    const counts = JSON.parse((await rpc({control: "counts"})).body);
    assert.equal(counts.plans, 1); assert.equal(counts.admissions, 1); assert.equal(counts.runs, 1); assert.equal(counts.money, 0);
  } else if (["lost_admission_floor_on_scope","lost_admission_floor_off_scope"].includes(scenario)) {
    const storage = new Map(), p = page(storage);
    await ready(p);
    const floorOn = scenario === "lost_admission_floor_on_scope";
    const editedMode = floorOn ? "off" : "on";
    const editedBrief = "Edited form while the original admission is pending.";
    const originalPolicy = {...fixture.brief.duration_policy, minimum_frames: floorOn ? 450 : null};
    fixture.brief.duration_policy = {...originalPolicy};
    fixture.candidate.manifest.duration_policy = {...originalPolicy};
    await imported(p, fixture);
    await prepared(p);
    const [storageKey, preparedRaw] = [...storage.entries()][0];
    const {job, plan} = JSON.parse(preparedRaw).selected;
    const headers = {"X-Cutline-Workspace": "default", "X-Cutline-Review-Scope": "owner/default"};
    const route = "/api/v3/director/execution-plans/" + plan + "/admit";
    p.losePath = route;
    p.inspectDroppedWrite = (response, message) => {
      const receipt = JSON.parse(response.body), request = JSON.parse(message.body);
      assert.equal(message.method, "POST"); assert.equal(message.path, route);
      assert.equal(request.confirmed_offline, true); assert.equal(request.api_version, "cutline.api.v3");
      for (const [name, value] of Object.entries(headers)) {
        assert.equal(message.headers[name], value); assert.equal(response.headers[name], value);
      }
      assert.equal(response.status, 201); assert.equal(receipt.api_version, "cutline.api.v3");
      assert.equal(receipt.plan_id, plan); assert.equal(receipt.replayed, false);
      assert.equal(receipt.provider_dispatch_authorized, false); assert.equal(receipt.production_qualified, false);
      assert.match(receipt.id, /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/);
      return {run: receipt.id, request: request.request_id, receipt};
    };
    p.loseNextWrite = true; p.n("admit").click();
    await until(() => !!p.pending() && !p.n("retry").disabled
      && p.n("error").textContent.includes("Could not confirm whether this save finished"), "committed admission response withheld");
    const original = p.pending().body, confirmed = p.droppedWriteEvidence;
    assert.ok(confirmed, "the withheld result must be a genuine 201, not a transport-shaped refusal");
    assert.equal(p.pending().kind, "admit");
    assert.equal(p.pending().plan, plan);
    assert.equal(JSON.parse(original).request_id, confirmed.request);
    assert.equal(posts(p).at(-1).body, original);
    const lineagePath = "/api/v3/runs/" + confirmed.run + "/director-lineage";
    async function get(path, status = 200) {
      const result = await rpc({path, method:"GET", headers});
      assert.equal(result.status, status);
      if (status === 200) for (const [name, value] of Object.entries(headers)) assert.equal(result.headers[name], value);
      return JSON.parse(result.body);
    }
    const committed = await get(lineagePath);
    const saved = await get("/api/v3/director/jobs/" + job + "/evidence");
    assert.equal(committed.run_id, confirmed.run); assert.equal(committed.plan_id, plan);
    assert.equal(committed.job_id, job); assert.equal(committed.admission.request_id, confirmed.request);
    assert.equal(committed.admission.state, "queued");
    assert.equal(committed.provider_dispatch_authorized, false);
    assert.deepEqual(saved.request.input.brief.duration_policy, originalPolicy);
    const counts = JSON.parse((await rpc({control: "counts"})).body);
    assert.equal(counts.runs, 1); assert.equal(counts.admissions, 1); assert.equal(counts.plans, 1); assert.equal(counts.money, 0);

    p.n("minimum-mode").value = editedMode; p.n("minimum-mode").dispatch("change");
    p.n("minimum").value = "25"; p.n("minimum").dispatch("change");
    p.n("target").value = "40"; p.n("target").dispatch("change");
    p.n("maximum").value = "50"; p.n("maximum").dispatch("change");
    p.n("quote-cap").value = "2.00"; p.n("quote-cap").dispatch("change");
    p.n("brief").value = editedBrief;
    p.n("brief").dispatch("input");
    assert.equal(p.pending().body, original);
    assert.equal(p.n("import-save").disabled, true);
    p.windowListeners.get("pagehide")();
    const raw = storage.get(storageKey);
    await rpc({control: "switch_real_workspace"});
    const wrong = page(storage, {job, plan});
    await until(() => /account or workspace changed/i.test(wrong.n("status").textContent), "real alternate workspace refuses original admission review");
    const refusal = await get(lineagePath, 409);
    assert.equal(refusal.code, "WORKSPACE_CHANGED");
    wrong.n("retry").click(); await tick();
    assert.equal(postCount(wrong), 0);
    assert.equal(wrong.n("index").hidden, true); assert.equal(wrong.n("detail").hidden, true);
    assert.equal(wrong.pending().body, original);
    assert.equal(storage.get(storageKey), raw);

    await rpc({control: "restore_real_workspace"});
    await rpc({control: "disable_feature"});
    const disabled = page(storage, {job, plan});
    await until(() => !disabled.n("error").hidden, "disabled Director holds the original admitted request");
    assert.equal(postCount(disabled), 0);
    assert.equal(disabled.pending().body, original);
    let declined;
    disabled.inspectDeliveredPath = route;
    disabled.inspectDeliveredWrite = response => { declined = response; };
    disabled.n("retry").click();
    await until(() => declined && !disabled.n("retry").disabled, "disabled feature refuses the exact explicit retry");
    assert.equal(declined.status, 404);
    assert.equal(JSON.parse(declined.body).code, "DIRECTOR_DISABLED");
    assert.deepEqual(posts(disabled).map(({path,body})=>({path,body})), [{path:route,body:original}]);
    assert.equal(disabled.pending().body, original);
    assert.equal(disabled.n("revise").hidden, true); assert.equal(disabled.n("admit").disabled, true);
    assert.deepEqual(JSON.parse((await rpc({control:"counts"})).body), counts);
    disabled.windowListeners.get("pagehide")();
    await rpc({control: "enable_feature"});
    const q = page(storage, {job, plan}); await ready(q);
    assert.equal(postCount(q), 0);
    assert.match(q.n("run-state").textContent, /queued/);
    assert.equal(q.n("minimum-mode").value, editedMode); assert.equal(q.n("minimum").value, "25");
    assert.equal(q.n("target").value, "40"); assert.equal(q.n("maximum").value, "50");
    assert.equal(q.n("quote-cap").value, "2.00");
    assert.equal(q.n("brief").value, editedBrief);
    assert.equal(q.pending().body, original);
    q.n("refresh").click(); await ready(q);
    assert.equal(postCount(q), 0); assert.equal(q.n("admit").disabled, true);
    let replay;
    q.inspectDeliveredPath = route;
    q.inspectDeliveredWrite = response => { replay = response; };
    q.n("retry").click(); await settled(q);
    assert.ok(replay, "the explicit Retry must receive a genuine replay receipt");
    assert.equal(replay.status, 200);
    for (const [name, value] of Object.entries(headers)) assert.equal(replay.headers[name], value);
    assert.deepEqual(JSON.parse(replay.body), {...confirmed.receipt, replayed:true});
    assert.deepEqual(posts(q).map(({path, body}) => ({path, body})), [{path:route, body:original}]);
    assert.equal(JSON.parse(storage.get(storageKey)).selected.run, confirmed.run);
    const afterLineage = await get(lineagePath);
    assert.equal(afterLineage.run_id, confirmed.run); assert.equal(afterLineage.plan_sha256, committed.plan_sha256);
    assert.equal(afterLineage.admission.admission_sha256, committed.admission.admission_sha256);
    const afterJob = await get("/api/v3/director/jobs/" + job + "/evidence");
    assert.equal(afterJob.request_digest, saved.request_digest);
    assert.deepEqual(afterJob.request.input.brief.duration_policy, originalPolicy);
    assert.deepEqual(JSON.parse((await rpc({control: "counts"})).body), counts);

  } else if (scenario === "disabled_pending") {
    const storage = new Map(), p = page(storage); await ready(p); fill(p, fixture);
    p.loseNextWrite = true; p.n("import-form").dispatch("submit"); await until(() => !!p.pending() && !p.n("error").hidden, "unfinished import");
    const original = p.pending().body; p.windowListeners.get("pagehide")();
    await rpc({control: "disable_feature"}); const q = page(storage);
    await until(() => !q.n("error").hidden, "feature-disabled read");
    assert.equal(postCount(q), 0); assert.equal(q.pending().body, original);
    q.n("retry").click(); await until(() => !q.n("retry").disabled, "disabled explicit retry returned");
    assert.equal(q.pending().body, original); assert.equal(q.n("revise").hidden, true);
    await rpc({control: "enable_feature"}); q.n("refresh").click(); await ready(q);
    const before = postCount(q); q.n("refresh").click(); await ready(q); assert.equal(postCount(q), before);
    q.n("retry").click(); await settled(q); assert.equal(posts(q)[0].body, original); assert.equal(posts(q)[1].body, original);
  } else if (scenario === "storage_and_scope") {
    const broken = page(new Map(), {storageBroken: true}); await until(() => !broken.n("error").hidden, "storage failure detected");
    fill(broken, fixture); broken.n("import-form").dispatch("submit"); await tick(); assert.equal(postCount(broken), 0);
    const storage = new Map(), p = page(storage); await ready(p); await imported(p, fixture);
    p.delayNextRead = true; p.n("refresh").click(); await until(() => p.releases.length, "late original workspace read held");
    await rpc({control: "switch_account_header"}); p.windowListeners.get("focus")();
    await until(() => /account or workspace changed/.test(p.n("status").textContent), "scope mismatch halts page");
    p.releases.shift()(); await tick(); await tick();
    assert.equal(p.n("detail").hidden, true); assert.equal(p.n("index").hidden, true); assert.equal(p.n("import").hidden, true);
    assert.equal(p.n("import-save").disabled, true); assert.equal(postCount(p), 2); assert.equal(p.n("video").src, "");
    assert.equal(p.n("edit-constraint").hidden, true);
    assert.match(p.n("profile-help").textContent, /hasn’t been verified/);
    assert.match(p.n("state").textContent, /Authorized paid exposureNot verified/);
    const q = page(storage); await until(() => !q.n("error").hidden, "reloaded wrong scope refused"); assert.equal(postCount(q), 0);
  } else if (scenario === "safe_text_and_read_failure") {
    const p = page(); await ready(p); const original = fixture.brief.sources[0].text;
    fixture.brief.sources[0].text += ' <script>window.fixtureExecuted = true</script>';
    await imported(p, fixture);
    assert.ok(p.n("sources-view").textContent.includes("<script>"));
    assert.equal(p.n("sources-view").querySelectorAll("script").length, 0);
    const before = postCount(p); p.failNextRead = true; p.n("refresh").click(); await until(() => !p.n("error").hidden, "failed read locks editing");
    assert.equal(p.n("prepare").disabled, true); assert.equal(postCount(p), before);
    assert.ok(p.n("sources").value.includes(original));
    p.n("refresh").click(); await ready(p); assert.equal(postCount(p), before);
  } else if (scenario === "timing_edit_recovery") {
    const selected = JSON.parse((await rpc({control: "selection"})).body), storage = new Map();
    const p = page(storage, selected); await ready(p);
    assert.match(p.n("run-state").textContent, /hold/); assert.equal(p.n("timing").hidden, false);
    p.n("timing-read").click(); await until(() => !p.n("timing-form").hidden && !p.n("timing-fields").disabled, "actual source timings read");
    assert.match(p.n("timing-evidence").textContent, /samples/);
    const row = id => p.doc.getElementById(id);
    fixture.candidate.manifest.timeline.video.forEach((entry, i) => {
      row(`edit-${entry.id}-duration`).value = String(selected.lengths[i]);
      row(`edit-${entry.id}-reason`).value = "Preserve the authored cut while retaining the complete measured speech.";
    });
    for (const entry of fixture.candidate.manifest.timeline.audio) if (fixture.candidate.manifest.audio.find(a => a.id === entry.audio_id).kind === "silence")
      row(`edit-${entry.id}-reason`).value = "Retain the original deliberately silent final observation.";
    p.n("timing-reason").value = "Use the explicit two-shot edit from this software fixture, with original source footage and whole speech.";
    p.n("timing-form").dispatch("input");
    p.loseNextWrite = true; p.n("timing-form").dispatch("submit");
    await until(() => !!p.pending() && !p.n("error").hidden, "lost timing proposal acknowledgement");
    const original = p.pending().body;
    p.n("timing-reason").value = "Changed after the original edit was submitted."; p.n("timing-form").dispatch("input");
    assert.equal(p.pending().body, original);
    p.windowListeners.get("pagehide")(); const q = page(storage, selected); await ready(q);
    assert.equal(postCount(q), 0); q.n("retry").click(); await settled(q);
    assert.equal(posts(q)[0].body, original); assert.match(q.n("timing-status").textContent, /559 frames/);
    q.n("local-confirm").checked = true; q.n("local-confirm").dispatch("change");
    assert.equal(q.n("edit-admit").disabled, false);
    q.loseNextWrite = true; q.n("edit-admit").click(); await until(() => !!q.pending() && !q.n("error").hidden, "lost measured child acknowledgement");
    const edit = q.pending().body; q.windowListeners.get("pagehide")();
    const r = page(storage, selected); await ready(r); assert.equal(postCount(r), 0);
    r.n("retry").click(); await settled(r); assert.equal(posts(r)[0].body, edit);
    assert.match(r.n("run-state").textContent, /measured_edit/); assert.match(r.n("run-state").textContent, /queued/);
    assert.match(r.n("state").textContent, /Unverified supplied material/);
    const counts = JSON.parse((await rpc({control: "counts"})).body);
    assert.equal(counts.runs, 2); assert.equal(counts.admissions, 1); assert.equal(counts.edits, 1); assert.equal(counts.money, 0);
  } else if (scenario === "rejected_admission") {
    const p = page(); await ready(p); await imported(p, fixture); await prepared(p);
    await rpc({control: "rollback_next_admission"}); p.n("admit").click();
    await until(() => !!p.pending()?.rejected && !p.n("error").hidden, "authoritative non-admission retained");
    const original = p.pending().body;
    assert.match(p.pending().rejected, /ADMISSION_NOT_COMMITTED/);
    assert.equal(p.doc.activeElement, p.n("error"));
    assert.match(p.n("error").textContent, /confirmed this request did not queue a run.*start a revised request/);
    assert.match(p.n("pending-note").textContent, /refused this request.*original rejection/);
    const visible = p.n("error").textContent + p.n("pending-note").textContent;
    assert.doesNotMatch(visible, /ADMISSION_NOT_COMMITTED|request_id|safe_to_start_new|owner\/default/);
    assert.ok(!visible.includes(JSON.parse(original).request_id));
    assert.equal(p.n("revise").hidden, false);
    const before = JSON.parse((await rpc({control: "counts"})).body);
    assert.equal(before.runs, 0); assert.equal(before.admissions, 0);
    const requestID = JSON.parse(original).request_id, job = p.pending().job, plan = p.pending().plan;
    const archived = {request_id: requestID, kind: "admit", diagnosis: p.pending().rejected};
    const [storageKey, legacyRaw] = [...p.storage.entries()][0];
    assert.equal(p.pending().rejectionAuthority, undefined);

    // Fail the retry's storage write after the clone's real scoped mount.
    const failedStorage = new Map(p.storage);
    const broken = page(failedStorage, {job, plan}); await ready(broken);
    const booted = [...failedStorage];
    assert.equal(broken.pending().body, original);
    assert.equal(JSON.parse(broken.pending().body).request_id, requestID);
    assert.equal(broken.pending().path, p.pending().path); assert.equal(broken.pending().kind, p.pending().kind);
    assert.equal(broken.pending().rejected, undefined); assert.equal(broken.pending().rejectionAuthority, undefined);
    assert.deepEqual(JSON.parse(failedStorage.get(storageKey)).lastRetriedRejection, archived);
    assert.equal(postCount(broken), 0); assert.equal(broken.n("revise").hidden, true);
    broken.storageBroken = true; broken.n("retry").click();
    await until(() => broken.n("error").textContent.includes("cannot retain"), "retry retention failure");
    assert.equal(postCount(broken), 0);
    assert.equal(broken.n("retry").disabled, true); assert.equal(broken.n("revise").hidden, true);
    assert.match(broken.n("error").textContent, /no further save will be sent/i);
    assert.deepEqual([...failedStorage], booted);
    assert.equal(p.storage.get(storageKey), legacyRaw);

    // Fail the initial scoped load's attempted retirement of a legacy slot
    // before a retry can be offered. This is distinct from the failed retry.
    const unwritable = new Map([[storageKey, legacyRaw]]);
    const migrationHold = page(unwritable, {job, plan, storageBroken: true});
    await until(() => migrationHold.n("error").textContent.includes("cannot retain"), "legacy retirement could not be retained");
    migrationHold.n("retry").click();
    assert.equal(postCount(migrationHold), 0); assert.equal(migrationHold.n("revise").hidden, true);
    assert.equal(migrationHold.n("retry").disabled, true); assert.equal(unwritable.get(storageKey), legacyRaw);

    // Clearing the injected rollback never erases terminal rejection. The
    // same ID receives a genuine refusal again; withhold that result at the UI.
    const postsBeforeRead = postCount(p);
    p.n("refresh").click();
    assert.equal(p.n("revise").hidden, true);
    await ready(p);
    assert.equal(postCount(p), postsBeforeRead);
    assert.equal(p.n("revise").hidden, true); assert.equal(p.pending().body, original);
    await rpc({control: "clear_admission_failure"});
    p.n("minimum-mode").value = "on"; p.n("minimum-mode").dispatch("change");
    p.n("minimum").value = "15"; p.n("minimum").dispatch("change");
    p.n("target").value = "35"; p.n("target").dispatch("change");
    assert.equal(p.pending().body, original);
    assert.equal(postCount(p), postsBeforeRead);  // Edits do not authorize a new submission.
    p.losePath = p.pending().path;
    p.inspectDroppedWrite = (response, message) => {
      const body = JSON.parse(response.body), detail = body.details?.[0];
      return message.method === "POST" && message.path === p.losePath && message.body === original
        && message.headers["X-Cutline-Workspace"] === "default" && message.headers["X-Cutline-Review-Scope"] === "owner/default"
        && response.status === 409 && body.code === "ADMISSION_NOT_COMMITTED"
        && body.details?.length === 1 && detail?.request_id === requestID && detail.status === "rejected"
        && detail.safe_to_start_new === true && detail.scope?.account_id === "owner"
        && detail.scope.workspace_id === "default";
    };
    p.loseNextWrite = true; p.n("retry").click();
    assert.equal(p.pending().body, original); assert.equal(p.pending().rejected, undefined);
    assert.equal(p.n("revise").hidden, true); assert.equal(p.n("retry").disabled, true);
    await until(() => p.n("error").textContent.includes("Could not confirm whether this save finished") &&
      !p.n("retry").disabled, "terminal refusal response withheld");
    assert.equal(p.droppedWriteEvidence, true, "must observe exact real scoped 409 before withholding it");
    assert.equal(postCount(p), postsBeforeRead + 1); assert.equal(posts(p).at(-1).body, original);
    assert.equal(p.pending().body, original); assert.equal(p.pending().rejected, undefined);
    assert.equal(p.n("revise").hidden, true); assert.equal(p.n("admit").disabled, true);
    assert.deepEqual(JSON.parse(p.storage.get(storageKey)).lastRetriedRejection, archived);
    const afterSameID = JSON.parse((await rpc({control: "counts"})).body);
    assert.equal(afterSameID.runs, 0); assert.equal(afterSameID.admissions, 0); assert.equal(afterSameID.money, 0);

    p.windowListeners.get("pagehide")();
    const restored = page(p.storage, {job, plan}); await ready(restored);
    assert.equal(postCount(restored), 0); assert.equal(restored.n("revise").hidden, true);
    assert.equal(restored.pending().body, original); assert.equal(restored.pending().rejected, undefined);
    restored.n("retry").click();
    await until(() => !restored.n("revise").hidden && !restored.n("revise").disabled, "fresh exact refusal after reread");
    assert.equal(posts(restored)[0].body, original);
    assert.match(restored.pending().rejected, /ADMISSION_NOT_COMMITTED/);
    const stillRejected = JSON.parse((await rpc({control: "counts"})).body);
    assert.equal(stillRejected.runs, 0); assert.equal(stillRejected.admissions, 0);
    restored.n("revise").click(); await ready(restored);
    assert.equal(restored.pending(), null);
    assert.equal(postCount(restored), 1);  // Revision is explicit but does not itself admit anything.
    restored.n("local-confirm").checked = true; restored.n("local-confirm").dispatch("change");
    assert.equal(restored.n("admit").disabled, false);
    restored.n("admit").click(); await settled(restored);
    const admitted = JSON.parse((await rpc({control: "counts"})).body);
    assert.equal(admitted.runs, 1); assert.equal(admitted.admissions, 1); assert.equal(admitted.money, 0);
    assert.notEqual(JSON.parse(posts(restored).at(-1).body).request_id, requestID);
    assert.equal(JSON.parse(restored.storage.get(storageKey)).rejected.body, original);
  } else if (scenario === "validation_revision") {
    const p = page(); await ready(p); fill(p, fixture); p.n("sources").value = '[{"bad":"shape"}]';
    const retained = Object.fromEntries(["brief", "sources", "modes", "response"].map(name => [name, p.n(name).value]));
    p.n("import-form").dispatch("submit"); await until(() => p.pending()?.rejected, "definitive context validation retained");
    const original = p.pending().body;
    assert.match(p.pending().rejected, /^DIRECTOR_SOURCES:/);
    assert.equal(p.doc.activeElement, p.n("error"));
    assert.equal(p.n("source-options").open, false);
    assert.match(p.n("error").textContent, /rejected this step before it was saved.*Check Source records: use up to eight short excerpts, each with a unique ID, a title, and an HTTPS URL or null.*start a revised request/);
    assert.match(p.n("pending-note").textContent, /refused this request.*original rejection/);
    assert.doesNotMatch(p.n("pending-note").textContent + p.n("error").textContent, /DIRECTOR_|REQUEST_|\{"|request_id/);
    assert.equal(postCount(p), 1);
    assert.equal(p.n("revise").hidden, false); p.n("revise").click();
    await ready(p); assert.equal(p.pending(), null);
    assert.equal(p.n("source-options").open, true);
    assert.equal(p.doc.activeElement, p.n("sources"));
    assert.deepEqual(Object.fromEntries(Object.keys(retained).map(name => [name, p.n(name).value])), retained);
    assert.equal(postCount(p), 1);
    const stored = JSON.parse([...p.storage.values()][0]); assert.equal(stored.rejected.body, original);
    fill(p, fixture); p.n("import-form").dispatch("submit"); await settled(p);
    assert.notEqual(JSON.parse(posts(p)[0].body).request_id, JSON.parse(posts(p)[1].body).request_id);
  } else throw new Error(`Unknown scenario ${scenario}`);
  process.stdout.write(JSON.stringify({done: true, scenario, requests: allRequests.length}) + "\n");
}
main().then(() => input.close()).catch(error => { process.stderr.write(error.stack + "\n"); process.exitCode = 1; input.close(); });
