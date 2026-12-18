"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const {randomUUID} = require("node:crypto");
const source = fs.readFileSync("web/shell.js", "utf8");
const ledger = new Map(), events = [];
let now = 1000000, activeScope = "default", pendingLock = Promise.resolve(), delay = null;
const locks = {request(name, fn) {
  assert.equal(name, "cutline.plan-handoff.v1");
  const active = pendingLock.then(fn);
  pendingLock = active.catch(() => {});
  return active;
}};
function store(memory) {
  return {
    getItem: key => memory.get(key) ?? null,
    setItem: (key, value) => memory.set(key, value),
    removeItem: key => memory.delete(key),
  };
}
function tab(memory = new Map(), lockSupport = true) {
  const window = {}, scoped = store(memory);
  vm.runInNewContext(source, {window, document: {body:{}, getElementById:()=>null}, isSecureContext: true, crypto: {randomUUID}, navigator: {locks: lockSupport ? locks : null},
    sessionStorage: scoped, localStorage: store(ledger), Date: {now: () => now}, URLSearchParams,
    fetch: async (path, request) => {
      events.push({path, method: request.method});
      assert.equal(path, "/api/v3/director/create-brief-handoff");
      assert.equal(request.method, "GET");
      assert.equal(request.cache, "no-store");
      if (delay) await delay;
      return {ok: request.headers["X-Cutline-Workspace"] === activeScope,
        headers: {get: key => key === "X-Cutline-Workspace" ? activeScope : "owner/" + activeScope},
        json: () => ({version: 1, eligible: true, account_id: "owner", workspace_id: activeScope})};
    }});
  return {handoff: window.CutlinePlanHandoff, memory};
}
function token(handoff, link) {
  const url = new URL(link, "https://fixture.invalid");
  const nonce = handoff.nonce(url.pathname, url.hash);
  assert.ok(nonce);
  assert.equal(handoff.nonce("/director/unrelated", url.hash), null);
  return nonce;
}
async function main() {
  const brief = "Move this precise <synthetic> brief only.", original = tab();
  const {handoff} = original;
  assert.ok(handoff.available());
  const unsupported = tab(new Map(), false).handoff;
  assert.equal(unsupported.available(), false);
  assert.throws(()=>unsupported.stage("default",brief,()=>true));
  assert.throws(()=>unsupported.apply("default",randomUUID(),()=>true,()=>assert.fail("unsafe redemption")));
  assert.equal(events.length, 0);
  const destination = await handoff.stage("default", brief, () => true);
  const id = token(handoff, destination);
  assert.ok(!destination.includes("synthetic") && ![...ledger.values()].join().includes("synthetic"));
  const independent = tab(), cloned = tab(new Map(original.memory));
  const applied = [];
  await assert.rejects(independent.handoff.apply("default",id,()=>true,v=>applied.push(v)));
  // Busy/edited destination must neither consume nor apply the original.
  const priorInput = [...original.memory.values()][0], leases = [...ledger.values()][0];
  await assert.rejects(handoff.apply("default",id,()=>false,v=>applied.push(v)));
  assert.deepEqual([...original.memory.values()], [priorInput]);
  assert.deepEqual([...ledger.values()], [leases]);
  const outcomes = await Promise.allSettled([handoff,cloned.handoff].map(h=>h.apply("default",id,()=>true,v=>applied.push(v))));
  assert.equal(outcomes.filter(result=>result.status==="fulfilled").length,1);
  assert.deepEqual(applied,[brief]);
  await assert.rejects(cloned.handoff.apply("default",id,()=>true,()=>assert.fail("cloned replay")));
  const expired = token(handoff, await handoff.stage("default",brief,()=>true));
  now += 300001;
  await assert.rejects(handoff.apply("default",expired,()=>true,()=>assert.fail("expired replay")));
  assert.equal(original.memory.size, 0);
  assert.equal(Object.hasOwn(JSON.parse([...ledger.values()][0]), expired), false);

  let resolve;
  delay = new Promise(r=>{resolve=r});
  const changed = handoff.stage("default",brief,()=>true);
  // The passed scope was old, the active cookie-selected workspace differs.
  activeScope = "a".repeat(32);
  resolve();
  await assert.rejects(changed);
  delay = null;
  activeScope = "default";
  const switched = token(handoff, await handoff.stage("default",brief,()=>true));
  activeScope = "a".repeat(32);
  await assert.rejects(handoff.apply("default",switched,()=>true,()=>assert.fail("foreign reply applied")));
  activeScope = "default";
  await assert.rejects(handoff.apply("default",randomUUID(),()=>true,()=>assert.fail("changed nonce applied")));
  await handoff.apply("default",switched,()=>true,v=>assert.equal(v,brief));
  assert.ok(events.every(e=>e.method==="GET"));
}
main().catch(e=>{console.error(e);process.exitCode=1;});
