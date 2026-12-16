import { afterEach, describe, expect, it, vi } from "vitest";
import { contextFromDocument, parseHistory, parseReview, ReadError, ScopeChanged } from "../src/contract";
import { createPlanReads, MAX_RESPONSE_BYTES, type Fetch } from "../src/read-client";
import { context, fixture, history, response } from "./fixtures";

afterEach(() => { document.head.innerHTML = ""; vi.restoreAllMocks(); });

describe("typed GET boundary", () => {
  it("reads actual authenticated WSGI responses with both scope pins and no mutation body", async () => {
    const saved = fixture("seven"), job = String(saved.body.job_id);
    const fetcher = vi.fn<Fetch>(async () => response(saved));
    const value = await createPlanReads(context(), fetcher).review(job, new AbortController().signal);
    expect(value.manifest?.shots).toHaveLength(7);
    expect(value.manifest?.video.map(row => row.start)).toEqual([...value.manifest!.video.map(row => row.start)].sort((a, b) => a - b));
    expect(fetcher.mock.calls).toHaveLength(1);
    expect(fetcher).toHaveBeenCalledWith(`/api/v3/director/jobs/${job}/review`, expect.objectContaining({method: "GET", credentials: "same-origin",
      cache: "no-store", redirect: "error", headers: {Accept: "application/json", "X-Cutline-Workspace": "default", "X-Cutline-Review-Scope": "owner/default"}}));
    const options = fetcher.mock.calls[0]?.[1] as RequestInit | undefined;
    expect(options?.body).toBeUndefined();
    expect(parseHistory(history.body, context()).jobs).toContainEqual(expect.objectContaining({id: job}));
  });

  it("does not accept a caller-selected URL or a different scoped record", async () => {
    const fetcher = vi.fn(async () => response(fixture("two")));
    await expect(createPlanReads(context(), fetcher).review("https://example.invalid/plan", new AbortController().signal)).rejects.toBeInstanceOf(ReadError);
    expect(fetcher).not.toHaveBeenCalled();
    const saved = fixture("two"); saved.body.scope = {account_id: "another", workspace_id: "default"};
    expect(() => parseReview(saved.body, context(), String(saved.body.job_id))).toThrow(ScopeChanged);
  });

  it.each(["X-Cutline-Workspace", "X-Cutline-Review-Scope"])("refuses a successful response with a changed %s", async header => {
    const saved = fixture("two"); saved.headers[header] = "another";
    await expect(createPlanReads(context(), async () => response(saved)).review(String(saved.body.job_id), new AbortController().signal)).rejects.toBeInstanceOf(ScopeChanged);
  });

  it.each([401, 403])("treats authentication status %s as a stopped scope", async status => {
    await expect(createPlanReads(context(), async () => new Response("{}", {status})).history(new AbortController().signal)).rejects.toBeInstanceOf(ScopeChanged);
  });

  it("recognizes the server's workspace-change error without interpreting a generic conflict as approval", async () => {
    const fetcher = async (): Promise<Response> => new Response(JSON.stringify({code: "WORKSPACE_CHANGED"}), {status: 409, headers: {"Content-Type": "application/json"}});
    await expect(createPlanReads(context(), fetcher).history(new AbortController().signal)).rejects.toBeInstanceOf(ScopeChanged);
    const other = async (): Promise<Response> => new Response("{}", {status: 409, headers: {"Content-Type": "application/json"}});
    await expect(createPlanReads(context(), other).history(new AbortController().signal)).rejects.toThrow("held or unavailable");
  });

  it("requires the supported version, explicit negative authority, and finite integer timing", () => {
    const original = fixture("seven");
    for (const mutate of [
      (body: Record<string, unknown>) => { body.api_version = "future"; },
      (body: Record<string, unknown>) => { body.source_reviewed = true; },
      (body: Record<string, unknown>) => { body.provider_dispatch_authorized = true; },
      (body: Record<string, unknown>) => { body.production_qualified = true; },
      (body: Record<string, unknown>) => { (body.review as Record<string, unknown>).newly_model_generated = true; },
      (body: Record<string, unknown>) => { ((body.review as Record<string, unknown>).manifest as Record<string, unknown>).schema_version = "cutline.v3.1"; },
      (body: Record<string, unknown>) => { (((body.review as Record<string, unknown>).brief as Record<string, unknown>).duration_policy as Record<string, unknown>).target_frames = "900"; }
    ]) {
      const value = structuredClone(original.body); mutate(value);
      expect(() => parseReview(value, context(), String(value.job_id))).toThrow(ReadError);
    }
  });

  it("bounds undeclared response streams and cancels them on overflow", async () => {
    const cancel = vi.fn();
    const stream = new ReadableStream<Uint8Array>({start(controller) { controller.enqueue(new Uint8Array(MAX_RESPONSE_BYTES + 1)); }, cancel});
    const headers = {...history.headers}; delete headers["Content-Length"];
    await expect(createPlanReads(context(), async () => new Response(stream, {headers})).history(new AbortController().signal)).rejects.toThrow("display limit");
    expect(cancel).toHaveBeenCalledOnce();
  });

  it("does not display a late body after cancellation or retry reads automatically", async () => {
    const controller = new AbortController(), saved = fixture("two");
    const fetcher = vi.fn(async () => { controller.abort(); return response(saved); });
    await expect(createPlanReads(context(), fetcher).review(String(saved.body.job_id), controller.signal)).rejects.toThrow("ended");
    expect(fetcher).toHaveBeenCalledOnce();
  });

  it("reads only an escaped server context with a valid job and account/workspace pair", () => {
    document.head.innerHTML = '<meta name="inspector-account" content="owner"><meta name="inspector-workspace" content="default"><meta name="inspector-scope" content="default"><meta name="inspector-job" content="">';
    expect(contextFromDocument(document)).toEqual(context());
    document.querySelector<HTMLMetaElement>('meta[name="inspector-scope"]')!.content = "someone/default";
    expect(() => contextFromDocument(document)).toThrow(ReadError);
  });
});
