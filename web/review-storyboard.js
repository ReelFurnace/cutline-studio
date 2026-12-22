/* Read-only projection of one verified saved export. */
(() => {
  "use strict";
  const sha = /^[a-f0-9]{64}$/;
  const revision = /^asset_[a-f0-9]{32}$/;
  const id = /^[a-z][a-z0-9_-]{0,90}$/;
  const statuses = {
    measured_utterance_windows: "Measured utterance windows, not word-by-word alignment.",
    inconclusive: "Caption timing coverage is incomplete.",
    not_applicable: "No captions for the declared silent edit."
  };
  const matches = (pattern, value) => typeof value === "string" && pattern.test(value);
  const number = (value, min, max) => Number.isSafeInteger(value) && value >= min && value <= max;
  const pin = value => value && matches(revision, value.revision_id) && matches(sha, value.sha256);
  const cover = (items, end) => {
    let cursor = 0;
    const seen = new Set();
    for (const item of items) {
      if (!item || !matches(id, item.id) || seen.has(item.id) || item.start_frame !== cursor ||
          !number(item.duration_frames, 1, end - cursor)) return false;
      seen.add(item.id);
      cursor += item.duration_frames;
    }
    return cursor === end;
  };
  const clock = millis => {
    const seconds = Math.floor(millis / 1000);
    return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0") +
      "." + String(millis % 1000).padStart(3, "0");
  };
  const frameTime = frames => clock(Math.floor(frames * 1000 / 30));
  const interval = item => frameTime(item.start_frame) + " to " + frameTime(item.start_frame + item.duration_frames) +
    " · " + item.duration_frames + " frames";

  function verified(value, run, account, workspace) {
    const saved = (label, artifact) => pin(artifact) &&
      run.exports?.some(item => item.label === label && item.revision_id === artifact.revision_id);
    if (value?.schema_version !== "cutline.compiled-storyboard.v1" || value.run_id !== run.id ||
        value.scope?.account_id !== account || value.scope?.workspace_id !== workspace ||
        !matches(sha, value.execution_digest) || value.execution_digest !== run.execution_digest ||
        value.execution_revision_id !== "execution_" + run.execution_digest || value.fps !== 30 ||
        !number(value.duration_frames, 450, 1830) || !matches(sha, value.timeline_digest) ||
        value.basis !== "verified_compiled_timeline" || value.technical_status !== "pass" ||
        value.creative_status !== "not_assessed_here" || value.source_bytes_revalidated !== false ||
        value.provider_dispatch_authorized !== false || value.production_qualified !== false ||
        !saved("Clean video", value.artifacts?.video) || !saved("Captions", value.artifacts?.captions) ||
        !saved("Technical evidence", value.artifacts?.verify) || !pin(value.artifacts?.timeline)) return false;
    if (!Array.isArray(value.scenes) || !number(value.scenes.length, 1, 24) ||
        !Array.isArray(value.audio) || !number(value.audio.length, 1, 32) ||
        !Object.hasOwn(statuses, value.captions?.status) || !Array.isArray(value.captions.cues) ||
        value.captions.cues.length > 1024) return false;
    const shots = [];
    for (const scene of value.scenes) {
      if (!scene || !matches(id, scene.id) || !Array.isArray(scene.shots) ||
          !number(scene.shots.length, 1, 24 - shots.length)) return false;
      shots.push(...scene.shots);
    }
    if (!cover(shots, value.duration_frames) || shots.some(shot => !matches(id, shot.shot_id) ||
        !matches(revision, shot.source_revision_id) || typeof shot.purpose !== "string" || shot.purpose.length > 4000) ||
        !cover(value.audio, value.duration_frames)) return false;
    if (value.audio.some(item => item.kind === "narration"
      ? !matches(revision, item.source_revision_id) || !number(item.sample_rate, 8000, 192000) ||
        !number(item.sample_count, 1, 12_000_000)
      : item.kind !== "silence" || item.source_revision_id !== null || item.sample_rate !== null || item.sample_count !== null)) return false;
    let last = 0;
    const end = Math.floor(value.duration_frames * 1000 / 30);
    for (const cue of value.captions.cues) {
      if (!cue || !matches(id, cue.id) || !number(cue.start_ms, last, end) ||
          !number(cue.end_ms, cue.start_ms + 1, end) || typeof cue.text !== "string" || cue.text.length > 200) return false;
      last = cue.end_ms;
    }
    return true;
  }

  window.cutlineMeasuredStoryboard = ({getRun, load, onScopeFailure, account, workspace, el}) => {
    const $ = value => document.getElementById("review-storyboard-" + value);
    const panel = $("pane"), button = $("read"), status = $("status"),
      scenes = $("scenes"), audio = $("audio"), captions = $("captions"), details = $("caption-details"), cueList = $("cues");
    let active = null, savedRun = null, queuedCues = null;
    function clear() {
      active?.abort(); active = null; savedRun = null; queuedCues = null;
      button.removeAttribute("aria-disabled"); panel.hidden = true; details.hidden = true; details.open = false;
      status.textContent = ""; captions.textContent = "";
      scenes.replaceChildren(); audio.replaceChildren(); cueList.replaceChildren();
    }
    function update() {
      const run = getRun();
      if (run !== savedRun) { clear(); savedRun = run; }
      panel.hidden = !run;
    }
    function paintCues() {
      if (!details.open || !queuedCues) return;
      cueList.replaceChildren(...queuedCues.map(cue => el("li", clock(cue.start_ms) +
        " to " + clock(cue.end_ms) + " · " + cue.text)));
      queuedCues = null;
    }
    details.addEventListener("toggle", paintCues);
    button.addEventListener("click", async () => {
      const expected = getRun();
      if (!expected || expected !== savedRun || active) return;
      const request = active = new AbortController();
      const current = () => active === request && getRun() === expected && savedRun === expected;
      button.setAttribute("aria-disabled", "true");
      status.textContent = "Checking saved video timing…";
      scenes.replaceChildren(); audio.replaceChildren(); cueList.replaceChildren();
      captions.textContent = ""; queuedCues = null; details.hidden = true; details.open = false;
      try {
        const value = await load(request.signal);
        if (!current()) return;
        if (!verified(value, expected, account, workspace)) throw new Error("Unmatched saved storyboard");
        let ordinal = 0;
        scenes.replaceChildren(...value.scenes.map(scene => {
          const li = el("li"), heading = el("h4", "Scene " + scene.id), list = el("ol");
          list.replaceChildren(...scene.shots.map(shot => el("li",
            "Shot " + (++ordinal) + " · " + interval(shot) + " · " + shot.purpose)));
          li.append(heading, list); return li;
        }));
        audio.replaceChildren(...value.audio.map(item => el("li",
          (item.kind === "silence" ? "Intentional silence" : "Narration placement") + " · " + interval(item))));
        captions.textContent = statuses[value.captions.status] + " " + value.captions.cues.length + " saved cues.";
        queuedCues = value.captions.cues;
        details.hidden = !queuedCues.length;
        status.textContent = frameTime(value.duration_frames) + " measured duration. Saved technical check passed; no creative approval was assessed here.";
      } catch (failure) {
        if (!current() || failure.name === "AbortError") return;
        if (failure.scopeFailure) { onScopeFailure(); return; }
        status.textContent = "The saved measured storyboard could not be verified. No timing was inferred; your video and plan are unchanged.";
      } finally {
        if (active === request) { active = null; button.removeAttribute("aria-disabled"); }
      }
    });
    return {clear, update};
  };
})();
