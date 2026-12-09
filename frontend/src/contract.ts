/** A bounded display projection. This never authorizes a plan or a purchase. */
export const API_VERSION = "cutline.api.v3";
export const JOB = /^director_job_[a-f0-9]{32}$/;
const ID = /^[a-z][a-z0-9_-]{0,63}$/;
const IDENTITY = /^[A-Za-z0-9_-]{1,100}$/;

export class ReadError extends Error {}
export class ScopeChanged extends ReadError {}
export interface Scope { readonly account: string; readonly workspace: string; readonly header: string; readonly identity: string }
export interface PageContext extends Scope { readonly job: string }
export interface Issue { code: string; message: string; path: string; action: string }
export interface Policy { minimum: number | null; target: number; maximum: number }
export interface Placement { id: string; source: string; start: number; duration: number }
export interface Manifest {
  revision: string; duration: number;
  scenes: { id: string; description: string; events: string[] }[];
  events: { id: string; description: string }[];
  shots: { id: string; scene: string; purpose: string; prompt: string; repeat: string | null;
    states: { entity: string; start: string; end: string; reason: string | null }[] }[];
  audio: { id: string; kind: "narration" | "silence"; text: string }[];
  video: Placement[]; sound: Placement[];
}
export interface Review {
  job: string; state: string; sourceRevision: string; sourceDigest: string;
  brief: string; factualMode: "fiction" | "nonfiction"; policy: Policy; manifest: Manifest | null;
  sources: { id: string; title: string; text: string; url: string | null }[];
  claims: { id: string; statement: string; basis: string; sources: string[]; events: string[] }[];
  issues: Issue[]; attempts: { number: number; recorded: boolean; issues: Issue[] }[];
}
export interface History { jobs: { id: string; request: string; created: number }[] }

function fail(): never { throw new ReadError("The saved data has an unsupported or incomplete display contract. Use the original plan review to inspect its history."); }
function object(value: unknown): Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) fail();
  return value as Record<string, unknown>;
}
function text(value: unknown, max = 8192): string {
  if (typeof value !== "string" || value.length > 2 * max) fail();
  // The manifest schema measures Unicode code points, not UTF-16 code units.
  if (value.length > max && [...value].length > max) fail();
  return value;
}
function identifier(value: unknown, pattern = ID): string { const found = text(value, 128); if (!pattern.test(found)) fail(); return found; }
function integer(value: unknown, min = 0, max = 1800): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < min || value > max) fail();
  return value;
}
function bool(value: unknown): boolean { if (typeof value !== "boolean") fail(); return value; }
function list<T>(value: unknown, max: number, parse: (entry: unknown) => T): T[] {
  if (!Array.isArray(value) || value.length > max) fail();
  return value.map(parse);
}
function nullableText(value: unknown, max = 2000): string | null { return value === null ? null : text(value, max); }
function ids(value: unknown, max = 64): string[] { return list(value, max, item => identifier(item)); }
function unique<T>(items: T[], key: (entry: T) => string): T[] {
  if (new Set(items.map(key)).size !== items.length) fail();
  return items;
}
function issue(value: unknown): Issue {
  const row = object(value);
  return {code: text(row.code, 128), message: text(row.message), path: text(row.path, 1024), action: text(row.action)};
}
// Up to three findings per claim, three brief mismatches, and correction exhaustion.
function issues(value: unknown): Issue[] { return list(value, 64 * 3 + 4, issue); }
function assertScope(value: unknown, scope: Scope): void {
  const row = object(value);
  if (row.account_id !== scope.account || row.workspace_id !== scope.workspace) {
    throw new ScopeChanged("The saved response belongs to a different account or workspace. Open this inspector again from the current workspace.");
  }
}
function envelope(row: Record<string, unknown>, scope: Scope): void {
  if (row.api_version !== API_VERSION || row.provider_dispatch_authorized !== false || row.production_qualified !== false) fail();
  assertScope(row.scope, scope);
}
function policy(value: unknown): Policy {
  const row = object(value);
  const result = {minimum: row.minimum_frames === null ? null : integer(row.minimum_frames, 450),
    target: integer(row.target_frames, 450), maximum: integer(row.maximum_frames, 450)};
  if (result.target > result.maximum || (result.minimum !== null && result.minimum > result.target)) fail();
  return result;
}
function placements(value: unknown, key: "shot_id" | "audio_id", sources: string[], duration: number): Placement[] {
  const rows = unique(list(value, key === "shot_id" ? 24 : 32, entry => {
    const row = object(entry);
    integer(row.source_in_frame);
    return {id: identifier(row.id), source: identifier(row[key]), start: integer(row.start_frame), duration: integer(row.duration_frames, 1)};
  }), entry => entry.id).sort((a, b) => a.start - b.start);
  let end = 0;
  for (const row of rows) { if (row.start !== end || !sources.includes(row.source)) fail(); end += row.duration; }
  if (end !== duration || rows.length !== sources.length || new Set(rows.map(row => row.source)).size !== sources.length) fail();
  return rows;
}
function manifest(value: unknown): Manifest {
  const row = object(value), timeline = object(row.timeline);
  if (row.schema_version !== "cutline.v3" || row.stage !== "draft") fail();
  const duration = integer(timeline.duration_frames, 450);
  const events = unique(list(row.events, 64, item => { const entry = object(item); return {id: identifier(entry.id), description: text(entry.description)}; }), entry => entry.id);
  const scenes = unique(list(row.scenes, 16, item => {
    const entry = object(item), eventIDs = ids(entry.event_ids);
    if (eventIDs.length === 0 || eventIDs.some(id => !events.some(event => event.id === id))) fail();
    return {id: identifier(entry.id), description: text(entry.description), events: eventIDs};
  }), entry => entry.id);
  const shots = unique(list(row.shots, 24, item => {
    const entry = object(item), scene = identifier(entry.scene_id);
    if (!scenes.some(found => found.id === scene)) fail();
    return {id: identifier(entry.id), scene, purpose: text(entry.purpose, 2000), prompt: text(entry.prompt), repeat: nullableText(entry.repeat_reason),
      states: list(entry.entity_states, 64, itemState => {
        const state = object(itemState);
        return {entity: identifier(state.entity_id), start: text(state.start_state, 2000), end: text(state.end_state, 2000), reason: nullableText(state.change_reason)};
      })};
  }), entry => entry.id);
  const audio = unique(list<Manifest["audio"][number]>(row.audio, 32, item => {
    const entry = object(item), kind = entry.kind;
    if (kind !== "narration" && kind !== "silence") fail();
    return {id: identifier(entry.id), kind, text: text(entry.text, 16000)};
  }), entry => entry.id);
  return {revision: identifier(row.revision_id), duration, scenes, events, shots, audio,
    video: placements(timeline.video, "shot_id", shots.map(item => item.id), duration),
    sound: placements(timeline.audio, "audio_id", audio.map(item => item.id), duration)};
}

export function contextFromDocument(document: Document): PageContext {
  const meta = (name: string): string => document.querySelector<HTMLMetaElement>(`meta[name="inspector-${name}"]`)?.content ?? "";
  const account = identifier(meta("account"), IDENTITY), workspace = identifier(meta("workspace"), IDENTITY);
  const header = meta("scope"), identity = `${account}/${workspace}`, job = meta("job");
  if (![workspace, identity].includes(header) || (job !== "" && !JOB.test(job))) fail();
  return Object.freeze({account, workspace, header, identity, job});
}

export function parseHistory(value: unknown, scope: Scope): History {
  const row = object(value); envelope(row, scope);
  if (row.schema_version !== "cutline.director-journal.v1" || row.provider_requests !== 0) fail();
  return {jobs: unique(list(row.jobs, 64, item => {
    const entry = object(item);
    return {id: identifier(entry.id, JOB), request: text(entry.request_id, 128), created: integer(entry.created, 0, 9_000_000_000)};
  }), item => item.id)};
}

export function parseReview(value: unknown, scope: Scope, job: string): Review {
  const row = object(value); envelope(row, scope);
  if (row.job_id !== job || row.source_reviewed !== false) fail();
  const review = object(row.review), brief = object(review.brief), state = text(row.state, 64);
  if (!["valid_draft", "rejected", "invalid_request", "uncertain", "policy_hold", "ready_to_resume", "queued"].includes(state)
      || review.source_support !== "unverified" || review.response_source !== "offline_import"
      || review.response_provenance !== "caller_supplied" || review.newly_model_generated !== false) fail();
  const factualMode = brief.factual_mode;
  if (factualMode !== "fiction" && factualMode !== "nonfiction") fail();
  const projected = review.manifest === null ? null : manifest(review.manifest);
  if (state === "valid_draft" && projected === null) fail();
  return {job, state, sourceRevision: identifier(row.source_context_revision_id, /^source_context_[a-f0-9]{32}$/),
    sourceDigest: identifier(row.source_context_sha256, /^[a-f0-9]{64}$/), brief: text(brief.brief), factualMode,
    policy: policy(brief.duration_policy), manifest: projected,
    sources: unique(list(review.sources, 8, value => {
      const source = object(value);
      return {id: identifier(source.id), title: text(source.title, 2048), text: text(source.text, 65536), url: nullableText(source.url, 2048)};
    }), entry => entry.id),
    claims: unique(list(review.claims, 64, value => {
      const claim = object(value), basis = text(claim.basis, 64);
      if (!["supplied_fact", "supported_claim", "inference"].includes(basis)) fail();
      return {id: identifier(claim.id), statement: text(claim.statement, 2048), basis, sources: ids(claim.source_ids, 8), events: ids(claim.event_ids)};
    }), entry => entry.id),
    issues: issues(review.issues), attempts: list(review.attempts, 3, value => {
      const attempt = object(value); return {number: integer(attempt.number, 1, 3), recorded: bool(attempt.response_recorded), issues: issues(attempt.issues)};
    })};
}

export function scopedLink(scope: Scope, path: string): string {
  if (!/^\/(?:plan-inspector|director)(?:\/director_job_[a-f0-9]{32})?$/.test(path)) fail();
  return `${path}?${new URLSearchParams({workspace_scope: scope.header, review_scope: scope.identity})}`;
}
