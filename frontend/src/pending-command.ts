import type { Scope } from "./contract";

/**
 * Custody only, not a transport or server-authority interpreter.
 * Use tab-local sessionStorage. localStorage is NOT supported: its read/write
 * pair is not an atomic cross-tab claim. No method fetches, makes IDs or clears.
 */
export interface JournalStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}
export interface PendingCommand {
  readonly requestId: string;
  /** Already serialized request text. Never stringify a parsed copy for replay. */
  readonly body: string;
  readonly path: string;
}
interface RecordV1 {
  readonly version: 1;
  readonly scope: Scope;
  readonly command: PendingCommand;
}
export type HoldReason = "storage-unavailable" | "storage-changed" | "invalid-record" | "legacy-handler-required";
export type JournalView =
  | Readonly<{ state: "empty" }>
  | Readonly<{ state: "pending"; command: PendingCommand }>
  | Readonly<{ state: "held"; reason: HoldReason; command: PendingCommand | null }>
  | Readonly<{ state: "inactive" }>;
export const MAX_COMMAND_BYTES = 768 * 1024;
const MAX_RECORD_CHARS = 2 * MAX_COMMAND_BYTES + 4096;
const ID = /^[A-Za-z0-9_-]{1,128}$/;
const SCOPE_ID = /^[A-Za-z0-9_-]{1,100}$/;
const SLOT = /^[a-z][a-z0-9_-]{0,63}$/;

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw Error("Invalid journal object");
  return value as Record<string, unknown>;
}
function keys(value: Record<string, unknown>, expected: string[]): void {
  if (Object.keys(value).sort().join(",") !== expected.sort().join(",")) throw Error("Unexpected journal fields");
}
function parseScope(input: unknown): Scope {
  const s = object(input);
  keys(s, ["account", "workspace", "header", "identity"]);
  if (typeof s.account !== "string" || !SCOPE_ID.test(s.account)
    || typeof s.workspace !== "string" || !SCOPE_ID.test(s.workspace)
    || s.identity !== `${s.account}/${s.workspace}`
    || (s.header !== s.workspace && s.header !== s.identity)) throw Error("Invalid journal scope");
  return Object.freeze({ account: s.account, workspace: s.workspace, identity: s.identity, header: s.header });
}
function sameScope(a: Scope, b: Scope): boolean {
  return a.account === b.account && a.workspace === b.workspace && a.header === b.header && a.identity === b.identity;
}
function parseCommand(input: unknown): PendingCommand {
  const c = object(input);
  keys(c, ["requestId", "body", "path"]);
  if (typeof c.requestId !== "string" || !ID.test(c.requestId)
    || typeof c.body !== "string" || !c.body || c.body.length > MAX_COMMAND_BYTES
    || typeof c.path !== "string" || !/^\/api\/[A-Za-z0-9_/-]+$/.test(c.path)
    || c.path.includes("//") || c.path.length > 512) throw Error("Invalid command");
  const bytes = new TextEncoder().encode(c.body);
  if (bytes.length > MAX_COMMAND_BYTES || new TextDecoder().decode(bytes) !== c.body) throw Error("Invalid UTF-8 body");
  // Envelope coherence only. The existing endpoint validator still owns the
  // full payload schema (including duplicate-key/non-finite rejection).
  const body = object(JSON.parse(c.body) as unknown);
  if (body.request_id !== c.requestId) throw Error("Request identity mismatch");
  return Object.freeze({ requestId: c.requestId, body: c.body, path: c.path });
}
function parseRecord(raw: string, scope: Scope): RecordV1 {
  if (raw.length > MAX_RECORD_CHARS) throw Error("Journal too large");
  const r = object(JSON.parse(raw) as unknown);
  keys(r, ["version", "scope", "command"]);
  if (r.version !== 1) throw Error("Unsupported journal");
  const foundScope = parseScope(r.scope);
  if (!sameScope(foundScope, scope)) throw Error("Journal scope mismatch");
  const result: RecordV1 = Object.freeze({ version: 1, scope: foundScope, command: parseCommand(r.command) });
  // Our version has a unique envelope encoding. Reject edited/duplicate-key
  // envelopes instead of silently normalizing them. Body remains opaque text.
  if (JSON.stringify(result) !== raw) throw Error("Noncanonical journal envelope");
  return result;
}
export function pendingJournalKey(scope: Scope, slot: string): string {
  const s = parseScope(scope);
  if (!SLOT.test(slot)) throw Error("Invalid journal slot");
  return `cutline.pending-command.v1:${s.identity}:${slot}`;
}

/**
 * One instance per active account/workspace and command slot.
 * legacyKeys MUST be the existing page's scoped storage keys. Any old record
 * holds the new path, including Create signature-only entries: never synthesize
 * missing bytes. The original page handler remains the recovery path.
 *
 * This conservative foundation deliberately has no settle/delete/replace API.
 * A later reviewed, real-service-backed authority adapter must own that step.
 */
export class PendingCommandJournal {
  readonly #storage: JournalStorage;
  readonly #scope: Scope;
  readonly #key: string;
  readonly #legacyKeys: readonly string[];
  #loaded = false;
  #active = true;
  #raw: string | null = null;
  #command: PendingCommand | null = null;
  #hold: HoldReason | null = null;

  constructor(storage: JournalStorage, scope: Scope, slot: string, legacyKeys: readonly string[]) {
    this.#storage = storage;
    this.#scope = parseScope(scope);
    this.#key = pendingJournalKey(this.#scope, slot);
    if (!Array.isArray(legacyKeys) || legacyKeys.length > 8
      || legacyKeys.some(k => typeof k !== "string" || !k || k.length > 512 || k === this.#key)) {
      throw Error("Invalid legacy storage keys");
    }
    this.#legacyKeys = Object.freeze([...legacyKeys]);
  }

  /** Read-only, repeatable, and safe to call during hydration/remount. */
  hydrate(): JournalView {
    if (!this.#active || this.#hold) return this.snapshot();
    try {
      if (this.#legacyKeys.some(key => this.#storage.getItem(key) !== null)) {
        this.#hold = "legacy-handler-required";
        return this.snapshot();
      }
      const raw = this.#storage.getItem(this.#key);
      if (this.#loaded && raw !== this.#raw) {
        this.#hold = "storage-changed";
        return this.snapshot();
      }
      if (!this.#loaded) {
        // Do not expose an unvalidated or foreign-scope record as visible input.
        if (raw !== null) {
          let record: RecordV1;
          try { record = parseRecord(raw, this.#scope); }
          catch { this.#hold = "invalid-record"; return this.snapshot(); }
          this.#command = record.command;
        }
        this.#raw = raw;
        this.#loaded = true;
      }
    } catch { this.#hold = "storage-unavailable"; }
    return this.snapshot();
  }

  snapshot(): JournalView {
    if (!this.#active) return Object.freeze({ state: "inactive" });
    if (this.#hold) return Object.freeze({ state: "held", reason: this.#hold, command: this.#command });
    if (this.#command) return Object.freeze({ state: "pending", command: this.#command });
    return Object.freeze({ state: "empty" });
  }

  /**
   * Explicit action only. Caller supplies original ID and serialized text.
   * Returns custody state, NOT permission to send. Existing pending/held records
   * win over edited fields. Persistence and exact readback precede a pending result.
   */
  stage(input: PendingCommand): JournalView {
    const before = this.hydrate();
    if (before.state !== "empty") return before;
    const command = parseCommand(input); // Validation failure writes nothing.
    const raw = JSON.stringify({ version: 1, scope: this.#scope, command } satisfies RecordV1);
    this.#command = command; // Preserve these visible inputs even on quota denial.
    try {
      this.#storage.setItem(this.#key, raw);
      if (this.#storage.getItem(this.#key) !== raw) {
        this.#hold = "storage-changed";
      } else {
        this.#raw = raw;
      }
    } catch { this.#hold = "storage-unavailable"; }
    return this.snapshot();
  }

  /**
   * Call synchronously when shell scope/access changes or the page unmounts.
   * Old references cannot reveal their private state afterward. Stored bytes
   * remain under the original scope for a separately authenticated remount.
   */
  invalidate(): void {
    this.#active = false;
    this.#command = null;
  }
}
