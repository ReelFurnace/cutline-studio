import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createLegacyReceiptReader, MAX_RECEIPT_BYTES, ReceiptScopeChanged, ReceiptUnavailable, type ReceiptFetch } from "../src/legacy-receipt-reader";
import type { Scope } from "../src/contract";

interface Fixture { scope: Scope; requestId: string; response: {status: number; headers: Record<string, string>; body: unknown} }
const captured = JSON.parse(execFileSync(process.env.CUTLINE_FIXTURE_PYTHON ?? "python",
  ["tests/legacy_receipt_fixture.py"], {cwd: resolve(process.cwd(), ".."), encoding: "utf8", timeout: 30_000,
    maxBuffer: 128 * 1024}).toString()) as Record<string, Fixture>;
function fixture(name: string): Fixture {
  const found = captured[name]; if (!found) throw Error("missing fixture");
  return structuredClone(found);
}
function reply(f: Fixture): Response {
  return new Response(JSON.stringify(f.response.body), {status: f.response.status, headers: f.response.headers});
}
function controller() { return new AbortController(); }
afterEach(() => vi.useRealTimers());

describe("GET-only actual legacy receipt contract", () => {
  it.each([
    ["unknown", "unknown"], ["admitted", "admitted"], ["other_account", "unknown"],
    ["after_conflict", "admitted"], ["interrupted_unknown", "unknown"],
    ["rejected", "rejected"], ["lost_ack", "admitted"], ["feature_disabled", "admitted"]
  ])("reads real WSGI %s without exporting replacement authority", async (name, status) => {
    const f = fixture(name);
    const fetch = vi.fn<ReceiptFetch>().mockResolvedValue(reply(f));
    const reader = createLegacyReceiptReader(f.scope, fetch);
    expect(fetch).not.toHaveBeenCalled();
    const observation = await reader.read(f.requestId, controller().signal);
    expect(observation.status).toBe(status);
    expect(Object.keys(observation).sort()).toEqual(["status", "requestId", "runId", "reasonCode"].sort());
    expect(Object.isFrozen(observation)).toBe(true);
    expect(Object.keys(reader).sort()).toEqual(["invalidate", "read"]);
    expect(fetch).toHaveBeenCalledTimes(1);
    const [path, init] = fetch.mock.calls[0]!;
    expect(path).toBe("/api/submissions/" + f.requestId);
    expect(init).toMatchObject({method: "GET", credentials: "same-origin", cache: "no-store", redirect: "error",
      headers: {"X-Cutline-Workspace": f.scope.header, "X-Cutline-Review-Scope": f.scope.identity}});
    expect(init).not.toHaveProperty("body");
    // The real legacy endpoint has no V3 scope header. The body is the contract.
    expect(new Headers(f.response.headers).get("X-Cutline-Review-Scope")).toBeNull();
  });
  it("holds real authority-unavailable without starting/retrying any command", async () => {
    const f = fixture("unavailable"), fetch = vi.fn<ReceiptFetch>().mockResolvedValue(reply(f));
    await expect(createLegacyReceiptReader(f.scope, fetch).read(f.requestId, controller().signal)).rejects.toThrow(ReceiptUnavailable);
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("construction and invalidation alone never access storage, fetch or make IDs", () => {
    const f = fixture("unknown"), fetch = vi.fn<ReceiptFetch>();
    const uuid = vi.spyOn(crypto, "randomUUID");
    const set = vi.spyOn(Storage.prototype, "setItem");
    const get = vi.spyOn(Storage.prototype, "getItem");
    createLegacyReceiptReader(f.scope, fetch).invalidate();
    expect(fetch).not.toHaveBeenCalled(); expect(uuid).not.toHaveBeenCalled();
    expect(get).not.toHaveBeenCalled(); expect(set).not.toHaveBeenCalled();
  });
  it("retains the original request and pins a copied scope despite caller edits", async () => {
    const f = fixture("admitted"), scope = {...f.scope};
    const fetch = vi.fn<ReceiptFetch>().mockResolvedValue(reply(f));
    const reader = createLegacyReceiptReader(scope, fetch);
    scope.account = "other"; scope.header = "other/default";
    expect((await reader.read(f.requestId, controller().signal)).requestId).toBe(f.requestId);
  });
  it.each(["", "../runs", "https://elsewhere.test", "director_request_123", "00000000-0000-0000-0000-00000000000G"])
  ("rejects malformed or nonlegacy request ID %s without fetch", async id => {
    const f = fixture("unknown"), fetch = vi.fn<ReceiptFetch>();
    await expect(createLegacyReceiptReader(f.scope, fetch).read(id, controller().signal)).rejects.toThrow(ReceiptUnavailable);
    expect(fetch).not.toHaveBeenCalled();
  });
  it.each([
    {account: "other", workspace: "default", identity: "other/default", header: "default"},
    {account: "owner", workspace: "default", identity: "wrong/default", header: "default"},
    {account: undefined, workspace: "default", identity: "undefined/default", header: "undefined/default"}
  ])("rejects missing/mismatched authenticated scope instead of guessing identity", scope => {
    expect(() => createLegacyReceiptReader(scope as Scope, vi.fn())).toThrow(ReceiptScopeChanged);
  });
  it("does not send when already aborted", async () => {
    const f = fixture("admitted"), fetch = vi.fn<ReceiptFetch>(), signal = controller(); signal.abort();
    await expect(createLegacyReceiptReader(f.scope, fetch).read(f.requestId, signal.signal)).rejects.toThrow(ReceiptUnavailable);
    expect(fetch).not.toHaveBeenCalled();
  });
  it("aborts and ignores a late old-scope receipt even if fetch ignores abort", async () => {
    const f = fixture("admitted");
    let resolve!: (r: Response) => void;
    const fetch = vi.fn<ReceiptFetch>(() => new Promise(r => {resolve = r;}));
    const reader = createLegacyReceiptReader(f.scope, fetch);
    const request = reader.read(f.requestId, controller().signal);
    reader.invalidate();
    expect(fetch.mock.calls[0]![1]!.signal!.aborted).toBe(true);
    resolve(reply(f));
    await expect(request).rejects.toThrow(ReceiptScopeChanged);
    await expect(reader.read(f.requestId, controller().signal)).rejects.toThrow(ReceiptScopeChanged);
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it("ignores late completion after caller abort", async () => {
    const f = fixture("admitted"), signal = controller();
    let resolve!: (r: Response) => void;
    const fetch = vi.fn<ReceiptFetch>(() => new Promise(r => {resolve = r;}));
    const request = createLegacyReceiptReader(f.scope, fetch).read(f.requestId, signal.signal);
    signal.abort(); resolve(reply(f));
    await expect(request).rejects.toThrow(ReceiptUnavailable);
  });
  it("invalidates a pending stream read before exposing the parsed result", async () => {
    const f = fixture("admitted");
    let stream!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({start(c) { stream = c; }});
    const fetch = vi.fn<ReceiptFetch>().mockResolvedValue(new Response(body, {headers: {"Content-Type": "application/json"}}));
    const reader = createLegacyReceiptReader(f.scope, fetch);
    const request = reader.read(f.requestId, controller().signal);
    await Promise.resolve(); reader.invalidate();
    stream.enqueue(new TextEncoder().encode(JSON.stringify(f.response.body))); stream.close();
    await expect(request).rejects.toThrow(ReceiptScopeChanged);
  });
  it.each([401, 403, 409, 500, 503])("does not treat HTTP %s as a release signal", async status => {
    const f = fixture("rejected");
    const fetch = vi.fn<ReceiptFetch>().mockResolvedValue(new Response(JSON.stringify(f.response.body), {status, headers: {"Content-Type":"application/json"}}));
    await expect(createLegacyReceiptReader(f.scope, fetch).read(f.requestId, controller().signal)).rejects.toThrow(ReceiptUnavailable);
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it.each(["request", "workspace"])("rejects a valid receipt for the wrong %s", async kind => {
    const f = fixture("admitted");
    const b = f.response.body as {admission: Record<string, unknown>};
    b.admission[kind === "request" ? "request_id" : "workspace_scope"] = kind === "request" ? "00000000-0000-0000-0000-000000000000" : "other/default";
    await expect(createLegacyReceiptReader(f.scope, async () => reply(f)).read(f.requestId, controller().signal)).rejects.toThrow(ReceiptScopeChanged);
  });
  it.each([
    null, [], {}, {id: null, admission: "rejected"},
    {api_version:"cutline.api.v3", code:"ADMISSION_NOT_COMMITTED", details:[{status:"rejected",safe_to_start_new:true}]}
  ])("rejects malformed or V3-not-legacy receipt envelopes", async body => {
    const f = fixture("rejected"); f.response.body = body;
    await expect(createLegacyReceiptReader(f.scope, async () => reply(f)).read(f.requestId, controller().signal)).rejects.toThrow(ReceiptUnavailable);
  });
  it.each([
    ...["admitted", "rejected", "unknown"].flatMap(status => [{status: [status]}, {status: [[status]]}]),
    {status: null}, {status: 42}, {status: true}, {status: {}}
  ])("rejects non-string status without coercion: %j", async ({status}) => {
    const f = fixture("unknown");
    const b = f.response.body as {id: unknown; admission: Record<string, unknown>};
    b.id = null; b.admission.status = status; b.admission.safe_to_start_new = false;
    const fetch = vi.fn<ReceiptFetch>().mockResolvedValue(reply(f));
    await expect(createLegacyReceiptReader(f.scope, fetch).read(f.requestId, controller().signal)).rejects.toThrow(ReceiptUnavailable);
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it.each(["wrong-id-type", "false-rejection", "extra-field", "wrong-reason-type"])("rejects inconsistent runtime values: %s", async kind => {
    const f = fixture("rejected");
    const b = f.response.body as {id: unknown; admission: Record<string, unknown>};
    if (kind === "wrong-id-type") b.id = 123;
    if (kind === "false-rejection") b.admission.safe_to_start_new = "true";
    if (kind === "extra-field") b.admission.new_request_id = "anything";
    if (kind === "wrong-reason-type") b.admission.reason_code = 42;
    await expect(createLegacyReceiptReader(f.scope, async () => reply(f)).read(f.requestId, controller().signal)).rejects.toThrow(ReceiptUnavailable);
  });
  it.each([
    new Response("{}", {headers: {"Content-Type":"text/html"}}),
    new Response("{}", {headers: {"Content-Type":"application/json","Content-Length":String(MAX_RECEIPT_BYTES+1)}}),
    new Response("x".repeat(MAX_RECEIPT_BYTES+1), {headers: {"Content-Type":"application/json"}}),
    new Response(new Uint8Array([0xff]), {headers: {"Content-Type":"application/json"}}),
    new Response("{broken", {headers: {"Content-Type":"application/json"}})
  ])("bounds and rejects unreadable bodies", async response => {
    const f = fixture("unknown");
    await expect(createLegacyReceiptReader(f.scope, async () => response).read(f.requestId, controller().signal)).rejects.toThrow(ReceiptUnavailable);
  });
  it("aborts on deadline without automatic retry or exposure of a late result", async () => {
    vi.useFakeTimers();
    const f = fixture("admitted");
    let resolve!: (r: Response) => void;
    const fetch = vi.fn<ReceiptFetch>(() => new Promise(r => {resolve = r;}));
    const request = createLegacyReceiptReader(f.scope, fetch).read(f.requestId, controller().signal);
    await vi.advanceTimersByTimeAsync(15_000);
    expect(fetch.mock.calls[0]![1]!.signal!.aborted).toBe(true);
    resolve(reply(f)); await expect(request).rejects.toThrow(ReceiptUnavailable);
    expect(fetch).toHaveBeenCalledTimes(1);
  });
});
