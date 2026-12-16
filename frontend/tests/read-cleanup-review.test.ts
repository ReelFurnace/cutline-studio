import { expect, it, vi } from "vitest";
import { createPlanReads, MAX_RESPONSE_BYTES } from "../src/read-client";
import type { Scope } from "../src/contract";

const scope: Scope = {account: "owner", workspace: "default", header: "default", identity: "owner/default"};

it.each([
  ["unsupported type", 200, {"Content-Type": "text/html"}],
  ["oversized declared body", 200, {"Content-Type": "application/json", "Content-Length": String(MAX_RESPONSE_BYTES + 1)}],
  ["malformed declared length", 200, {"Content-Type": "application/json", "Content-Length": "unknown"}],
  ["authentication", 401, {"Content-Type": "application/json"}],
  ["account scope", 200, {"Content-Type": "application/json", "X-Cutline-Review-Scope": "other/default"}]
])("releases an unread response when rejecting its %s", async (_name, status, extra) => {
  const cancel = vi.fn();
  const body = new ReadableStream<Uint8Array>({start(controller) {controller.enqueue(new TextEncoder().encode("{"));}, cancel});
  const headers = new Headers({"X-Cutline-Workspace": scope.header, "X-Cutline-Review-Scope": scope.identity, ...extra});
  const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => new Response(body, {status, headers}));
  const reads = createPlanReads(scope, fetcher);
  await expect(reads.history(new AbortController().signal)).rejects.toThrow();
  expect(cancel).toHaveBeenCalledOnce();
  expect(body.locked).toBe(false);
  expect(fetcher.mock.calls[0]?.[1]?.signal?.aborted).toBe(true);
});
