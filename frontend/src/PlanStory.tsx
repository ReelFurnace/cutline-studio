import type { Manifest } from "./contract";

/** Saved editorial frames, not measured generated-media duration. */
export const formatFrameDuration = (frames: number): string => `${(frames / 30).toFixed(2)} s (${frames} frames)`;

/**
 * Pure display of the already scoped/validated review projection.
 * No fetch, effects, storage, interpretation of approval or creation controls.
 * Timeline arrays are ordered by the existing contract parser, not shot indexes.
 */
export function PlanStory({manifest}: {manifest: Manifest}) {
  const events = new Map(manifest.events.map(event => [event.id, event]));
  const shots = new Map(manifest.shots.map(shot => [shot.id, shot]));
  const audio = new Map(manifest.audio.map(source => [source.id, source]));
  return <>
    <section className="panel"><h2>Events and scenes</h2>
      <p>{manifest.events.length} narrative events · {manifest.scenes.length} scenes. IDs below are the saved graph references, not newly generated scenes.</p>
      <h3>Narrative events</h3><ol>{manifest.events.map(event => <li key={event.id} data-event={event.id}>
        <p>Event ID: <code>{event.id}</code></p><p>{event.description}</p>
      </li>)}</ol>
      <h3>Scene associations</h3><ol>{manifest.scenes.map(scene => <li key={scene.id} data-scene={scene.id}>
        <h4>{scene.description}</h4><p>Scene ID: <code>{scene.id}</code></p>
        <p>Saved event references, in the scene's declared order:</p>
        <ol>{scene.events.map(id => <li key={id} data-scene-event={id}><code>{id}</code>: {events.get(id)!.description}</li>)}</ol>
      </li>)}</ol>
    </section>
    <section className="panel"><h2>Shot coverage</h2>
      <p>{manifest.video.length} planned shots · {formatFrameDuration(manifest.duration)} total. These are editorial timings; actual media still needs measurement.</p>
      <ol className="inspector-track">{manifest.video.map(placement => {
        const shot = shots.get(placement.source)!;
        return <li key={placement.id} data-shot={shot.id} data-shot-placement={placement.id}>
          <h3>{shot.purpose}</h3>
          <p>Shot ID: <code>{shot.id}</code> · Placement ID: <code>{placement.id}</code></p>
          <p><strong>{formatFrameDuration(placement.start)} → {formatFrameDuration(placement.start + placement.duration)}</strong></p>
          <p>Shot length: {formatFrameDuration(placement.duration)} · Scene: <code>{shot.scene}</code></p><p>{shot.prompt}</p>
          {shot.states.map(state => <p key={state.entity}><code>{state.entity}</code>: {state.start} → {state.end}{state.reason ? `; ${state.reason}` : ""}</p>)}
          {shot.repeat !== null && <p>Intentional return: {shot.repeat}</p>}
        </li>;
      })}</ol>
    </section>
    <section className="panel"><h2>Narration and intentional silence</h2><ol className="inspector-track">{manifest.sound.map(placement => {
      const source = audio.get(placement.source)!;
      const cuts = manifest.video.filter(item => item.start > placement.start && item.start < placement.start + placement.duration).length;
      return <li key={placement.id} data-audio={source.id} data-audio-placement={placement.id}>
        <h3>{source.kind === "silence" ? "Intentional silence" : "Narration"}</h3>
        <p>Audio ID: <code>{source.id}</code> · Placement ID: <code>{placement.id}</code></p>
        <p>{formatFrameDuration(placement.start)} → {formatFrameDuration(placement.start + placement.duration)}</p>
        <p>{source.kind === "silence" ? "An explicit silent placement in the saved plan." : source.text}</p>
        <p>Crosses {cuts} visual {cuts === 1 ? "cut" : "cuts"}. Planned timing; speech has not been approved by this inspector.</p>
      </li>;
    })}</ol></section>
  </>;
}
