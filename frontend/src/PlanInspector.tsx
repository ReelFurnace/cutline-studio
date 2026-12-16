import { useEffect, useRef, useState } from "react";
import { scopedLink, ScopeChanged, type History, type PageContext, type Review } from "./contract";
import { type PlanReads } from "./read-client";
import { PlanStory, formatFrameDuration as duration } from "./PlanStory";

type State = {kind: "loading" | "paused"} | {kind: "error"; message: string; halted: boolean}
  | {kind: "history"; value: History} | {kind: "review"; value: Review};

function Details({value}: {value: Review}) {
  return <>
    <section className="panel"><h2>Saved plan</h2><dl className="director-facts">
      <dt>Saved state</dt><dd>{value.state}</dd><dt>Factual intent</dt><dd>{value.factualMode}</dd>
      <dt>Optional minimum</dt><dd>{value.policy.minimum === null ? "Disabled" : duration(value.policy.minimum)}</dd>
      <dt>Preferred length</dt><dd>{duration(value.policy.target)}</dd><dt>Maximum</dt><dd>{duration(value.policy.maximum)}</dd>
      <dt>Source revision</dt><dd>{value.sourceRevision}</dd><dt>Source digest</dt><dd className="inspector-digest">{value.sourceDigest}</dd>
    </dl><p>{value.brief}</p>
    {value.state !== "valid_draft" && <p role="status">This saved plan is held, rejected or incomplete. This inspector cannot resume it or create a preview decision.</p>}
    {value.issues.length > 0 && <ul>{value.issues.map((issue, index) => <li key={index}><strong>{issue.code}</strong>: {issue.message} {issue.path} {issue.action}</li>)}</ul>}
    </section>
    {value.manifest ? <PlanStory manifest={value.manifest}/> : <section className="panel"><h2>Structured plan unavailable</h2><p>No current structured manifest can be displayed. The retained history remains available in the original plan review.</p></section>}
    <section className="panel"><h2>Supplied sources and claims</h2><p>Source support remains unverified. A claim labelled “supported_claim” is part of the imported response; this inspector does not verify it.</p>
      {value.sources.length === 0 && <p>No source records were supplied.</p>}
      {value.sources.map(source => <section key={source.id}><h3>{source.title} · {source.id}</h3><p className="inspector-preserve">{source.text}</p>
        {source.url !== null && <p>Supplied URL, not fetched or verified: <span>{source.url}</span></p>}
      </section>)}
      <ol>{value.claims.map(claim => <li key={claim.id}>{claim.statement}<p>Imported basis: {claim.basis}; supplied source IDs: {claim.sources.join(", ") || "none"}; events: {claim.events.join(", ") || "none"}.</p></li>)}</ol>
    </section>
    <section className="panel"><h2>Retained attempts</h2><ol>{value.attempts.map(attempt => <li key={attempt.number}>
      Attempt {attempt.number}: {attempt.recorded ? "response recorded" : "response uncertain"}; {attempt.issues.map(issue => issue.code).join(", ") || "no recorded structural finding"}.
    </li>)}</ol></section>
  </>;
}

export function PlanInspector({context, reads}: {context: PageContext; reads: PlanReads}) {
  const [state, setState] = useState<State>({kind: "loading"});
  const [refresh, setRefresh] = useState(0);
  const errorRef = useRef<HTMLDivElement>(null), halted = useRef(false), refreshQueued = useRef(false);
  const requestRefresh = (): void => {
    if (state.kind === "loading" || halted.current || refreshQueued.current) return;
    refreshQueued.current = true;
    setRefresh(value => value + 1);
  };
  useEffect(() => {
    let controller = new AbortController(), generation = 0, disposed = false;
    const pause = (): void => { generation++; controller.abort(); refreshQueued.current = false; setState({kind: "paused"}); };
    const load = async (): Promise<void> => {
      if (disposed || halted.current || document.visibilityState === "hidden") return;
      controller.abort(); controller = new AbortController(); const current = ++generation;
      setState({kind: "loading"});
      try {
        const next: State = context.job ? {kind: "review", value: await reads.review(context.job, controller.signal)}
          : {kind: "history", value: await reads.history(controller.signal)};
        if (!disposed && current === generation && !halted.current) setState(next);
      } catch (error) {
        if (disposed || current !== generation) return;
        halted.current = error instanceof ScopeChanged;
        setState({kind: "error", halted: halted.current, message: error instanceof Error ? error.message : "Saved state could not be read."});
      } finally {
        if (!disposed && current === generation) refreshQueued.current = false;
      }
    };
    const focus = (): void => { void load(); };
    const visibility = (): void => { if (document.visibilityState === "hidden") pause(); else focus(); };
    window.addEventListener("focus", focus); window.addEventListener("pagehide", pause); window.addEventListener("pageshow", focus);
    document.addEventListener("visibilitychange", visibility);
    void load();
    return () => { disposed = true; generation++; controller.abort(); window.removeEventListener("focus", focus);
      window.removeEventListener("pagehide", pause); window.removeEventListener("pageshow", focus); document.removeEventListener("visibilitychange", visibility); };
  }, [context, reads, refresh]);
  useEffect(() => { if (state.kind === "error") errorRef.current?.focus(); }, [state]);
  return <>
    <section className="panel inspector-boundary" aria-labelledby="inspector-holds"><h2 id="inspector-holds">What this saved plan establishes</h2>
      <p>Caller-supplied offline import. Source support is unverified; factual approval, creative acceptance and production qualification are not established.</p>
      <p>This page reads saved evidence only. It cannot create a decision, start a run or call a provider. Existing local previews use calibration media and do not depict the requested scenes.</p>
    </section>
    <div className="buttons inspector-actions"><button type="button" className="secondary" onClick={requestRefresh} disabled={halted.current} aria-disabled={state.kind === "loading" || halted.current} aria-busy={state.kind === "loading"}>Refresh saved evidence</button>
      <a href={scopedLink(context, "/plan-inspector")}>All imported plans</a>
      <a href={scopedLink(context, `/director${context.job ? `/${context.job}` : ""}`)}>Open original plan review</a></div>
    <p className="inspector-read-status" role="status" aria-live="polite" aria-atomic="true">{state.kind === "loading" ? "Checking saved evidence…"
      : state.kind === "paused" ? "Evidence hidden while this page is inactive. Returning checks the current account and workspace."
      : state.kind === "history" || state.kind === "review" ? "Saved evidence loaded." : ""}</p>
    {state.kind === "error" && <div role="alert" tabIndex={-1} ref={errorRef} className="notice">{state.message}</div>}
    {state.kind === "history" && <section className="panel"><h2>Imported plans</h2>{state.value.jobs.length === 0 ? <p>No imported plans are saved in this workspace.</p>
      : <ul className="inspector-history">{state.value.jobs.map(job => {
        const when = new Date(job.created * 1000), recorded = when.toISOString();
        return <li key={job.id}><a href={scopedLink(context, `/plan-inspector/${job.id}`)}>
          <strong>Imported plan · <time dateTime={recorded}>{when.getUTCDate()}-{when.getUTCMonth() + 1}-{when.getUTCFullYear()} · {recorded.slice(11, 19)} UTC</time></strong>
          <span className="inspector-history-stamp">Request ID: <code>{job.request}</code></span>
        </a></li>;
      })}</ul>}</section>}
    {state.kind === "review" && <Details value={state.value}/>}
  </>;
}
