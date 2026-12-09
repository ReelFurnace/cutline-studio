import { afterEach, expect, it, vi } from "vitest";
import { parseHistory, ScopeChanged } from "../src/contract";
import { createPlanReads, type Fetch } from "../src/read-client";
import { context, history, response } from "./fixtures";

afterEach(() => { vi.useRealTimers(); });

it("returns a successfully checked body while cleaning only its own request signal", async () => {
  vi.useFakeTimers();
  const caller = new AbortController(), saved = response(history);
  const cancel = vi.spyOn(saved.body!, "cancel");
  const fetcher = vi.fn<Fetch>(async () => saved);
  const value = await createPlanReads(context(), fetcher).history(caller.signal);
  expect(value.jobs).toEqual(parseHistory(history.body, context()).jobs);
  expect(saved.bodyUsed).toBe(true);
  expect(saved.body?.locked).toBe(false);
  expect(cancel).toHaveBeenCalledOnce();
  expect(caller.signal.aborted).toBe(false);
  expect(fetcher.mock.calls[0]?.[1]?.signal?.aborted).toBe(true);
  expect(fetcher).toHaveBeenCalledOnce();
  expect(vi.getTimerCount()).toBe(0);
});

it("settles asynchronous unread-body cleanup without replacing the scope rejection", async () => {
  let started!: () => void, release!: () => void;
  const cancellationStarted = new Promise<void>(resolve => { started = resolve; });
  const cancellationComplete = new Promise<void>(resolve => { release = resolve; });
  const cancel = vi.fn(() => { started(); return cancellationComplete; });
  const body = new ReadableStream<Uint8Array>({cancel});
  const caller = new AbortController();
  const fetcher = vi.fn<Fetch>(async () => new Response(body, {status: 401}));
  const observed = createPlanReads(context(), fetcher).history(caller.signal).then(
    () => { throw new Error("An unauthorized response must not succeed"); }, error => error as unknown);
  await cancellationStarted;
  expect(fetcher.mock.calls[0]?.[1]?.signal?.aborted).toBe(true);
  expect(caller.signal.aborted).toBe(false);
  expect(body.locked).toBe(false);
  release();
  expect(await observed).toBeInstanceOf(ScopeChanged);
  expect(cancel).toHaveBeenCalledOnce();
  expect(fetcher).toHaveBeenCalledOnce();
});

it("keeps the original scope rejection when unread-body cancellation rejects", async () => {
  const cancel = vi.fn(async () => { throw new Error("fixture cancellation failure"); });
  const body = new ReadableStream<Uint8Array>({cancel});
  const fetcher = vi.fn<Fetch>(async () => new Response(body, {status: 403}));
  await expect(createPlanReads(context(), fetcher).history(new AbortController().signal))
    .rejects.toBeInstanceOf(ScopeChanged);
  expect(cancel).toHaveBeenCalledOnce();
  expect(body.locked).toBe(false);
  expect(fetcher.mock.calls[0]?.[1]?.signal?.aborted).toBe(true);
  expect(fetcher).toHaveBeenCalledOnce();
});
