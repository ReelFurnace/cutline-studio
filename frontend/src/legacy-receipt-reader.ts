import type { Scope } from "./contract";

export class ReceiptUnavailable extends Error {}
export class ReceiptScopeChanged extends ReceiptUnavailable {}
export type ReceiptObservation = Readonly<{
  /** Observation only: never permission to clear a journal or send a new request. */
  status: "admitted" | "rejected" | "unknown";
  requestId: string;
  runId: string | null;
  reasonCode: string | null;
}>;
export type ReceiptFetch = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const ID = /^[A-Za-z0-9_-]{1,100}$/;
export const MAX_RECEIPT_BYTES = 16 * 1024;
const unavailable = (): ReceiptUnavailable => new ReceiptUnavailable("The saved submission outcome could not be verified. Keep its original request.");
function row(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw unavailable();
  return value as Record<string, unknown>;
}
function fields(value: Record<string, unknown>, expected: string[]): void {
  if (Object.keys(value).sort().join() !== expected.sort().join()) throw unavailable();
}
function pinnedScope(input: Scope): Scope {
  if (typeof input.account !== "string" || typeof input.workspace !== "string"
      || !ID.test(input.account) || !ID.test(input.workspace)
      || input.identity !== `${input.account}/${input.workspace}`
      || !(input.header === input.identity || (input.account === "owner" && input.header === input.workspace))) {
    throw new ReceiptScopeChanged("Use the authenticated account and workspace from the page.");
  }
  return Object.freeze({account: input.account, workspace: input.workspace, identity: input.identity, header: input.header});
}
function parseReceipt(value: unknown, scope: Scope, requestId: string): ReceiptObservation {
  const outer = row(value); fields(outer, ["id", "admission"]);
  const admission = row(outer.admission);
  fields(admission, ["status", "safe_to_start_new", "request_id", "workspace_scope", "reason_code"]);
  if (admission.workspace_scope !== scope.header || admission.request_id !== requestId) {
    throw new ReceiptScopeChanged("The receipt does not match this account, workspace and original request.");
  }
  const status = admission.status, reason = admission.reason_code;
  if (typeof status !== "string" || !["admitted", "rejected", "unknown"].includes(status)
      || (reason !== null && (typeof reason !== "string" || !/^[A-Z][A-Z0-9_]{0,99}$/.test(reason)))) throw unavailable();
  if (status === "admitted") {
    if (typeof outer.id !== "string" || !UUID.test(outer.id) || admission.safe_to_start_new !== false) throw unavailable();
  } else if (outer.id !== null || admission.safe_to_start_new !== (status === "rejected")) throw unavailable();
  // Do NOT export safe_to_start_new: this read layer owns no release transition.
  return Object.freeze({status: status as ReceiptObservation["status"], requestId,
    runId: outer.id as string | null, reasonCode: reason as string | null});
}
async function boundedBody(response: Response): Promise<unknown> {
  if (!/^application\/json(?:\s*;|$)/i.test(response.headers.get("Content-Type") ?? "")) throw unavailable();
  const length = response.headers.get("Content-Length");
  if (length !== null && (!/^\d+$/.test(length) || Number(length) > MAX_RECEIPT_BYTES)) throw unavailable();
  const reader = response.body?.getReader();
  if (!reader) throw unavailable();
  let count = 0;
  const chunks: Uint8Array[] = [];
  try {
    for (;;) {
      const next = await reader.read();
      if (next.done) break;
      count += next.value.byteLength;
      if (count > MAX_RECEIPT_BYTES) throw unavailable();
      chunks.push(next.value);
    }
    const bytes = new Uint8Array(count);
    let offset = 0;
    for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length; }
    return JSON.parse(new TextDecoder("utf-8", {fatal: true}).decode(bytes)) as unknown;
  } finally { await reader.cancel().catch(() => undefined); reader.releaseLock(); }
}

/**
 * Closed GET-only reader for the REAL legacy /api/submissions/{UUID} contract.
 * Not the V3 ADMISSION_NOT_COMMITTED details envelope. There is no storage,
 * journal mutation, ID allocation, automatic read or retry in this module.
 * The caller supplies authenticated scope and must invalidate on scope change.
 */
export function createLegacyReceiptReader(input: Scope, fetcher: ReceiptFetch = globalThis.fetch.bind(globalThis)) {
  const scope = pinnedScope(input);
  let active = true;
  const inFlight = new Set<AbortController>();
  return Object.freeze({
    invalidate(): void {
      active = false;
      for (const controller of inFlight) controller.abort();
      inFlight.clear();
    },
    async read(requestId: string, signal: AbortSignal): Promise<ReceiptObservation> {
      if (!active) throw new ReceiptScopeChanged("This receipt view is no longer active.");
      if (typeof requestId !== "string" || !UUID.test(requestId) || signal.aborted) throw unavailable();
      const controller = new AbortController(), abort = (): void => controller.abort();
      const current = (): void => {
        if (!active) throw new ReceiptScopeChanged("This receipt view is no longer active.");
        if (controller.signal.aborted) throw unavailable();
      };
      inFlight.add(controller); signal.addEventListener("abort", abort, {once: true});
      const timer = setTimeout(abort, 15_000);
      let response: Response | undefined;
      try {
        response = await fetcher(`/api/submissions/${requestId}`, {
          method: "GET", credentials: "same-origin", cache: "no-store", redirect: "error", signal: controller.signal,
          headers: {Accept: "application/json", "X-Cutline-Workspace": scope.header, "X-Cutline-Review-Scope": scope.identity}
        });
        current();
        if (response.status === 401 || response.status === 403) {
          throw new ReceiptScopeChanged("Sign-in or workspace access changed. Open the current workspace again.");
        }
        if (response.status !== 200) throw unavailable();
        // This legacy GET supplies no V3 identity headers. Validate its body,
        // rather than either trusting missing headers or requiring invented ones.
        const value = await boundedBody(response); current();
        return parseReceipt(value, scope, requestId);
      } catch (error) {
        if (error instanceof ReceiptUnavailable) throw error;
        throw unavailable();
      } finally {
        clearTimeout(timer); signal.removeEventListener("abort", abort);
        inFlight.delete(controller); controller.abort();
        await response?.body?.cancel().catch(() => undefined);
      }
    }
  });
}
