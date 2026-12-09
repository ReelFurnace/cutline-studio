import { StrictMode } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { CreateReceiptObserver } from "../src/CreateReceiptObserver";
import { legacySubmissionKey, readLegacyPending, receiptScopeFromDocument, verifyCurrentReceiptScope } from "../src/create-receipt-context";
import { ReceiptScopeChanged, type ReceiptFetch } from "../src/legacy-receipt-reader";
const scope = Object.freeze({account: "account_a", workspace: "default", header: "account_a/default", identity: "account_a/default"});
const id = "00000000-0000-0000-0000-000000000001", run = "00000000-0000-0000-0000-000000000002";
const raw = JSON.stringify({signature: "a".repeat(64), id});
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), {status, headers: {"Content-Type": "application/json"}});
function receipt(status = "admitted") {
  return json({id: status === "admitted" ? run : null, admission: {status, safe_to_start_new: status === "rejected",
    request_id: id, workspace_scope: scope.header, reason_code: null}});
}
const authority = () => json({active: "default", workspace_scope: scope.header, workspaces: []});
function setup(fetcher = vi.fn<ReceiptFetch>().mockResolvedValueOnce(receipt()).mockResolvedValueOnce(authority()), getItem = vi.fn(() => raw)) {
  const storage = {getItem};
  const result = render(<StrictMode><CreateReceiptObserver scope={scope} fetcher={fetcher} storage={storage}/></StrictMode>);
  return {fetcher, getItem, ...result, button: screen.getByRole("button", {name: "Check saved receipt (read-only)"})};
}
function deferred<T>() { let resolve!: (v: T) => void; const promise = new Promise<T>(r => {resolve = r;}); return {resolve, promise}; }
afterEach(() => {cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); document.head.innerHTML = "";});

it("does no passive storage/request/ID work on strict mount or remount", () => {
  const uuid = vi.spyOn(crypto, "randomUUID"), {fetcher, getItem, unmount} = setup();
  expect(fetcher).not.toHaveBeenCalled(); expect(getItem).not.toHaveBeenCalled(); expect(uuid).not.toHaveBeenCalled();
  unmount(); setup(fetcher, getItem); expect(fetcher).not.toHaveBeenCalled(); expect(getItem).not.toHaveBeenCalled();
});
it.each(["admitted", "rejected", "unknown"])("shows %s only after explicit receipt plus current authority reads, without mutating storage", async status => {
  const fetcher = vi.fn<ReceiptFetch>().mockResolvedValueOnce(receipt(status)).mockResolvedValueOnce(authority());
  const set = vi.spyOn(Storage.prototype, "setItem"), remove = vi.spyOn(Storage.prototype, "removeItem");
  const {button, getItem} = setup(fetcher); button.focus(); fireEvent.click(button); fireEvent.click(button);
  await waitFor(() => expect(button.getAttribute("aria-busy")).toBe("false"));
  expect(fetcher.mock.calls.map(([path]) => path)).toEqual(["/api/submissions/" + id, "/api/workspaces"]);
  for (const [, init] of fetcher.mock.calls) { expect(init?.method).toBe("GET"); expect(init).not.toHaveProperty("body"); }
  expect(getItem).toHaveBeenCalledWith("cutline.pending-create.v1:account_a/default");
  expect(set).not.toHaveBeenCalled(); expect(remove).not.toHaveBeenCalled(); expect(document.activeElement).toBe(button);
  expect(screen.getByRole("status").textContent).toContain(status === "admitted" ? "A saved run exists" :
    status === "rejected" ? "does not release or replace" : "outcome is not established");
});
it("withholds an old authorized receipt until current shared-cookie scope agrees", async () => {
  const pending = deferred<Response>();
  const {button, fetcher} = setup(vi.fn<ReceiptFetch>().mockResolvedValueOnce(receipt()).mockReturnValueOnce(pending.promise));
  fireEvent.click(button); await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  expect(screen.getByRole("status").textContent).not.toContain("A saved run");
  await act(async () => pending.resolve(json({active: "default", workspace_scope: "account_b/default"})));
  expect(screen.getByRole("status").textContent).toContain("account or workspace changed");
  expect((button as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(button); expect(fetcher).toHaveBeenCalledTimes(2);
  fireEvent(window, new Event("pagehide")); fireEvent(window, new Event("pageshow"));
  expect(screen.getByRole("status").textContent).toContain("Reload Create");
  expect((button as HTMLButtonElement).disabled).toBe(true);
});
it.each([503, 401])("hides receipt on scope authority HTTP%s instead of reporting unknown", async status => {
  const {button} = setup(vi.fn<ReceiptFetch>().mockResolvedValueOnce(receipt()).mockResolvedValueOnce(json({}, status)));
  fireEvent.click(button); await waitFor(() => expect(button.getAttribute("aria-busy")).toBe("false"));
  expect(screen.getByRole("status").textContent).not.toContain("A saved run");
  expect(screen.getByRole("status").textContent).not.toContain("outcome is not established");
});
it.each(["pagehide", "blur"])("clears a late read on %s and requires a fresh explicit check", async event => {
  const pending = deferred<Response>(), fetcher = vi.fn<ReceiptFetch>().mockReturnValueOnce(pending.promise)
    .mockResolvedValueOnce(receipt()).mockResolvedValueOnce(authority());
  const {button} = setup(fetcher); fireEvent.click(button); fireEvent(window, new Event(event));
  await act(async () => pending.resolve(receipt()));
  expect(fetcher).toHaveBeenCalledTimes(1); expect(screen.getByRole("status").textContent).toContain("view cleared");
  fireEvent(window, new Event("pageshow")); expect(fetcher).toHaveBeenCalledTimes(1);
  fireEvent.click(button); await waitFor(() => expect(screen.getByRole("status").textContent).toContain("A saved run"));
  expect(fetcher).toHaveBeenCalledTimes(3);
});
it("ignores late authority after pagehide and after the original record changes", async () => {
  const pending = deferred<Response>(), fetcher = vi.fn<ReceiptFetch>().mockResolvedValueOnce(receipt()).mockReturnValueOnce(pending.promise);
  const {button, getItem} = setup(fetcher); fireEvent.click(button);
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  getItem.mockReturnValue(JSON.stringify({id: run, signature: "b".repeat(64)}));
  await act(async () => pending.resolve(authority()));
  expect(screen.getByRole("status").textContent).toContain("saved request changed");
});
it("clears observation on unrelated legacy interactions without blocking their handler", async () => {
  const {button} = setup(); fireEvent.click(button);
  await waitFor(() => expect(screen.getByRole("status").textContent).toContain("A saved run"));
  const legacy = document.createElement("button"); legacy.id = "check-submission"; document.body.append(legacy);
  const original = vi.fn(); legacy.addEventListener("click", original); fireEvent.click(legacy);
  expect(original).toHaveBeenCalledOnce(); expect(screen.getByRole("status").textContent).toContain("view cleared"); legacy.remove();
});
it("storage events clear evidence without issuing a read", async () => {
  const {button, fetcher} = setup(); fireEvent.click(button);
  await waitFor(() => expect(screen.getByRole("status").textContent).toContain("A saved run"));
  fireEvent(window, new StorageEvent("storage", {key: legacySubmissionKey(scope)}));
  expect(screen.getByRole("status").textContent).toContain("view cleared"); expect(fetcher).toHaveBeenCalledTimes(2);
});
it("does not fetch or replace a missing or unreadable original record", async () => {
  const fetcher = vi.fn<ReceiptFetch>();
  const {button} = setup(fetcher, vi.fn(() => {throw Error("storage denied");}));
  fireEvent.click(button); await waitFor(() => expect(button.getAttribute("aria-busy")).toBe("false"));
  expect(fetcher).not.toHaveBeenCalled(); expect(screen.getByRole("status").textContent).toContain("could not be verified");
});
it("releases a stuck read guard on local deadline but cannot expose its late result", async () => {
  vi.useFakeTimers(); const pending = deferred<Response>();
  const {button, fetcher} = setup(vi.fn<ReceiptFetch>().mockReturnValueOnce(pending.promise));
  fireEvent.click(button); await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
  expect(button.getAttribute("aria-busy")).toBe("false"); expect(screen.getByRole("status").textContent).toContain("timed out");
  await act(async () => pending.resolve(receipt())); expect(fetcher).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("status").textContent).toContain("timed out");
});
it.each([null, "{}", "[]", '{"id":42,"signature":"bad"}', JSON.stringify({id, signature: "a".repeat(64), extra: 1})])
("holds absent/malformed legacy records without changing them: %s", value => {
  const storage = {getItem: () => value};
  if (value === null) expect(readLegacyPending(storage, scope)).toBeNull();
  else expect(() => readLegacyPending(storage, scope)).toThrow();
});
it("uses exact owner aliases and never reads another public account's key", () => {
  expect(legacySubmissionKey({account: "owner", workspace: "default", identity: "owner/default", header: "default"})).toBe("cutline.pending-create.v1");
  expect(legacySubmissionKey({account: "owner", workspace: "default", identity: "owner/default", header: "owner/default"})).toBe("cutline.pending-create.v1");
  expect(legacySubmissionKey(scope)).not.toBe(legacySubmissionKey({...scope, account: "account_b", header: "account_b/default", identity: "account_b/default"}));
});
it("requires unique trusted bootstrap fields and rejects owner shorthand for public members", () => {
  document.head.innerHTML = '<meta name="create-receipt-account" content="account_a"><meta name="create-receipt-workspace" content="default"><meta name="create-receipt-scope" content="account_a/default">';
  expect(receiptScopeFromDocument(document)).toEqual(scope);
  document.head.innerHTML += '<meta name="create-receipt-account" content="account_b">';
  expect(() => receiptScopeFromDocument(document)).toThrow(ReceiptScopeChanged);
  document.head.innerHTML = '<meta name="create-receipt-account" content="account_a"><meta name="create-receipt-workspace" content="default"><meta name="create-receipt-scope" content="default">';
  expect(() => receiptScopeFromDocument(document)).toThrow(ReceiptScopeChanged);
});
it.each([{}, [], {workspace_scope: scope.header}, {workspace_scope: [scope.header], active: "default"}, {workspace_scope: scope.header, active: "other"}])
("holds malformed or mismatched current authority without displaying receipt: %j", async value => {
  await expect(verifyCurrentReceiptScope(scope, new AbortController().signal, async () => json(value))).rejects.toThrow();
});
