import { describe, expect, it, vi } from "vitest";
import { MAX_COMMAND_BYTES, PendingCommandJournal, pendingJournalKey, type JournalStorage, type PendingCommand } from "../src/pending-command";
import type { Scope } from "../src/contract";

const scope: Scope = Object.freeze({ account: "alice", workspace: "science", header: "alice/science", identity: "alice/science" });
const command: PendingCommand = Object.freeze({
  requestId: "original-1", path: "/api/v3/director/jobs",
  body: '{  "request_id": "original-1", "api_version": "cutline.api.v3", "brief": "月 😀", "optional": null, "value": 1e2 }\n'
});
function memory() {
  const entries = new Map<string, string>();
  const storage = {
    getItem: vi.fn((key: string): string | null => entries.get(key) ?? null),
    setItem: vi.fn((key: string, value: string): void => { entries.set(key, value); })
  } satisfies JournalStorage;
  return { entries, storage };
}
function open(storage: JournalStorage, selected = scope, legacyKeys: readonly string[] = []) {
  return new PendingCommandJournal(storage, selected, "director", legacyKeys);
}
const key = pendingJournalKey(scope, "director");

describe("pending command custody foundation", () => {
  it("does not read/write or create identities in the constructor", () => {
    const { storage } = memory();
    open(storage);
    expect(storage.getItem).not.toHaveBeenCalled();
    expect(storage.setItem).not.toHaveBeenCalled();
  });
  it("hydration/remount never writes, fetches, or allocates IDs", () => {
    const { storage } = memory();
    const fetch = vi.spyOn(globalThis, "fetch");
    const uuid = vi.spyOn(globalThis.crypto, "randomUUID");
    const journal = open(storage);
    expect(journal.hydrate()).toEqual({ state: "empty" });
    journal.hydrate();
    open(storage).hydrate();
    expect(storage.setItem).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
    expect(uuid).not.toHaveBeenCalled();
  });
  it("retains exact serialized UTF-8 text, spacing, null and numeric notation through remount", () => {
    const { storage } = memory();
    const journal = open(storage);
    expect(journal.stage(command)).toEqual({ state: "pending", command });
    const result = open(storage).hydrate();
    expect(result).toEqual({ state: "pending", command });
    if (result.state !== "pending") throw Error("not pending");
    expect(new TextEncoder().encode(result.command.body)).toEqual(new TextEncoder().encode(command.body));
    expect(Object.isFrozen(result.command)).toBe(true);
    expect(storage.setItem).toHaveBeenCalledTimes(1);
  });
  it("does not replace original bytes or ID after edits, lost ACK, repeated actions or reload", () => {
    const { storage } = memory();
    const journal = open(storage);
    journal.stage(command);
    const edited = { ...command, requestId: "new-id", body: '{"request_id":"new-id","brief":"edited"}' };
    expect(journal.stage(edited)).toEqual({ state: "pending", command });
    expect(open(storage).stage(edited)).toEqual({ state: "pending", command });
    expect(storage.setItem).toHaveBeenCalledTimes(1);
  });
  it("does not interpret generic conflicts, feature toggles, or ACKs as replacement authority", () => {
    const { storage } = memory();
    const journal = open(storage);
    journal.stage(command);
    // No settle/ACK/clear API exists. Feature disabled/re-enabled is remount only.
    journal.invalidate();
    expect(open(storage).hydrate()).toEqual({ state: "pending", command });
    expect(Object.getOwnPropertyNames(PendingCommandJournal.prototype).sort())
      .toEqual(["constructor", "hydrate", "invalidate", "snapshot", "stage"].sort());
  });
  it("copies and freezes input instead of retaining mutable caller objects", () => {
    const { storage } = memory();
    const mutable = { ...command };
    const journal = open(storage);
    journal.stage(mutable);
    mutable.body = "{}";
    mutable.requestId = "changed";
    expect(journal.snapshot()).toEqual({ state: "pending", command });
  });
  it.each(["requestId", "body", "path"])("rejects invalid %s before storage write", field => {
    const { storage } = memory();
    const journal = open(storage);
    expect(() => journal.stage({ ...command, [field]: "" })).toThrow();
    expect(storage.setItem).not.toHaveBeenCalled();
    expect(journal.snapshot()).toEqual({ state: "empty" });
  });
  it.each([
    '{"request_id":"different"}',
    "null", "[]", "not-json",
    '{"request_id":"original-1","bad":"\ud800"}',
    '{"request_id":"original-1","big":"' + "月".repeat(MAX_COMMAND_BYTES / 2) + '"}'
  ])("rejects identity/type/UTF-8/size-invalid body without a write", body => {
    const { storage } = memory();
    expect(() => open(storage).stage({ ...command, body })).toThrow();
    expect(storage.setItem).not.toHaveBeenCalled();
  });
  it.each(["https://elsewhere.test/api/jobs", "//evil/api/jobs", "/api/../admin", "/api/jobs?x=1"])
  ("rejects external or ambiguous path %s", path => {
    const { storage } = memory();
    expect(() => open(storage).stage({ ...command, path })).toThrow();
    expect(storage.setItem).not.toHaveBeenCalled();
  });
  it("holds and preserves visible command when setItem throws (quota/denied)", () => {
    const { storage } = memory();
    storage.setItem.mockImplementation(() => { throw new DOMException("Quota", "QuotaExceededError"); });
    const journal = open(storage);
    expect(journal.stage(command)).toEqual({ state: "held", reason: "storage-unavailable", command });
    journal.hydrate(); journal.stage({ ...command, requestId: "replacement" });
    expect(journal.snapshot()).toEqual({ state: "held", reason: "storage-unavailable", command });
    expect(storage.setItem).toHaveBeenCalledTimes(1);
  });
  it("holds after a write succeeds but readback fails without losing the held command", () => {
    const { storage, entries } = memory();
    storage.setItem.mockImplementation((k, v) => {
      entries.set(k, v);
      storage.getItem.mockImplementation(() => { throw Error("unavailable"); });
    });
    const journal = open(storage);
    expect(journal.stage(command)).toEqual({ state: "held", reason: "storage-unavailable", command });
    expect(entries.get(key)).toContain("original-1");
  });
  it("holds when storage silently drops a write", () => {
    const { storage } = memory();
    storage.setItem.mockImplementation(() => undefined);
    expect(open(storage).stage(command)).toEqual({ state: "held", reason: "storage-changed", command });
  });
  it("never writes after unavailable initial storage", () => {
    const { storage } = memory();
    storage.getItem.mockImplementation(() => { throw Error("denied"); });
    expect(open(storage).stage(command)).toEqual({ state: "held", reason: "storage-unavailable", command: null });
    expect(storage.setItem).not.toHaveBeenCalled();
  });
  it("ignores late actions on the invalidated original scope and hides old private state", () => {
    const { storage } = memory();
    const old = open(storage);
    old.stage(command); old.invalidate();
    expect(old.snapshot()).toEqual({ state: "inactive" });
    expect(old.hydrate()).toEqual({ state: "inactive" });
    expect(old.stage(command)).toEqual({ state: "inactive" });
    const other = { account: "bob", workspace: "science", header: "bob/science", identity: "bob/science" };
    expect(open(storage, other).hydrate()).toEqual({ state: "empty" });
    expect(open(storage).hydrate()).toEqual({ state: "pending", command });
    expect(storage.setItem).toHaveBeenCalledTimes(1);
  });
  it("separates workspace as well as account", () => {
    const { storage } = memory();
    open(storage).stage(command);
    expect(open(storage, { ...scope, workspace: "history", header: "alice/history", identity: "alice/history" }).hydrate())
      .toEqual({ state: "empty" });
  });
  it("a second instance sees the original rather than overwriting it", () => {
    const { storage } = memory();
    const first = open(storage), second = open(storage);
    first.stage(command);
    expect(second.stage(command)).toEqual({ state: "pending", command });
    expect(storage.setItem).toHaveBeenCalledTimes(1);
  });
  it("a stale empty instance holds after another instance stages a command", () => {
    const { storage } = memory();
    const first = open(storage), second = open(storage);
    first.hydrate(); second.stage(command);
    expect(first.stage(command)).toEqual({ state: "held", reason: "storage-changed", command: null });
    expect(storage.setItem).toHaveBeenCalledTimes(1);
  });
  it("deletion by another handler cannot turn a previously held command into a new command", () => {
    const { storage, entries } = memory();
    const journal = open(storage);
    journal.stage(command); entries.delete(key);
    expect(journal.stage(command)).toEqual({ state: "held", reason: "storage-changed", command });
    expect(storage.setItem).toHaveBeenCalledTimes(1);
  });
  it.each(["{bad", "null", "[]", '{"version":99}', "x".repeat(2 * MAX_COMMAND_BYTES + 4097)])
  ("keeps corrupt/unknown/oversize storage untouched", raw => {
    const { storage, entries } = memory();
    entries.set(key, raw);
    expect(open(storage).stage(command)).toEqual({ state: "held", reason: "invalid-record", command: null });
    expect(entries.get(key)).toBe(raw);
    expect(storage.setItem).not.toHaveBeenCalled();
  });
  it("rejects a foreign identity at the right storage key without exposing its body", () => {
    const { storage, entries } = memory();
    open(storage).stage(command);
    const stored = JSON.parse(entries.get(key)!);
    stored.scope.account = "bob"; stored.scope.identity = "bob/science"; stored.scope.header = "bob/science";
    entries.set(key, JSON.stringify(stored));
    expect(open(storage).hydrate()).toEqual({ state: "held", reason: "invalid-record", command: null });
  });
  it("rejects duplicate journal envelope keys rather than normalizing them", () => {
    const { storage, entries } = memory();
    open(storage).stage(command);
    entries.set(key, entries.get(key)!.replace('{"version":1,', '{"version":0,"version":1,'));
    expect(open(storage).hydrate()).toEqual({ state: "held", reason: "invalid-record", command: null });
  });
  it.each([
    '{"id":"original-1","signature":"' + "a".repeat(64) + '"}',
    '{"version":1,"pending":{"body":"exact old bytes"}}',
    "{unreadable", ""
  ])("retains legacy records under the old handler, never fabricates body from Create signature", raw => {
    const { storage, entries } = memory();
    const legacy = "cutline.pending-create.v1:alice/science";
    entries.set(legacy, raw);
    const journal = open(storage, scope, [legacy]);
    expect(journal.hydrate()).toEqual({ state: "held", reason: "legacy-handler-required", command: null });
    expect(journal.stage(command)).toEqual({ state: "held", reason: "legacy-handler-required", command: null });
    expect(entries.get(legacy)).toBe(raw);
    expect(storage.setItem).not.toHaveBeenCalled();
  });
  it("also checks legacy storage before a later explicit action", () => {
    const { storage, entries } = memory();
    const legacy = "cutline.director-ui.v1:alice/science";
    const journal = open(storage, scope, [legacy]);
    journal.hydrate(); entries.set(legacy, "{}");
    expect(journal.stage(command)).toEqual({ state: "held", reason: "legacy-handler-required", command: null });
    expect(storage.setItem).not.toHaveBeenCalled();
  });
});
