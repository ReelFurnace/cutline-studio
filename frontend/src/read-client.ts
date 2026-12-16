import { JOB, parseHistory, parseReview, ReadError, ScopeChanged, type History, type Review, type Scope } from "./contract";

export const MAX_RESPONSE_BYTES = 2 * 1024 * 1024;
export type Fetch = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
export interface PlanReads {
  history(signal: AbortSignal): Promise<History>;
  review(job: string, signal: AbortSignal): Promise<Review>;
}

async function boundedJSON(response: Response): Promise<unknown> {
  if (!/^application\/json(?:\s*;|$)/i.test(response.headers.get("Content-Type") ?? "")) {
    throw new ReadError("The server did not return saved JSON evidence. Refresh to check again.");
  }
  const declared = response.headers.get("Content-Length");
  if (declared !== null && (!/^\d+$/.test(declared) || Number(declared) > MAX_RESPONSE_BYTES)) {
    throw new ReadError("The saved response exceeds this inspector's display limit.");
  }
  const reader = response.body?.getReader();
  if (!reader) throw new ReadError("The saved response could not be read.");
  let size = 0;
  const blocks: Uint8Array[] = [];
  try {
    while (true) {
      const result = await reader.read();
      if (result.done) break;
      size += result.value.byteLength;
      if (size > MAX_RESPONSE_BYTES) throw new ReadError("The saved response exceeds this inspector's display limit.");
      blocks.push(result.value);
    }
    const bytes = new Uint8Array(size);
    let offset = 0;
    for (const block of blocks) { bytes.set(block, offset); offset += block.byteLength; }
    return JSON.parse(new TextDecoder("utf-8", {fatal: true}).decode(bytes)) as unknown;
  } catch (error) {
    await reader.cancel().catch(() => undefined);
    if (error instanceof ReadError) throw error;
    throw new ReadError("The saved response could not be checked. No action was sent.");
  } finally { reader.releaseLock(); }
}

/** Closed set of GETs. There is deliberately no generic URL or mutation API. */
export function createPlanReads(scope: Scope, fetcher: Fetch = globalThis.fetch.bind(globalThis)): PlanReads {
  async function read<T>(path: string, signal: AbortSignal, parse: (value: unknown) => T): Promise<T> {
    const controller = new AbortController(), abort = (): void => controller.abort();
    signal.addEventListener("abort", abort, {once: true});
    if (signal.aborted) abort();
    const timer = setTimeout(abort, 15_000);
    let response: Response | undefined;
    try {
      response = await fetcher(path, {method: "GET", credentials: "same-origin", cache: "no-store", redirect: "error",
        signal: controller.signal, headers: {Accept: "application/json", "X-Cutline-Workspace": scope.header,
          "X-Cutline-Review-Scope": scope.identity}});
      if (controller.signal.aborted) throw new ReadError("This read ended before its result could be checked. Refresh to try again.");
      if (response.status === 401 || response.status === 403) throw new ScopeChanged("Sign-in or workspace access changed. Open the inspector again from the current workspace.");
      if (response.ok && (response.headers.get("X-Cutline-Workspace") !== scope.header
          || response.headers.get("X-Cutline-Review-Scope") !== scope.identity)) {
        throw new ScopeChanged("The response does not match this page's signed-in account and workspace.");
      }
      const value = await boundedJSON(response);
      if (controller.signal.aborted) throw new ReadError("This read ended before its result could be checked. Refresh to try again.");
      if (value && typeof value === "object" && "code" in value && value.code === "WORKSPACE_CHANGED") {
        throw new ScopeChanged("The active account or workspace changed. Open the inspector again from the current workspace.");
      }
      if (!response.ok) throw new ReadError(response.status === 404
        ? "This saved plan or the offline inspector is unavailable. No action was sent."
        : "Saved evidence is currently held or unavailable. Refresh to check again; no action was sent.");
      return parse(value);
    } catch (error) {
      if (error instanceof ReadError) throw error;
      throw new ReadError("The read was interrupted or unavailable. No action was sent. Refresh to check saved state again.");
    } finally {
      clearTimeout(timer); signal.removeEventListener("abort", abort);
      // Header/auth/scope rejection can happen before boundedJSON owns a
      // reader. Terminate that fetch and release its unread body as well.
      controller.abort();
      await response?.body?.cancel().catch(() => undefined);
    }
  }
  return {
    history: signal => read("/api/v3/director/jobs", signal, value => parseHistory(value, scope)),
    review: (job, signal) => {
      if (!JOB.test(job)) return Promise.reject(new ReadError("Use a saved plan link from this workspace."));
      return read(`/api/v3/director/jobs/${job}/review`, signal, value => parseReview(value, scope, job));
    }
  };
}
