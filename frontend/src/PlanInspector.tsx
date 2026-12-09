import { useEffect, useRef, useState } from "react";
import { scopedLink, ScopeChanged, type History, type Manifest, type PageContext, type Review } from "./contract";
import { type PlanReads } from "./read-client";

const duration = (frames: number): string => `${(frames / 30).toFixed(2)} s (${frames} frames)`;
type State = {kind: "loading" | "paused"} | {kind: "error"; message: string; halted: boolean}
  | {kind: "history"; value: History} | {kind: "review"; value: Review};

function Story({manifest}: {manifest: Manifest}) {
  return <>
    <section className="panel"><h2>Events and scenes</h2><ol>{manifest.scenes.map(scene => <li key={scene.id}>
      <h3>{scene.description}</h3><p>{scene.events.map(id => manifest.events.find(event => event.id === id)?.description).join(" → ")}</p>
    </li>)}</ol></section>
    <section className="panel"><h2>Shot coverage</h2><p>{manifest.video.length} planned shots · {duration(manifest.duration)} total. These are editorial timings; actual media still needs measurement.</p>
      <ol>{manifest.video.map(placement => {
        const shot = manifest.shots.find(item => item.id === placement.source)!;
        return <li key={placement.id} data-shot={shot.id}>
          <h3>{shot.purpose}</h3><p><strong>{duration(placement.start)} → {duration(placement.start + placement.duration)}</strong></p>
          <p>Shot length: {duration(placement.duration)} · Scene: {shot.scene}</p><p>{shot.prompt}</p>
          {shot.states.map(state => <p key={state.entity}>{state.entity}: {state.start} → {state.end}{state.reason ? `; ${state.reason}` : ""}</p>)}
          {shot.repeat !== null && <p>Intentional return: {shot.repeat}</p>}
        </li>;
      })}</ol>
    </section>
    <section className="panel"><h2>Narration and intentional silence</h2><ol>{manifest.sound.map(placement => {
      const source = manifest.audio.find(item => item.id === placement.source)!;
      const cuts = manifest.video.filter(item => item.start > placement.start && item.start < placement.start + placement.duration).length;
      return <li key={placement.id}><h3>{source.kind === "silence" ? "Intentional silence" : "Narration"}</h3>
        <p>{duration(placement.start)} → {duration(placement.start + placement.duration)}</p>
        <p>{source.kind === "silence" ? "An explicit silent placement in the saved plan." : source.text}</p>
        <p>Crosses {cuts} visual {cuts === 1 ? "cut" : "cuts"}. Planned timing; speech has not been approved by this inspector.</p>
      </li>;
    })}</ol></section>
  </>;
}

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
    {value.manifest ? <Story manifest={value.manifest}/> : <section className="panel"><h2>Structured plan unavailable</h2><p>No current structured manifest can be displayed. The retained history remains available in the original plan review.</p></section>}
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
  const errorRef = useRef<HTMLDivElement>(null), halted = useRef(false);
  useEffect(() => {
    let controller = new AbortController(), generation = 0, disposed = false;
    const pause = (): void => { generation++; controller.abort(); setState({kind: "paused"}); };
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
    <section className="panel" aria-labelledby="inspector-holds"><h2 id="inspector-holds">What this saved plan establishes</h2>
      <p>Caller-supplied offline import. Source support is unverified; factual approval, creative acceptance and production qualification are not established.</p>
      <p>This page reads saved evidence only. It cannot create a decision, start a run or call a provider. Existing local previews use calibration media and do not depict the requested scenes.</p>
    </section>
    <div className="buttons"><button type="button" className="secondary" onClick={() => setRefresh(value => value + 1)} disabled={state.kind === "loading" || halted.current}>Refresh saved evidence</button>
      <a href={scopedLink(context, "/plan-inspector")}>All imported plans</a>
      <a href={scopedLink(context, `/director${context.job ? `/${context.job}` : ""}`)}>Open original plan review</a></div>
    {state.kind === "loading" && <p role="status">Checking saved evidence…</p>}
    {state.kind === "paused" && <p role="status">Evidence hidden while this page is inactive. Returning checks the current account and workspace.</p>}
    {state.kind === "error" && <div role="alert" tabIndex={-1} ref={errorRef} className="notice">{state.message}</div>}
    {state.kind === "history" && <section className="panel"><h2>Imported plans</h2>{state.value.jobs.length === 0 ? <p>No imported plans are saved in this workspace.</p>
      : <ul>{state.value.jobs.map(job => <li key={job.id}><a href={scopedLink(context, `/plan-inspector/${job.id}`)}>Imported plan · {new Date(job.created * 1000).toISOString()} · {job.request}</a></li>)}</ul>}</section>}
    {state.kind === "review" && <Details value={state.value}/>}
  </>;
}
