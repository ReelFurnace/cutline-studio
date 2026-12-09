import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import type { PageContext } from "../src/contract";

export interface FixtureResponse { status: number; headers: Record<string, string>; body: Record<string, unknown> }
// npm runs this package's scripts from frontend/. Avoid Vite's URL transform,
// which intentionally rewrites browser-facing new URL(..., import.meta.url).
const root = resolve(process.cwd(), "..");
const captured = JSON.parse(execFileSync("python", ["tests/frontend_fixture.py"], {cwd: root, encoding: "utf8", timeout: 30_000,
  maxBuffer: 2 * 1024 * 1024}).toString()) as {history: FixtureResponse; views: Record<string, FixtureResponse>};
export const history = captured.history;
export function fixture(name: string): FixtureResponse {
  const value = captured.views[name]; if (!value) throw new Error("Unknown fixture"); return structuredClone(value);
}
export function context(job = ""): PageContext {
  return Object.freeze({account: "owner", workspace: "default", header: "default", identity: "owner/default", job});
}
export function response(value: FixtureResponse): Response {
  return new Response(JSON.stringify(value.body), {status: value.status, headers: value.headers});
}
