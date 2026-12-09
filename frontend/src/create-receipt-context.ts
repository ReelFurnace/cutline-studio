import type { Scope } from "./contract";
import { ReceiptScopeChanged, ReceiptUnavailable, type ReceiptFetch } from "./legacy-receipt-reader";

const ID = /^[A-Za-z0-9_-]{1,100}$/;
const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
export function receiptScopeFromDocument(document: Document): Scope {
  const meta = (key: string): string => {
    const tags = document.querySelectorAll(`meta[name="create-receipt-${key}"]`);
    if (tags.length !== 1) throw new ReceiptScopeChanged("Open Create again from the current workspace.");
    return tags[0]!.getAttribute("content") ?? "";
  };
  const account = meta("account"), workspace = meta("workspace"), header = meta("scope");
  const identity = `${account}/${workspace}`;
  if (!ID.test(account) || !ID.test(workspace) ||
      !(header === identity || (account === "owner" && header === workspace))) {
    throw new ReceiptScopeChanged("Open Create again from the current workspace.");
  }
  return Object.freeze({account, workspace, header, identity});
}
export function legacySubmissionKey(scope: Scope): string {
  // Match the existing Create owner alias without changing or importing its record.
  const suffix = scope.header === "owner/" + scope.workspace ? scope.workspace : scope.header;
  return "cutline.pending-create.v1" + (suffix === "default" ? "" : ":" + suffix);
}
export function readLegacyPending(storage: Pick<Storage, "getItem">, scope: Scope): {id: string; raw: string} | null {
  const raw = storage.getItem(legacySubmissionKey(scope));
  if (raw === null) return null;
  if (raw.length > 4096) throw new ReceiptUnavailable("The original saved request cannot be safely read.");
  const value: unknown = JSON.parse(raw);
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new ReceiptUnavailable();
  const entry = value as Record<string, unknown>;
  if (Object.keys(entry).sort().join() !== "id,signature" || typeof entry.id !== "string" || !UUID.test(entry.id) ||
      typeof entry.signature !== "string" || !/^[0-9a-f]{64}$/.test(entry.signature)) throw new ReceiptUnavailable();
  return Object.freeze({id: entry.id, raw});
}

/** Final current-cookie scope check within an explicit Check, never a passive poll. */
export async function verifyCurrentReceiptScope(scope: Scope, signal: AbortSignal, fetcher: ReceiptFetch = fetch): Promise<void> {
  const response = await fetcher("/api/workspaces", {method: "GET", credentials: "same-origin", cache: "no-store",
    redirect: "error", signal, headers: {Accept: "application/json", "X-Cutline-Workspace": scope.header,
      "X-Cutline-Review-Scope": scope.identity}});
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
  const abort = (): void => { void reader?.cancel().catch(() => undefined); };
  try {
    if (signal.aborted) throw new ReceiptUnavailable();
    if (response.status === 401 || response.status === 403) throw new ReceiptScopeChanged();
    if (response.status !== 200 || !/^application\/json(?:\s*;|$)/i.test(response.headers.get("Content-Type") ?? "")) {
      throw new ReceiptUnavailable();
    }
    reader = response.body?.getReader();
    if (!reader) throw new ReceiptUnavailable();
    signal.addEventListener("abort", abort, {once: true});
    const chunks: Uint8Array[] = []; let size = 0;
    for (;;) {
      if (signal.aborted) throw new ReceiptUnavailable();
      const next = await reader.read();
      if (next.done) break;
      size += next.value.byteLength;
      if (size > 65536) throw new ReceiptUnavailable();
      chunks.push(next.value);
    }
    if (signal.aborted) throw new ReceiptUnavailable();
    const bytes = new Uint8Array(size); let offset = 0;
    for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length; }
    const value: unknown = JSON.parse(new TextDecoder("utf-8", {fatal: true}).decode(bytes));
    if (!value || typeof value !== "object" || Array.isArray(value)) throw new ReceiptUnavailable();
    const current = value as Record<string, unknown>;
    if (typeof current.workspace_scope !== "string" || typeof current.active !== "string") throw new ReceiptUnavailable();
    if (current.workspace_scope !== scope.header || current.active !== scope.workspace) throw new ReceiptScopeChanged();
  } finally {
    signal.removeEventListener("abort", abort);
    if (reader) { await reader.cancel().catch(() => undefined); reader.releaseLock(); }
    else await response.body?.cancel().catch(() => undefined);
  }
}
