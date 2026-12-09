import { useEffect, useRef, useState } from "react";
import type { Scope } from "./contract";
import { createLegacyReceiptReader, ReceiptScopeChanged, type ReceiptFetch } from "./legacy-receipt-reader";
import { legacySubmissionKey, readLegacyPending, verifyCurrentReceiptScope } from "./create-receipt-context";

type Props = {scope: Scope; fetcher?: ReceiptFetch; storage?: Pick<Storage, "getItem">};
const initial = "Read-only receipt check. It does not retry, release or replace your saved request.";
const scopeHold = "The signed-in account or workspace changed. No receipt is shown. Reload Create.";
export function CreateReceiptObserver({scope, fetcher = globalThis.fetch.bind(globalThis), storage}: Props) {
  const root = useRef<HTMLElement>(null), generation = useRef(0), mounted = useRef(false), scopeLost = useRef(false);
  const active = useRef<{abort: AbortController; reader: ReturnType<typeof createLegacyReceiptReader>} | null>(null);
  const [message, setMessage] = useState(initial), [busy, setBusy] = useState(false), [halted, setHalted] = useState(false);
  const invalidate = (notice = "Receipt view cleared. Check again explicitly when ready."): void => {
    generation.current++;
    active.current?.abort.abort(); active.current?.reader.invalidate(); active.current = null;
    if (mounted.current) { setBusy(false); setMessage(scopeLost.current ? scopeHold : notice); }
  };
  useEffect(() => {
    mounted.current = true;
    const pause = (): void => invalidate();
    const hidden = (): void => { if (document.visibilityState === "hidden") pause(); };
    const outside = (event: Event): void => {
      if (event.target instanceof Node && !root.current?.contains(event.target)) pause();
    };
    const changed = (event: StorageEvent): void => {
      if (event.key === null || event.key === legacySubmissionKey(scope)) pause();
    };
    window.addEventListener("pagehide", pause); window.addEventListener("pageshow", pause);
    window.addEventListener("blur", pause); window.addEventListener("storage", changed);
    document.addEventListener("visibilitychange", hidden);
    for (const name of ["click", "input", "change", "submit"]) document.addEventListener(name, outside, true);
    return () => {
      mounted.current = false; invalidate();
      window.removeEventListener("pagehide", pause); window.removeEventListener("pageshow", pause);
      window.removeEventListener("blur", pause); window.removeEventListener("storage", changed);
      document.removeEventListener("visibilitychange", hidden);
      for (const name of ["click", "input", "change", "submit"]) document.removeEventListener(name, outside, true);
    };
  }, [scope]);

  async function check(): Promise<void> {
    if (active.current || halted || document.visibilityState === "hidden") return;
    const token = ++generation.current, abort = new AbortController();
    const reader = createLegacyReceiptReader(scope, fetcher);
    active.current = {abort, reader}; setBusy(true); setMessage("Checking the original saved request…");
    const timer = setTimeout(() => invalidate("The receipt check timed out. Keep the original request; no receipt is shown."), 15_000);
    const current = (): boolean => mounted.current && token === generation.current && !abort.signal.aborted;
    try {
      // No storage access on mount: even a denied storage getter is handled here.
      const source = storage ?? window.sessionStorage, pending = readLegacyPending(source, scope);
      if (!pending) { if (current()) setMessage("No saved request was found in this tab. No request was sent."); return; }
      const observation = await reader.read(pending.id, abort.signal);
      if (!current()) return;
      // A previously authorized response may finish after another tab switches
      // cookies. Do not display it until the existing scope endpoint agrees.
      await verifyCurrentReceiptScope(scope, abort.signal, fetcher);
      if (!current()) return;
      if (readLegacyPending(source, scope)?.raw !== pending.raw) {
        invalidate("The saved request changed. No receipt is shown; keep the original recovery controls."); return;
      }
      setMessage(observation.status === "admitted"
        ? "A saved run exists for this original request. This read-only check did not change or retry it."
        : observation.status === "rejected"
          ? "The service reports this request was not admitted. This observer does not release or replace the saved request."
          : "The outcome is not established. Keep the original request; this check does not authorize a replacement.");
    } catch (error) {
      if (mounted.current && token === generation.current) {
        if (error instanceof ReceiptScopeChanged) {
          scopeLost.current = true; setHalted(true); setMessage(scopeHold);
        } else setMessage("The receipt could not be verified. Keep the original request and existing recovery controls.");
      }
    } finally {
      clearTimeout(timer); reader.invalidate(); abort.abort();
      if (mounted.current && token === generation.current) { active.current = null; setBusy(false); }
    }
  }
  return <section ref={root} className="notice" aria-labelledby="receipt-observer-title">
    <h3 id="receipt-observer-title">Saved request receipt</h3>
    <p id="receipt-observer-status" role="status" aria-live="polite" aria-atomic="true">{message}</p>
    <button id="check-receipt-read-only" type="button" className="secondary" disabled={halted}
      aria-disabled={busy || halted} aria-busy={busy} onClick={() => { void check(); }}>Check saved receipt (read-only)</button>
  </section>;
}
