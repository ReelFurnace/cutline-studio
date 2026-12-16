import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { PlanInspector } from "../src/PlanInspector";
import { parseReview, ScopeChanged, type Review } from "../src/contract";
import type { PlanReads } from "../src/read-client";
import { context, fixture } from "./fixtures";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });
function setup() {
  const saved=fixture("two"), page=context(String(saved.body.job_id));
  const value=parseReview(saved.body,page,page.job);
  return {page,value};
}
function deferred<T>() {
  let resolve!: (v:T)=>void, reject!: (e:Error)=>void;
  const promise=new Promise<T>((yes,no)=>{resolve=yes;reject=no;});
  return {promise,resolve,reject};
}

it("keeps keyboard focus through busy refresh, suppresses repeated activation and announces success", async () => {
  const {page,value}=setup(), pending=deferred<Review>();
  const review=vi.fn<PlanReads["review"]>().mockResolvedValueOnce(value).mockReturnValueOnce(pending.promise);
  render(<PlanInspector context={page} reads={{review,history:vi.fn()}}/>);
  await screen.findByRole("heading",{name:"Shot coverage"});
  const button=screen.getByRole("button",{name:"Refresh saved evidence"}) as HTMLButtonElement;
  button.focus();fireEvent.click(button);fireEvent.click(button);fireEvent.click(button);
  await waitFor(()=>expect(review).toHaveBeenCalledTimes(2));
  expect(document.activeElement).toBe(button);
  expect(button.disabled).toBe(false);
  expect(button.getAttribute("aria-disabled")).toBe("true");
  expect(button.getAttribute("aria-busy")).toBe("true");
  expect(screen.queryByRole("heading",{name:"Shot coverage"})).toBeNull();
  expect(screen.getByRole("status").textContent).toBe("Checking saved evidence…");
  await act(async()=>pending.resolve(value));
  expect(document.activeElement).toBe(button);
  expect(button.getAttribute("aria-disabled")).toBe("false");
  expect(screen.getByRole("status").textContent).toBe("Saved evidence loaded.");
  expect(screen.getByRole("status").getAttribute("aria-live")).toBe("polite");
});

it("blocks activation during the first pending read without removing the button from keyboard focus", async () => {
  const {page,value}=setup(), pending=deferred<Review>();
  const review=vi.fn<PlanReads["review"]>().mockReturnValue(pending.promise);
  render(<PlanInspector context={page} reads={{review,history:vi.fn()}}/>);
  const button=screen.getByRole("button",{name:"Refresh saved evidence"}) as HTMLButtonElement;
  button.focus();fireEvent.click(button);fireEvent.click(button);
  expect(review).toHaveBeenCalledOnce();
  expect(button.disabled).toBe(false);
  await act(async()=>pending.resolve(value));
  expect(document.activeElement).toBe(button);
});

it("does not steal focus back if the user tabs to a link while refresh is pending", async () => {
  const {page,value}=setup(), pending=deferred<Review>();
  const review=vi.fn<PlanReads["review"]>().mockResolvedValueOnce(value).mockReturnValueOnce(pending.promise);
  render(<PlanInspector context={page} reads={{review,history:vi.fn()}}/>);
  await screen.findByRole("heading",{name:"Shot coverage"});
  const button=screen.getByRole("button",{name:"Refresh saved evidence"});
  button.focus();fireEvent.click(button);
  const link=screen.getByRole("link",{name:"All imported plans"});link.focus();
  await act(async()=>pending.resolve(value));
  expect(document.activeElement).toBe(link);
});

it("retains error focus and hard-disable after an actual scope-invalidating outcome", async () => {
  const {page,value}=setup(), pending=deferred<Review>();
  const review=vi.fn<PlanReads["review"]>().mockResolvedValueOnce(value).mockReturnValueOnce(pending.promise);
  render(<PlanInspector context={page} reads={{review,history:vi.fn()}}/>);
  await screen.findByRole("heading",{name:"Shot coverage"});
  const button=screen.getByRole("button",{name:"Refresh saved evidence"}) as HTMLButtonElement;
  button.focus();fireEvent.click(button);
  await act(async()=>pending.reject(new ScopeChanged("Workspace changed")));
  const alert=screen.getByRole("alert");
  expect(document.activeElement).toBe(alert);
  expect(button.disabled).toBe(true);
  expect(screen.queryByRole("heading",{name:"Shot coverage"})).toBeNull();
  fireEvent.click(button);expect(review).toHaveBeenCalledTimes(2);
});

it("allows explicit refresh after a paused read without an old pending guard trapping the page", async () => {
  const {page,value}=setup(), pending=deferred<Review>();
  const review=vi.fn<PlanReads["review"]>().mockResolvedValueOnce(value).mockReturnValueOnce(pending.promise).mockResolvedValueOnce(value);
  render(<PlanInspector context={page} reads={{review,history:vi.fn()}}/>);
  await screen.findByRole("heading",{name:"Shot coverage"});
  const button=screen.getByRole("button",{name:"Refresh saved evidence"});
  fireEvent.click(button);fireEvent(window,new Event("pagehide"));
  expect(screen.getByRole("status").textContent).toContain("Evidence hidden");
  fireEvent.click(button);
  await waitFor(()=>expect(review).toHaveBeenCalledTimes(3));
  await screen.findByRole("heading",{name:"Shot coverage"});
  await act(async()=>pending.resolve(value));
  expect(screen.getByRole("status").textContent).toBe("Saved evidence loaded.");
});
