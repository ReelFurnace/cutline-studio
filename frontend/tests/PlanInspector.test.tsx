import { StrictMode } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { PlanInspector } from "../src/PlanInspector";
import { parseReview, ScopeChanged, type Review } from "../src/contract";
import { createPlanReads, type Fetch, type PlanReads } from "../src/read-client";
import { context, fixture, history, response } from "./fixtures";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });
function mount(name: string, options: {strict?: boolean} = {}) {
  const saved = fixture(name), page = context(String(saved.body.job_id));
  const fetcher = vi.fn<Fetch>(async () => response(saved));
  const view = <PlanInspector context={page} reads={createPlanReads(page, fetcher)}/>;
  return {...render(options.strict ? <StrictMode>{view}</StrictMode> : view), saved, fetcher};
}

it.each([['two', 2], ['seven', 7]] as const)("displays actual saved %s coverage without a four-clip placeholder", async (name, count) => {
  const {container, saved, fetcher} = mount(name);
  await screen.findByRole("heading", {name: "Shot coverage"});
  const value = parseReview(saved.body, context(), String(saved.body.job_id));
  expect(container.querySelectorAll("[data-shot]")).toHaveLength(count);
  expect([...container.querySelectorAll("[data-shot]")].map(element => element.getAttribute("data-shot"))).toEqual(value.manifest!.video.map(row => row.source));
  expect(screen.getByText(/Source support is unverified/)).toBeTruthy();
  expect(screen.getAllByRole("button").map(button => button.textContent)).toEqual(["Refresh saved evidence"]);
  expect(fetcher).toHaveBeenCalledOnce();
});

it("shows unequal shot durations, cross-cut narration and declared silence from their separate placements", async () => {
  const {saved, container} = mount("seven");
  await screen.findByRole("heading", {name: "Shot coverage"});
  const value = parseReview(saved.body, context(), String(saved.body.job_id)), manifest = value.manifest!;
  expect(new Set(manifest.video.map(row => row.duration)).size).toBeGreaterThan(1);
  for (const row of manifest.video) expect(container.textContent).toContain(`Shot length: ${(row.duration / 30).toFixed(2)} s (${row.duration} frames)`);
  const crossing = manifest.sound.map(sound => manifest.video.filter(video => video.start > sound.start && video.start < sound.start + sound.duration).length);
  expect(Math.max(...crossing)).toBeGreaterThanOrEqual(3);
  expect(container.textContent).toContain(`Crosses ${Math.max(...crossing)} visual cuts`);
  expect(screen.getByRole("heading", {name: "Intentional silence"})).toBeTruthy();
});

it("keeps supplied markup as text and never follows source URLs", async () => {
  const {container, fetcher} = mount("untrusted_text");
  await screen.findByRole("heading", {name: "Supplied sources and claims"});
  expect(container.textContent).toContain('<img src="https://example.invalid/source"');
  expect(container.querySelectorAll("img,script,iframe")).toHaveLength(0);
  expect([...container.querySelectorAll("a")].every(anchor => anchor.getAttribute("href")?.startsWith("/"))).toBe(true);
  expect(fetcher).toHaveBeenCalledOnce();
});

it("retains rejection and uncertainty without presenting a generated scene or an approval action", async () => {
  mount("rejected");
  await screen.findByRole("heading", {name: "Structured plan unavailable"});
  expect(screen.getByText(/held, rejected or incomplete/)).toBeTruthy();
  expect(screen.getByText(/creative acceptance and production qualification are not established/)).toBeTruthy();
  expect(screen.queryByRole("heading", {name: "Shot coverage"})).toBeNull();
});

it("displays a valid draft with supplementary Unicode text within the manifest limit", async () => {
  mount("unicode");
  await screen.findByRole("heading", {name: "Shot coverage"});
  expect(screen.getByRole("heading", {name: "🎬".repeat(1001)})).toBeTruthy();
});

it("displays the complete retained findings after many claim failures", async () => {
  const {saved} = mount("many_findings");
  expect(saved.body.state).toBe("rejected");
  await screen.findByRole("heading", {name: "Structured plan unavailable"});
  expect(screen.getAllByText("CLAIM_REFERENCE")).toHaveLength(64);
  expect(screen.getByText("CORRECTION_EXHAUSTED")).toBeTruthy();
});

it("performs only GETs under StrictMode, reload-like remount and explicit refresh without touching pending saves", async () => {
  const saved = fixture("two"), page = context(String(saved.body.job_id));
  const fetcher = vi.fn<Fetch>(async () => response(saved)), storage = vi.spyOn(Storage.prototype, "setItem");
  const reads = createPlanReads(page, fetcher);
  const first = render(<StrictMode><PlanInspector context={page} reads={reads}/></StrictMode>);
  await screen.findByRole("heading", {name: "Shot coverage"});
  first.unmount();
  render(<PlanInspector context={page} reads={reads}/>);
  await screen.findByRole("heading", {name: "Shot coverage"});
  fireEvent.click(screen.getByRole("button", {name: "Refresh saved evidence"}));
  await screen.findByRole("heading", {name: "Shot coverage"});
  for (const [path, options] of fetcher.mock.calls) {
    expect(path).toBe(`/api/v3/director/jobs/${page.job}/review`); expect(options?.method).toBe("GET"); expect(options?.body).toBeUndefined();
  }
  expect(storage).not.toHaveBeenCalled();
});

it("ignores late reads after a scope-change result, clears the story, and focuses the error summary", async () => {
  const saved = fixture("two"), page = context(String(saved.body.job_id)), value = parseReview(saved.body, page, page.job);
  let finish: (value: Review) => void = () => { throw new Error("Read has not started"); };
  const review = vi.fn<PlanReads["review"]>().mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
    .mockRejectedValueOnce(new ScopeChanged("The active account changed."));
  render(<PlanInspector context={page} reads={{review, history: vi.fn()}}/>);
  await waitFor(() => expect(review).toHaveBeenCalledOnce());
  fireEvent.focus(window);
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("active account changed");
  await waitFor(() => expect(document.activeElement).toBe(alert));
  await act(async () => { finish(value); });
  expect(screen.queryByRole("heading", {name: "Shot coverage"})).toBeNull();
  expect((screen.getByRole("button", {name: "Refresh saved evidence"}) as HTMLButtonElement).disabled).toBe(true);
});

it("hides evidence while inactive and checks the full scope again before showing it", async () => {
  const saved = fixture("two"), page = context(String(saved.body.job_id));
  const fetcher = vi.fn<Fetch>().mockImplementationOnce(async () => response(saved))
    .mockImplementationOnce(async () => { const changed = fixture("two"); changed.headers["X-Cutline-Review-Scope"] = "other/default"; return response(changed); });
  render(<PlanInspector context={page} reads={createPlanReads(page, fetcher)}/>);
  await screen.findByRole("heading", {name: "Shot coverage"});
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  fireEvent(document, new Event("visibilitychange"));
  expect(screen.queryByRole("heading", {name: "Shot coverage"})).toBeNull();
  visibility.mockReturnValue("visible"); fireEvent(document, new Event("visibilitychange"));
  await screen.findByRole("alert");
  expect(screen.queryByRole("heading", {name: "Shot coverage"})).toBeNull();
});

it("renders the actual saved history with pinned local links and no implicit selection or submission", async () => {
  const page = context(), fetcher = vi.fn<Fetch>(async () => response(history));
  render(<PlanInspector context={page} reads={createPlanReads(page, fetcher)}/>);
  await screen.findByRole("heading", {name: "Imported plans"});
  expect(screen.getAllByRole("link", {name: /Imported plan ·/})).toHaveLength(6);
  const jobs = history.body.jobs as Array<{created: number; request_id: string}>;
  for (const [index, link] of screen.getAllByRole("link", {name: /Imported plan ·/}).entries()) {
    expect(link.getAttribute("href")).toContain("workspace_scope=default&review_scope=owner%2Fdefault");
    expect(link.querySelector("time")?.dateTime).toBe(new Date(jobs[index]!.created * 1000).toISOString());
    expect(link.textContent).toContain("UTC");
    expect(link.querySelector("code")?.textContent).toBe(jobs[index]!.request_id);
  }
  expect(fetcher).toHaveBeenCalledOnce();
});
