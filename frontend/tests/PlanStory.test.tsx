import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import { StrictMode } from "react";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { PlanStory, formatFrameDuration } from "../src/PlanStory";
import { PlanInspector } from "../src/PlanInspector";
import { parseReview, type PageContext, type Manifest } from "../src/contract";
import { createPlanReads, type Fetch } from "../src/read-client";

interface Fixture {status: number; headers: Record<string, string>; body: Record<string, unknown>}
const captures = JSON.parse(execFileSync(process.env.CUTLINE_FIXTURE_PYTHON ?? "python",
  ["tests/plan_story_fixture.py"], {cwd: resolve(process.cwd(), ".."), encoding: "utf8", timeout: 30_000,
    maxBuffer: 2 * 1024 * 1024})) as {empty: Fixture; views: Record<string, Fixture>};
function fixture(name: string): Fixture {
  const found = captures.views[name]; if (!found) throw Error("Missing actual fixture");
  return structuredClone(found);
}
function page(saved?: Fixture): PageContext {
  return Object.freeze({account: "owner", workspace: "default", identity: "owner/default", header: "default",
    job: saved ? String(saved.body.job_id) : ""});
}
function manifest(name: string): Manifest {
  const saved = fixture(name), context = page(saved);
  const value = parseReview(saved.body, context, context.job).manifest;
  if (!value) throw Error("Fixture is not a displayable manifest");
  return value;
}
function mountInspector(saved: Fixture) {
  const context = page(saved);
  const fetcher = vi.fn<Fetch>(async () => new Response(JSON.stringify(saved.body), {status: saved.status, headers: saved.headers}));
  return {...render(<PlanInspector context={context} reads={createPlanReads(context, fetcher)}/>), fetcher};
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it.each([["two", 2, 1], ["four", 4, 1], ["seven", 7, 4]] as const)(
  "renders actual %s-shot graph identities and distinct real scene count", (name, shotCount, sceneCount) => {
    const value = manifest(name);
    const {container} = render(<PlanStory manifest={value}/>);
    expect(value.video).toHaveLength(shotCount);
    expect(new Set(value.video.map(p => p.duration)).size).toBeGreaterThan(1);
    expect(container.querySelectorAll("[data-scene]")).toHaveLength(sceneCount);
    expect(container.querySelectorAll("[data-event]")).toHaveLength(value.events.length);
    expect(container.querySelectorAll("[data-shot]")).toHaveLength(shotCount);
    expect([...container.querySelectorAll("[data-shot-placement]")].map(p => p.getAttribute("data-shot-placement")))
      .toEqual(value.video.map(p => p.id));
    expect([...container.querySelectorAll("[data-shot]")].map(p => p.getAttribute("data-shot"))).toEqual(value.video.map(p => p.source));
    for (const scene of value.scenes) {
      const item = container.querySelector(`[data-scene="${scene.id}"]`)!;
      expect(item.textContent).toContain(scene.id);
      expect([...item.querySelectorAll("[data-scene-event]")].map(p => p.getAttribute("data-scene-event"))).toEqual(scene.events);
    }
    for (const event of value.events) {
      const item = container.querySelector(`[data-event="${event.id}"]`)!;
      expect(item.textContent).toContain(event.id); expect(item.textContent).toContain(event.description);
    }
    for (const placement of value.video) {
      const shot = value.shots.find(s => s.id === placement.source)!;
      const item = container.querySelector(`[data-shot-placement="${placement.id}"]`)!;
      expect(item.textContent).toContain(shot.id); expect(item.textContent).toContain(placement.id);
      expect(item.textContent).toContain(shot.scene); expect(item.textContent).toContain(shot.purpose);
      expect(item.textContent).toContain(shot.prompt);
      expect(item.textContent).toContain("Shot length: " + formatFrameDuration(placement.duration));
      expect(item.textContent).toContain(formatFrameDuration(placement.start) + " → " + formatFrameDuration(placement.start + placement.duration));
    }
  });

it.each(["four", "seven"])("preserves independent %s-shot narration intervals and crossings, including silent cuts", name => {
  const value = manifest(name);
  const {container} = render(<PlanStory manifest={value}/>);
  expect([...container.querySelectorAll("[data-audio-placement]")].map(p => p.getAttribute("data-audio-placement")))
    .toEqual(value.sound.map(p => p.id));
  for (const placement of value.sound) {
    const source = value.audio.find(s => s.id === placement.source)!;
    const item = container.querySelector(`[data-audio-placement="${placement.id}"]`)!;
    const cuts = value.video.filter(s => s.start > placement.start && s.start < placement.start + placement.duration).length;
    expect(item.textContent).toContain(source.id); expect(item.textContent).toContain(placement.id);
    expect(item.textContent).toContain(`Crosses ${cuts} visual ${cuts === 1 ? "cut" : "cuts"}`);
    expect(item.textContent).toContain(source.kind === "silence" ? "An explicit silent placement" : source.text);
  }
  expect(container.textContent).toContain("actual media still needs measurement");
  expect(container.querySelectorAll("audio,video")).toHaveLength(0);
});

it("does not invent narration for the actual unequal two-shot all-silence plan", () => {
  const value = manifest("two");
  const {container} = render(<PlanStory manifest={value}/>);
  expect(value.video.map(p => p.duration)).toEqual([210, 240]);
  expect(screen.getByRole("heading", {name: "Intentional silence"})).toBeTruthy();
  expect(screen.queryByRole("heading", {name: "Narration"})).toBeNull();
  expect(container.textContent).toContain("Crosses 1 visual cut.");
  expect(container.querySelectorAll("[data-audio]")).toHaveLength(1);
});

it("retains declared continuity transformations instead of claiming visual consistency was verified", () => {
  const value = manifest("transformation");
  const {container} = render(<PlanStory manifest={value}/>);
  const changed = value.shots.flatMap(shot => shot.states).find(state => state.reason !== null)!;
  expect(changed).toBeTruthy();
  expect(container.textContent).toContain(changed.start);
  expect(container.textContent).toContain(changed.end);
  expect(container.textContent).toContain(changed.reason);
});

it("renders service-accepted scene/event/purpose markup literally without links or active elements", () => {
  const {container} = render(<PlanStory manifest={manifest("literal_text")}/>);
  expect(container.textContent).toContain('<img src="https://example.invalid/shot"');
  expect(container.textContent).toContain("<iframe>scene</iframe>");
  expect(container.textContent).toContain("<script>event</script>");
  expect(container.querySelectorAll("img,iframe,script,a,video,audio")).toHaveLength(0);
});

it("is pure under StrictMode and remount and does not mutate its validated input", () => {
  const value = manifest("seven"), before = JSON.stringify(value);
  const fetch = vi.spyOn(globalThis, "fetch"), uuid = vi.spyOn(crypto, "randomUUID");
  const set = vi.spyOn(Storage.prototype, "setItem"), get = vi.spyOn(Storage.prototype, "getItem");
  const first = render(<StrictMode><PlanStory manifest={value}/></StrictMode>);
  first.unmount(); render(<PlanStory manifest={value}/>);
  expect(JSON.stringify(value)).toBe(before);
  expect(fetch).not.toHaveBeenCalled(); expect(uuid).not.toHaveBeenCalled();
  expect(set).not.toHaveBeenCalled(); expect(get).not.toHaveBeenCalled();
});

it.each(["rejected", "uncertain", "policy_hold", "queued"])("composes truthful real-service %s evidence without a generated success", async name => {
  const saved = fixture(name);
  expect(saved.body.state).toBe(name);
  const context = page(saved), value = parseReview(saved.body, context, context.job);
  const {container, fetcher} = mountInspector(saved);
  await screen.findByRole("heading", {name: "Saved plan"});
  expect(screen.getByText(name, {selector:"dd"})).toBeTruthy();
  expect(screen.getByText(/held, rejected or incomplete/)).toBeTruthy();
  if (value.manifest === null) expect(screen.getByRole("heading", {name:"Structured plan unavailable"})).toBeTruthy();
  for (const issue of value.issues) expect(container.textContent).toContain(issue.code);
  for (const attempt of value.attempts) expect(container.textContent).toContain(`Attempt ${attempt.number}: ${attempt.recorded ? "response recorded" : "response uncertain"}`);
  expect(screen.getAllByRole("button").map(b => b.textContent)).toEqual(["Refresh saved evidence"]);
  expect(fetcher).toHaveBeenCalledOnce();
  expect(container.textContent).not.toContain("private-story-fixture-marker");
  expect(container.textContent).toContain("creative acceptance and production qualification are not established");
});

it("shows actual empty saved history without selecting or creating a plan", async () => {
  const saved = structuredClone(captures.empty), context = page();
  const fetcher = vi.fn<Fetch>(async () => new Response(JSON.stringify(saved.body), {status:saved.status,headers:saved.headers}));
  render(<PlanInspector context={context} reads={createPlanReads(context, fetcher)}/>);
  await screen.findByText("No imported plans are saved in this workspace.");
  expect(screen.queryByRole("heading", {name:"Shot coverage"})).toBeNull();
  expect(fetcher).toHaveBeenCalledOnce();
  expect(fetcher.mock.calls[0]![1]?.method).toBe("GET");
});

it.each([["four", "Disabled"], ["minimum", "15.00 s (450 frames)"]])("keeps actual %s minimum, target and maximum distinct", async (name, minimum) => {
  mountInspector(fixture(name));
  await screen.findByRole("heading", {name:"Saved plan"});
  const facts = screen.getByRole("heading", {name:"Saved plan"}).parentElement!;
  const terms = [...facts.querySelectorAll("dt")];
  const value = (term: string) => terms.find(e => e.textContent === term)!.nextElementSibling!.textContent;
  expect(value("Optional minimum")).toBe(minimum);
  expect(value("Preferred length")).toBe("30.00 s (900 frames)");
  expect(value("Maximum")).toBe("60.00 s (1800 frames)");
  expect(within(facts).getByText(/Source digest/)).toBeTruthy();
});

it("preserves the saved intentional-return reason, not a generic repetition warning", () => {
  const value = manifest("return_motif");
  const {container} = render(<PlanStory manifest={value}/>);
  const repeated = value.shots.find(shot => shot.repeat !== null)!;
  expect(repeated).toBeTruthy();
  expect(container.textContent).toContain("Intentional return: " + repeated.repeat);
});
