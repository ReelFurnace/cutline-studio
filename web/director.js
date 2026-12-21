/* Authenticated imported-plan review. No model transport or paid authority. */
(() => {
  "use strict";
  const $ = id => document.getElementById(`director-${id}`);
  const meta = name => document.querySelector(`meta[name="director-${name}"]`).content;
  const account = meta("account"), workspace = meta("workspace"), scope = meta("scope"), identity = `${account}/${workspace}`;
  const version = "cutline.api.v3", base = "/api/v3/director", storageKey = `cutline.director-ui.v1:${identity}`;
  const patterns = {job: /^director_job_[a-f0-9]{32}$/, plan: /^director_plan_[a-f0-9]{32}$/,
    context: /^source_context_[a-f0-9]{32}$/, timing: /^timing_plan_[a-f0-9]{32}$/,
    run: /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/, request: /^[A-Za-z0-9_-]{1,128}$/};
  const formNames = ["brief", "genre", "audience", "narration", "factual", "target", "maximum", "minimum-mode", "minimum", "quote-cap", "sources", "modes", "response"];
  let saved = {version: 1, identity, form: {}, selected: {job: "", plan: "", run: "", timing: ""}, timing: {}, pending: null, rejected: null};
  let review = null, plan = null, run = null, timing = null, timingPlan = null;
  let checked = false, busy = false, halted = false, storageOK = true, generation = 0, controller = null, activeMedia = "";
  let constraintEdit = null, estimateLine = null, exposureLine = null;
  let preflightHistoryOffered = false, preflightHistoryVerified = false;
  const originalProfile = $("profile-help").textContent;
  const noVerifiedProfile = "The supported offline profile hasn’t been verified.";
  const offlineEstimate = "Unavailable for this offline draft; no spending authorization";
  const noVerifiedEstimate = "Not verified; do not rely on this as a price";
  const noVerifiedExposure = "Not verified; no authorization shown";
  const createHandoff = window.CutlinePlanHandoff;
  const createNonce = account === "owner" && workspace === scope
    ? createHandoff?.nonce(location.pathname,location.hash) : null;
  let handoffBusy = false, handoffUsed = false, handoffEligible = false;
  let durationProposalEpoch = 0, durationProposalController = null;
  const durationMode = document.querySelector('meta[name="director-duration-actions"]')?.content || "off";
  const durationEpoch = document.querySelector('meta[name="director-duration-authority-epoch"]')?.content;
  const durationID = s => typeof s === "string" && /^[a-f0-9]{32}$/.test(s);
  const durationHash = s => typeof s === "string" && /^[a-f0-9]{64}$/.test(s);
  const durationActionsOffered = ["on","read"].includes(durationMode) && durationID(durationEpoch);
  const durationWriteOffered = durationActionsOffered && durationMode === "on";
  const durationStorageKey = "cutline.duration-actions.v2:" + identity + ":" + durationEpoch;
  const validDurationFrames = n => Number.isInteger(n) && n >= 450 && n <= 1800;
  function validDurationPointer(p) {
    return p !== null && typeof p === "object" && Object.keys(p).sort().join() === "adopt,draft,epoch,freeze,identity,preview,snapshot,witness"
      && p.identity === identity && p.epoch === durationEpoch && durationID(p.draft) && durationID(p.freeze)
      && durationHash(p.preview) && durationHash(p.snapshot)
      && (p.witness === null || durationHash(p.witness))
      && (p.adopt === null || durationID(p.adopt) && durationHash(p.witness));
  }
  let durationAction = null, durationChoice = null, durationEvidence = null, durationKnown = false;
  let durationPointer = null, durationStorageOK = true;
  // Intentional same-page lifetime: never reconstruct or store either write
  // packet from the typed pointer, browser storage, or renewed form inputs.
  let pendingDurationBytes = null;
  if (durationActionsOffered) {
    try {
      const text = sessionStorage.getItem(durationStorageKey);
      if (text !== null) {
        if (text.length > 1024) throw new Error();
        const prior = JSON.parse(text);
        if (!validDurationPointer(prior)) throw new Error();
        durationPointer = prior;
      }
    } catch (_) { durationStorageOK = false; }
  }
  const checkingWithoutPreference = () => saved.noPreferredPreview === true;
  const durationProposalEligible = () => preflightHistoryVerified && account === "owner" && workspace === scope;
  const durationProposalActive = () => document.visibilityState === "visible" && checked && !busy && !halted
    && storageOK && !saved.pending && durationProposalEligible() && checkingWithoutPreference();
  function clearDurationProposal() {
    durationProposalEpoch++;
    durationAction?.abort();
    durationChoice = null; durationEvidence = null; durationKnown = false;
    if (durationActionsOffered) $("duration-actions-status").textContent = "";
    durationProposalController?.abort();
    durationProposalController = null;
    if ($("duration-proposal-status")) $("duration-proposal-status").textContent = "";
  }
  const videoFields = new Map(), silenceFields = new Map();
  const el = (tag, text) => { const n = document.createElement(tag); if (text !== undefined) n.textContent = String(text); return n; };
  const pin = path => `${path}${path.includes("?") ? "&" : "?"}workspace_scope=${encodeURIComponent(scope)}&review_scope=${encodeURIComponent(identity)}`;
  const link = (text, href) => { const n = el("a", text); n.href = pin(href); return n; };
  const pageLink = (job = "", id = "") => `/director${job ? `/${job}` : ""}${id ? `?plan=${id}` : ""}`;
  const status = text => { $("status").textContent = text; };
  const error = (text, focus = false) => { $("error").textContent = text; $("error").hidden = !text; if (text && focus) $("error").focus(); };
  const seconds = frames => `${(frames / 30).toFixed(2)} s (${frames} frames)`;
  const isQuoteCap = cents => Number.isSafeInteger(cents) && cents >= 1 && cents <= 1000000;
  const dollars = cents => `$${Math.floor(cents / 100)}.${String(cents % 100).padStart(2, "0")}`;
  const checkScope = value => {
    if (value?.account_id !== account || value?.workspace_id !== workspace) { stopForScope(); throw new Error("The saved record belongs to a different account or workspace."); }
  };
  function unloadMedia() {
    $("video").pause(); $("video").removeAttribute("src"); $("video").replaceChildren(); $("video").load(); $("video").hidden = true; activeMedia = "";
  }
  function stopForScope() {
    pendingDurationBytes = null;
    disarmRejection();
    halted = true; checked = false; generation++; controller?.abort(); unloadMedia();
    resetPreflight();
    for (const name of ["detail", "index", "import", "pending"]) $(name).hidden = true;
    status("Plan review paused: the signed-in account or workspace changed.");
    error("Open Plan review in the current account and workspace. The original inputs and exact unfinished save remain retained under the original scope in this tab.", true);
    controls();
  }
  function persist() {
    if (!storageOK) return false;
    try {
      const text = JSON.stringify(saved);
      if (text.length > 2 * 1024 * 1024) throw new Error("Retained input limit");
      sessionStorage.setItem(storageKey, text); return true;
    } catch (_) {
      storageOK = false;
      error("This tab cannot retain a recoverable save. Your visible inputs remain here; no further save will be sent. Preserve the inputs and restore session storage before continuing.", true);
      controls(); return false;
    }
  }
  function validPending(p) {
    if (!p || typeof p.body !== "string" || p.body.length > 768 * 1024) return false;
    const body = JSON.parse(p.body);
    if (body.api_version !== version || !patterns.request.test(body.request_id || "")) return false;
    const paths = {context: `${base}/contexts`, job: `${base}/jobs`,
      prepare: `${base}/jobs/${p.job}/execution-plans`, admit: `${base}/execution-plans/${p.plan}/admit`,
      timing: `/api/v3/runs/${p.run}/timing-plans`, edit: `${base}/timing-plans/${p.timing}/admit`};
    if (p.path !== paths[p.kind]) return false;
    if (["prepare", "admit", "timing", "edit"].includes(p.kind) && !patterns.job.test(p.job || "")) return false;
    if (["admit", "timing", "edit"].includes(p.kind) && !patterns.plan.test(p.plan || "")) return false;
    if (["timing", "edit"].includes(p.kind) && !patterns.run.test(p.run || "")) return false;
    if (p.kind === "edit" && !patterns.timing.test(p.timing || "")) return false;
    if (p.kind === "context" && (!p.continuation || p.continuation.mode !== "offline_import"
        || !patterns.request.test(p.continuation.request_id || "") || !Array.isArray(p.continuation.responses)
        || p.continuation.responses.length !== 1 || typeof p.continuation.responses[0] !== "string")) return false;
    if (["prepare", "admit", "edit"].includes(p.kind) && (body.confirmed_offline !== true
        || Object.keys(body).sort().join() !== "api_version,confirmed_offline,request_id")) return false;
    return ["context", "job", "prepare", "admit", "timing", "edit"].includes(p.kind);
  }
  try {
    const raw = sessionStorage.getItem(storageKey);
    if (raw) {
      if (raw.length > 2 * 1024 * 1024) throw new Error();
      const value = JSON.parse(raw);
      if (value.version !== 1 || value.identity !== identity || !value.form || !value.selected || !value.timing
          || (Object.hasOwn(value, "noPreferredPreview") && typeof value.noPreferredPreview !== "boolean")
          || (value.pending && !validPending(value.pending))) throw new Error();
      for (const [name, id] of Object.entries(value.selected)) if (!patterns[name] || typeof id !== "string" || (id && !patterns[name].test(id))) throw new Error();
      for (const name of formNames) if (value.form[name] !== undefined && typeof value.form[name] !== "string") throw new Error();
      saved = value;
    }
  } catch (_) { storageOK = false; error("Saved inputs in this tab could not be read safely. No save will be sent. Preserve visible inputs and open a new tab to inspect server history.", true); }
  const initialJob = meta("job"), initialPlan = meta("plan");
  if (initialJob && saved.selected.job !== initialJob) saved.selected = {job: initialJob, plan: initialPlan, run: "", timing: ""};
  else if (initialPlan && initialPlan !== saved.selected.plan) saved.selected = {job: initialJob, plan: initialPlan, run: "", timing: ""};
  // An explicit index URL remains the index. Retained requests are still offered.
  if (!initialJob) saved.selected = {job: "", plan: "", run: "", timing: ""};
  for (const name of formNames) if (saved.form[name] !== undefined) $(name).value = saved.form[name];
  // Older tabs stored a blank-or-number minimum; migrate the form only.
  // An unfinished request and its continuation always retain their saved bytes.
  $("minimum-mode").value = ["off", "on"].includes(saved.form["minimum-mode"])
    ? saved.form["minimum-mode"] : $("minimum").value.trim() ? "on" : "off";
  $("index-link").href = pin(pageLink());
  function captureForm() { for (const name of formNames) saved.form[name] = $(name).value; persist(); }
  // A past refusal in storage, even a copied same-scope record, cannot
  // attest this page's latest result. This proof is never persisted.
  let rejectionProof = null;
  function currentRejection(p) {
    return !!p && rejectionProof?.pending === p && rejectionProof.generation === generation
      && rejectionProof.body === p.body && rejectionProof.path === p.path && document.visibilityState === "visible";
  }
  function disarmRejection() {
    if (rejectionProof) { rejectionProof = null; error(""); }
  }

  function retireRejection(p) {
    if (!p || (!Object.hasOwn(p, "rejected") && !Object.hasOwn(p, "rejectionAuthority"))) return false;
    if (typeof p.rejected === "string" && p.rejected.length) {
      saved.lastRetriedRejection = {request_id: JSON.parse(p.body).request_id, kind: p.kind, diagnosis: p.rejected};
    }
    delete p.rejected;
    delete p.rejectionAuthority;
    return true;
  }

  function controls() {
    if (createNonce && $("create-handoff")) {
      $("create-handoff").hidden = halted || handoffUsed || !handoffEligible;
      $("create-handoff-apply").disabled = !handoffEligible || !checked || busy || halted || !storageOK || !!saved.pending
        || handoffBusy || !createHandoff.available();
      if (saved.pending && !handoffUsed)
        $("create-handoff-status").textContent = "Resolve the original unfinished save before using a new brief.";
    }
    const ready = checked && !halted && !busy && storageOK, fresh = ready && !saved.pending;
    $("edit-constraint").hidden = !fresh || !constraintEdit;
    $("edit-constraint-focus").disabled = !fresh || !constraintEdit;
    $("import-fields").disabled = !ready;
    $("minimum").disabled = $("minimum-mode").value !== "on";
    $("minimum").required = !$("minimum").disabled;
    const noPreference = checkingWithoutPreference();
    if ($("duration-proposal-panel")) {
      const eligible = durationProposalEligible();
      $("duration-proposal-panel").hidden = halted || !(eligible || noPreference);
      $("no-preferred-length").checked = noPreference;
      $("no-preferred-length").disabled = !fresh;
      $("duration-proposal-check").disabled = !durationProposalActive() || !!durationProposalController || !!durationAction;
      $("target").disabled = noPreference;
      $("target").required = !noPreference;
    }
    refreshDurationActions();
    $("import-save").disabled = !fresh || noPreference;
    $("refresh").disabled = halted || busy;
    $("retry").disabled = halted || busy || !storageOK || !saved.pending;
    $("pending").hidden = halted || !saved.pending;
    const canRevise = checked && !halted && storageOK && currentRejection(saved.pending);
    $("revise").hidden = !canRevise;
    $("revise").disabled = !canRevise || busy;
    $("pending-note").textContent = canRevise
      ? "The studio refused this request. Starting a revision keeps the original rejection in this tab."
      : saved.pending ? "This save is unconfirmed here. Refresh only checks saved state. Retry keeps the original request and inputs." : "";
    $("local-confirm").disabled = !fresh;
    $("prepare").disabled = !fresh || !review?.can_prepare || !$("local-confirm").checked;
    $("admit").disabled = !fresh || !plan?.current_binding || !!plan?.admission || !$("local-confirm").checked;
    $("timing-read").disabled = !fresh || !run;
    $("timing-fields").disabled = !fresh || !timing;
    $("edit-admit").disabled = !fresh || !timingPlan?.current_binding || !$("local-confirm").checked;
  }
  async function request(path, body, signal, draftCommand, nativeEpoch) {
    if ((draftCommand !== undefined || nativeEpoch !== undefined) && path !== base + "/draft-freeze") throw new Error();
    const response = await fetch(path, {method: body === undefined ? "GET" : "POST", credentials: "same-origin", cache: "no-store", redirect: "error", signal,
      headers: {"X-Cutline-Workspace": scope, "X-Cutline-Review-Scope": identity,
        ...(body === undefined ? {} : {"Content-Type": "application/json", "X-Cutline-Intent": "studio"}),
        ...(draftCommand === undefined ? {} : {"X-Cutline-Draft-Command": draftCommand}),
        ...(nativeEpoch === undefined ? {} : {"X-Cutline-Duration-Authority": nativeEpoch})}, ...(body === undefined ? {} : {body})});
    if (signal?.aborted) throw new Error("The saved-state check was superseded.");
    if ([401, 403].includes(response.status)) { stopForScope(); throw new Error("This page's account or workspace is no longer active."); }
    let value;
    try { value = await response.json(); } catch (_) { throw new Error("The response could not be checked. Retain and retry the exact unfinished save."); }
    if (signal?.aborted) throw new Error("The saved-state check was superseded.");
    if (value?.code === "WORKSPACE_CHANGED") { stopForScope(); throw new Error("This page's account or workspace is no longer active."); }
    if (!response.ok) {
      const e = new Error(value.error || "Saved data is unavailable. The original inputs remain retained.");
      e.code = value.code; e.status = response.status; e.details = value.details; throw e;
    }
    if (response.headers.get("X-Cutline-Workspace") !== scope || response.headers.get("X-Cutline-Review-Scope") !== identity) {
      stopForScope(); throw new Error("The response does not match this page's account and workspace.");
    }
    if (value?.api_version !== version) throw new Error("Unsupported saved response version. Use a compatible app version before continuing.");
    return value;
  }
  function facts(target, rows) { target.replaceChildren(); for (const [key, value] of rows) target.append(el("dt", key), el("dd", value)); }
  function resetPreflight() {
    clearDurationProposal();
    const wasOffered = preflightHistoryOffered || !!exposureLine;
    preflightHistoryOffered = preflightHistoryVerified = false;
    constraintEdit = null;
    showProfile(wasOffered, false);
    $("edit-constraint").hidden = true;
    $("edit-constraint-help").textContent = "";
    if (exposureLine) {
      estimateLine.textContent = noVerifiedEstimate;
      exposureLine.textContent = noVerifiedExposure;
    }
  }
  const hasPreflight = value => !!value && Object.hasOwn(value, "planning_preflight");
  const exactKeys = (value, expected) => value !== null && typeof value === "object" && !Array.isArray(value)
    && Object.keys(value).sort().join(",") === expected;
  function trustedPreflight(value) {
    const p = value.planning_preflight;
    if (value.provider_dispatch_authorized !== false ||
        !exactKeys(p, "authorized_exposure,paid_estimate,profile,provider_dispatch_authorized,schema_version") ||
        p.schema_version !== "cutline.director-preflight.v1" || p.provider_dispatch_authorized !== false ||
        !exactKeys(p.paid_estimate, "cents,state") || p.paid_estimate.state !== "unavailable" ||
        p.paid_estimate.cents !== null || !exactKeys(p.authorized_exposure, "maximum_cents,state") ||
        p.authorized_exposure.state !== "not_authorized" || p.authorized_exposure.maximum_cents !== null ||
        !exactKeys(p.profile, "height,kind,model,profile_id,provider,revision,width") ||
        p.profile.kind !== "local_synthetic_portrait" || p.profile.profile_id !== "fixture-video" ||
        p.profile.revision !== "offline-motion-1" || p.profile.provider !== "fixture" ||
        p.profile.model !== "moving-test-pattern" || p.profile.width !== 720 || p.profile.height !== 1280)
      return false;
    return true;
  }
  function showProfile(offered, verified) {
    const node = $("profile-help"), text = !offered || verified ? originalProfile : noVerifiedProfile;
    if (offered) node.setAttribute("role", "status");
    else node.removeAttribute("role");
    if (node.textContent !== text) node.textContent = text;
  }
  function findEditableConstraint(value, verified) {
    if (!verified || value.can_prepare !== false || !Array.isArray(value.review.issues) ||
        !Array.isArray(value.preview_findings)) return null;
    const {state, review: savedReview, preview_findings: holds} = value;
    const originalIssue = (code, path) => savedReview.issues.some(i => i?.code === code && i.path === path);
    if (state === "invalid_request" && savedReview.manifest === null) {
      if (originalIssue("UNSUPPORTED_REQUIREMENT", "$.required_video_modes"))
        return {field: "modes", help: "This offline profile cannot meet an explicitly required mode. Review the required modes and supply a compatible response. The saved review will not change."};
      if (originalIssue("DURATION_POLICY", "$.duration_policy"))
        return {field: "target", help: "Check the preferred length, maximum and optional minimum against the original brief. The saved review will not change."};
    }
    if (state === "rejected" && savedReview.manifest === null) {
      if (isQuoteCap(value.planning_quote_constraint_cents) && originalIssue("ESTIMATE_EXCEEDS_BUDGET", "$.shots"))
        return {field: "quote-cap", help: "The known video estimate alone exceeds this draft’s planning ceiling. Review the ceiling or revise the plan. This is not a complete quote or spending approval."};
      if (originalIssue("MISSING_FIELD", "$.duration_policy.target_frames") ||
          originalIssue("BRIEF_DURATION_CHANGED", "$.manifest.duration_policy"))
        return {field: "response", help: "Supply a corrected response whose duration matches the original brief. The saved review will not change."};
      if (savedReview.issues.some(i =>
        (i?.code === "UNKNOWN_CAPABILITY" && /^\$\.shots\[[0-9]+\]\.generation\.capability_id$/.test(i.path)) ||
        (i?.code === "UNSUPPORTED_MODE" && /^\$\.shots\[[0-9]+\]\.generation\.mode$/.test(i.path))))
        return {field: "response", help: "Supply a corrected response using supported local media settings. The saved review will not change."};
    }
    if (state === "valid_draft" && savedReview.manifest && typeof savedReview.manifest === "object" &&
        holds.some(i => i?.code === "OFFLINE_CONDITIONING_UNSUPPORTED" && i.path === "$.shots"))
      return {field: "response", help: "The local preview cannot use reference conditioning. Supply a compatible response without changing the original saved review."};
    return null;
  }
  // Match only planned intervals, never words. One full voice take can
  // straddle several shots, even if the claim mentions only one of them.
  function renderClaimChecks(r, events, shots, audio) {
    const sources = new Map(r.sources.map(s => [s.id, s]));
    const chronological = track => [...track].sort((a, b) => a.start_frame - b.start_frame);
    const video = chronological(r.manifest.timeline.video);
    const voice = chronological(r.manifest.timeline.audio).filter(a => audio.get(a.audio_id).kind === "narration");
    const end = p => p.start_frame + p.duration_frames;
    const span = p => `${seconds(p.start_frame)} → ${seconds(end(p))}`;
    const linked = new Set();
    for (const claim of r.claims) {
      const item = el("li"), details = el("details");
      item.append(el("strong", claim.statement), el("p", `Draft label: ${claim.basis.replaceAll("_", " ")} · supplied source IDs: ${claim.source_ids.join(", ") || "none"} · events: ${claim.event_ids.join(", ")}`));
      if (!claim.source_ids.length) item.append(el("p", "No supplied source. Check the inference before using it as a fact."));
      const coverage = video.filter(v => shots.get(v.shot_id).event_ids.some(id => claim.event_ids.includes(id)));
      const speech = voice.filter(a => coverage.some(v => a.start_frame < end(v) && v.start_frame < end(a)));
      for (const a of speech) linked.add(a.id);
      const summary = el("summary", `Compare sources, shots and speech · ${claim.id}`);
      const body = el("div");
      details.append(summary, body);
      // Don't duplicate long source records in every collapsed claim.
      details.addEventListener("toggle", () => {
        body.replaceChildren();
        if (!details.open) return;
        for (const id of claim.source_ids) {
          const source = sources.get(id);
          body.append(el("strong", `Supplied source · ${source.title} · ${id}`), el("p", source.text));
        }
        for (const id of claim.event_ids) body.append(el("p", `${id}: ${events.get(id).description}`));
        for (const placement of coverage) {
          const shot = shots.get(placement.shot_id);
          body.append(el("strong", `${shot.id} · ${span(placement)}`), el("p", shot.prompt));
        }
        if (!speech.length) body.append(el("p", "No planned speech overlaps these shots. Check the visual claim separately."));
        for (const a of speech) {
          const take = audio.get(a.audio_id);
          body.append(el("strong", `Full narration text · ${take.id} · planned placement ${span(a)}`), el("p", take.text));
        }
      });
      item.append(details); $("claims").append(item);
    }
    if (r.brief.factual_mode === "nonfiction") {
      for (const a of voice) if (!linked.has(a.id)) $("claims").append(el("li",
        `No claim links to a shot during ${a.audio_id} · ${span(a)}. Check this passage for unsupported facts: ${audio.get(a.audio_id).text}`));
    }
  }
  function renderReview(value) {
    checkScope(value.scope);
    if (value.job_id !== saved.selected.job) throw new Error("The returned plan does not match the selected saved job.");
    review = value; $("detail").hidden = false;
    const r = value.review, m = r.manifest;
    const policy = r.brief.duration_policy || {};
    const offered = preflightHistoryOffered || hasPreflight(value);
    const readDuration = frames => !offered || (Number.isSafeInteger(frames) && frames > 0)
      ? seconds(frames) : "Not stated in saved input";
    const verified = preflightHistoryVerified && trustedPreflight(value);
    showProfile(offered, verified);
    constraintEdit = findEditableConstraint(value, verified);
    $("edit-constraint-help").textContent = constraintEdit?.help || "";
    facts($("state"), [["Saved state", value.state], ["Original intent", r.brief.factual_mode], ["Source support", "Unverified supplied material"],
      ["Response origin", "Caller-supplied import; no model call"], ["Optional minimum", policy.minimum_frames === null ? "Disabled" : readDuration(policy.minimum_frames)],
      ["Preferred length", readDuration(policy.target_frames)], ["Maximum", readDuration(policy.maximum_frames)],
      ...(m ? [["Planned cut", `${seconds(m.timeline.duration_frames)} · ${m.timeline.video.length} ${m.timeline.video.length === 1 ? "shot" : "shots"}`]] : []),
      ["Planning budget ceiling", isQuoteCap(value.planning_quote_constraint_cents)
        ? `${dollars(value.planning_quote_constraint_cents)} USD · not spending approval`
        : value.planning_quote_constraint_cents === null ? "Not set" : "Not available"],
      ...(!offered ? [["Paid generation estimate", offlineEstimate], ["Source revision", value.source_context_revision_id]] : [])]);
    estimateLine = exposureLine = null;
    if (offered) {
      estimateLine = el("dd", verified ? offlineEstimate : noVerifiedEstimate);
      exposureLine = el("dd", verified ? "No paid spending authorized" : noVerifiedExposure);
      $("state").append(el("dt", "Paid generation estimate"), estimateLine, el("dt", "Authorized paid exposure"), exposureLine,
        el("dt", "Source revision"), el("dd", value.source_context_revision_id));
    }
    $("brief-view").textContent = r.brief.brief;
    $("issues").replaceChildren(...r.issues.map(i => el("li", `${i.code}: ${i.message}${i.path ? ` (${i.path})` : ""}${i.action ? ` — ${i.action}` : ""}`)));
    for (const i of value.preview_findings || []) {
      $("issues").append(el("li", `Offline preview · ${i.code}: ${i.message}${i.path ? ` (${i.path})` : ""} ${i.action}`));
    }
    for (const id of ["scenes", "shots", "audio", "claims", "sources-view", "attempts", "plans"]) $(id).replaceChildren();
    if (m) {
      const events = new Map(m.events.map(e => [e.id, e])), shots = new Map(m.shots.map(s => [s.id, s])), audio = new Map(m.audio.map(a => [a.id, a]));
      renderClaimChecks(r, events, shots, audio);
      for (const scene of m.scenes) { const item = el("li"); item.append(el("strong", scene.description), el("p", scene.event_ids.map(id => events.get(id)?.description || id).join(" → "))); $("scenes").append(item); }
      for (const placement of [...m.timeline.video].sort((a, b) => a.start_frame - b.start_frame)) {
        const shot = shots.get(placement.shot_id), item = el("li");
        item.append(el("strong", `${seconds(placement.start_frame)} → ${seconds(placement.start_frame + placement.duration_frames)} · ${shot.purpose}`),
          el("p", `${shot.scene_id} · ${placement.shot_id} · ${seconds(placement.duration_frames)} of planned moving footage`), el("p", shot.prompt));
        for (const state of shot.entity_states) item.append(el("p", `${state.entity_id}: ${state.start_state} → ${state.end_state}${state.change_reason ? `; ${state.change_reason}` : ""}`));
        if (shot.repeat_reason) item.append(el("p", `Intentional return: ${shot.repeat_reason}`));
        $("shots").append(item);
      }
      for (const placement of [...m.timeline.audio].sort((a, b) => a.start_frame - b.start_frame)) {
        const source = audio.get(placement.audio_id), item = el("li"), cuts = m.timeline.video.filter(v => v.start_frame > placement.start_frame && v.start_frame < placement.start_frame + placement.duration_frames).length;
        item.append(el("strong", `${source.kind === "silence" ? "Intentional silence" : "English narration"} · ${seconds(placement.start_frame)} → ${seconds(placement.start_frame + placement.duration_frames)}`),
          el("p", source.kind === "silence" ? "Explicit silent placement." : source.text), el("p", `Planned timing; crosses ${cuts} visual cut${cuts === 1 ? "" : "s"}. Actual speech timing still requires measurement.`));
        $("audio").append(item);
      }
    } else $("scenes").append(el("li", "No valid structured manifest is available. The rejection is retained."));
    for (const source of r.sources) { const item = el("section"); item.append(el("h3", `${source.title} · ${source.id}`), el("p", source.text)); if (source.url) item.append(el("p", `Supplied URL, not fetched or verified: ${source.url}`)); $("sources-view").append(item); }
    if (!r.sources.length) $("sources-view").append(el("p", "No sources were supplied."));
    for (const attempt of r.attempts) $("attempts").append(el("li", `Attempt ${attempt.number}: ${attempt.response_recorded ? "original response retained" : "response uncertain"}; ${attempt.issues.map(i => i.code).join(", ") || "no structural finding"}.`));
    for (const item of value.plans) {
      if (!patterns.plan.test(item.plan_id)) throw new Error("A saved preview link is invalid.");
      const row = el("li"); row.append(link(`${item.admission ? "Admitted preview" : "Saved preview decision"} · ${new Date(item.created_at * 1000).toLocaleString()}`, pageLink(value.job_id, item.plan_id))); $("plans").append(row);
    }
  }
  function renderPlan(value) {
    checkScope(value.scope);
    if (value.job_id !== saved.selected.job || value.plan_id !== saved.selected.plan) throw new Error("The returned decision does not match the selected plan.");
    plan = value;
    $("plan-status").textContent = value.admission ? "This exact decision already has a saved local run. Retry never creates a second one." : value.current_binding ?
      `Current saved decision, valid until ${new Date(value.expires_at * 1000).toLocaleString()}. Starting it requires the separate button below.` : `Admission held: ${value.hold_reason}. Its original decision remains retained.`;
  }
  function renderRun(value, origin) {
    checkScope(value.scope); checkScope(origin.scope);
    if (value.id !== saved.selected.run || origin.run_id !== value.id || origin.plan_id !== saved.selected.plan || origin.job_id !== saved.selected.job) throw new Error("The run is not bound to this original director decision.");
    run = value; $("run-section").hidden = false;
    facts($("run-state"), [["State", value.state], ["Run", value.id], ["Original source lineage", origin.lineage_kind],
      ["Explicit timing edits", origin.origin.edits.length], ["Factual approval", "Not established"], ["Scene quality", "Local calibration media only"]]);
    $("run-links").replaceChildren(link("Inspect original source lineage", `/api/v3/runs/${value.id}/director-lineage`));
    $("timing").hidden = !["review", "hold"].includes(value.state);
    if (value.state === "review") $("run-links").append(link("Review this saved export", `/reviews/${value.id}`));
    const exports = value.exports || [], render = exports.find(e => e.label === "Clean video"), api = `/api/v3/runs/${value.id}`;
    if (exports.some(e => !/^asset_[a-f0-9]{32}$/.test(e.revision_id) || e.url !== `${api}/exports/${e.revision_id}`)) throw new Error("The saved export links could not be verified.");
    if (value.state === "review" && render) {
      const src = pin(render.url);
      if (src !== activeMedia) { unloadMedia(); activeMedia = src; $("video").src = src; }
      $("video").hidden = false;
      for (const item of exports) $("run-links").append(link(`Download ${item.label.toLowerCase()}`, item.url));
    } else unloadMedia();
  }
  async function refresh() {
    if (busy || halted) return;
    disarmRejection();
    const token = ++generation; controller?.abort(); controller = new AbortController(); checked = false;
    resetPreflight(); controls();
    const current = () => token === generation && !halted;
    try {
      const history = await request(`${base}/jobs`, undefined, controller.signal); if (!current()) return;
      checkScope(history.scope);
      preflightHistoryOffered = hasPreflight(history);
      preflightHistoryVerified = trustedPreflight(history);
      showProfile(preflightHistoryOffered, preflightHistoryVerified);
      $("jobs").replaceChildren();
      for (const item of history.jobs) {
        if (!patterns.job.test(item.id)) throw new Error("A saved plan link could not be checked.");
        const row = el("li"); row.append(link(`Imported plan · ${new Date(item.created * 1000).toLocaleString()} · ${item.request_id}`, pageLink(item.id))); $("jobs").append(row);
      }
      if (!history.jobs.length) $("jobs").append(el("li", "No imported plans yet."));
      if (saved.selected.job) {
        const value = await request(`${base}/jobs/${saved.selected.job}/review`, undefined, controller.signal); if (!current()) return; renderReview(value);
        if (saved.selected.plan) {
          const decision = await request(`${base}/execution-plans/${saved.selected.plan}`, undefined, controller.signal); if (!current()) return; renderPlan(decision);
          if (!saved.selected.run && decision.admission) saved.selected.run = decision.admission.run_id;
          if (saved.selected.run) {
            const r = await request(`/api/v3/runs/${saved.selected.run}`, undefined, controller.signal); if (!current()) return;
            const origin = await request(`/api/v3/runs/${saved.selected.run}/director-lineage`, undefined, controller.signal); if (!current()) return; renderRun(r, origin);
          }
        }
        if (saved.selected.timing) {
          const proposal = await request(`/api/v3/timing-plans/${saved.selected.timing}`, undefined, controller.signal); if (!current()) return;
          renderTimingPlan(proposal);
        }
      }
      if (createNonce && !handoffUsed && createHandoff.available()) {
        try { await createHandoff.verify(scope); if (!current()) return; handoffEligible = true; }
        catch (_) { if (!current()) return; handoffEligible = false; }
      }
      checked = true;
      // Only after verified scope, keep any older/inconsistent diagnosis as
      // history without allowing it to reopen the original pending request.
      const retired = retireRejection(saved.pending);
      if (!persist() && retired) return;
      status(saved.pending ? "Saved state read. The original unfinished save still needs an explicit retry." : "Saved state checked. Imports, preview decisions and admissions each require an explicit action.");
    } catch (e) { if (current()) { resetPreflight(); unloadMedia(); error(e.message, true); status("Saved state could not be checked. Inputs and unfinished saves are retained."); } }
    finally { if (current()) controls(); }
  }
  function identityChanged() { pendingDurationBytes = null; disarmRejection(); generation++; controller?.abort(); checked = false; review = plan = run = timing = timingPlan = null; resetPreflight(); unloadMedia(); $("detail").hidden = true; $("run-section").hidden = true; $("timing-form").hidden = true; $("local-confirm").checked = false; }
  function selectJob(job) {
    if (!patterns.job.test(job)) throw new Error("The returned job identifier is invalid.");
    if (saved.selected.job !== job) { saved.selected = {job, plan: "", run: "", timing: ""}; }
    history.replaceState(null, "", pin(pageLink(job, saved.selected.plan)));
  }
  function queue(p) {
    if (saved.pending) throw new Error("Retry the exact unfinished save before starting a different request.");
    if (!validPending(p)) throw new Error("The request could not be retained safely.");
    if (new TextEncoder().encode(p.body).length > 262144) throw new Error("The complete request exceeds the supported size. Reduce the supplied input before saving.");
    saved.pending = p;
    if (!persist()) return;
    return sendPending();
  }
  function definitiveRejection(p, e) {
    if (["admit", "edit"].includes(p.kind) && e.status === 409 && e.code === "ADMISSION_NOT_COMMITTED") {
      const result = e.details?.length === 1 ? e.details[0] : null;
      return result?.status === "rejected" && result.safe_to_start_new === true
        && result.request_id === JSON.parse(p.body).request_id
        && result.scope?.account_id === account && result.scope?.workspace_id === workspace;
    }
    // These validation responses precede insertion. 409/429/503/500 and all
    // unknown acknowledgements remain pending and cannot be discarded here.
    if (![400, 422].includes(e.status)) return false;
    return (p.kind === "timing" && /^(TIMING_(FIELDS|REQUEST_ID|PARENT|REASON|DECISIONS|DECISION|PLACEMENT_SET|COVERAGE_MISMATCH|DURATION_POLICY|PLAN_INVALID|SOURCE_BOUNDS)|INVALID_PLAN)$/.test(e.code || ""))
      || (["context", "job"].includes(p.kind) && /^(REQUEST_(FIELDS|SIZE)|DIRECTOR_(REQUEST|CONTEXT|SOURCES|SOURCE|BRIEF|RESPONSES|FIELDS|INPUT_LIMIT|REQUEST_ID|MODE|QUOTE))/.test(e.code || ""));
  }
  async function sendPending() {
    if (busy || halted || !storageOK || !saved.pending) return;
    disarmRejection();
    busy = true; const token = ++generation; controller?.abort(); controller = new AbortController(); error(""); controls();
    const current = () => token === generation && !halted;
    let completed = false;
    try {
      while (saved.pending && current()) {
        const p = saved.pending;
        // Sending the same save starts a new attempt to learn its outcome.
        // Keep the older diagnosis, but do not let it authorize a revision
        // once this request could have been recorded.
        const retiredRejection = retireRejection(p);
        if (!persist()) return;
        if (retiredRejection) controls();
        const result = await request(p.path, p.body, controller.signal); if (!current()) return;
        if (p.kind === "context") {
          if (!patterns.context.test(result.revision_id) || result.scope?.account_id !== account || result.scope?.workspace_id !== workspace) throw new Error("The saved source context could not be checked.");
          // The job's original body and ID existed before the first write. Only
          // the acknowledged immutable context identity is added to it.
          saved.pending = {kind: "job", path: `${base}/jobs`, body: JSON.stringify({api_version: version, ...p.continuation, source_context_revision_id: result.revision_id})};
          if (!validPending(saved.pending) || !persist()) return;
          continue;
        }
        if (p.kind === "job") { checkScope(result.scope); selectJob(result.job_id); }
        else if (p.kind === "prepare") {
          checkScope(result.scope); if (result.job_id !== p.job || !patterns.plan.test(result.plan_id)) throw new Error("The saved decision identity could not be checked.");
          saved.selected = {job: p.job, plan: result.plan_id, run: "", timing: ""}; selectJob(p.job);
        } else if (p.kind === "admit") {
          if (result.plan_id !== p.plan || !patterns.run.test(result.id)) throw new Error("The saved local run identity could not be checked.");
          saved.selected = {job: p.job, plan: p.plan, run: result.id, timing: ""}; selectJob(p.job);
        } else if (p.kind === "timing") {
          checkScope(result.scope); if (result.parent?.run_id !== p.run || !patterns.timing.test(result.plan_id)) throw new Error("The saved timing decision identity could not be checked.");
          saved.selected = {job: p.job, plan: p.plan, run: p.run, timing: result.plan_id};
        } else if (p.kind === "edit") {
          if (result.root_plan_id !== p.plan || result.timing_plan_id !== p.timing || !patterns.run.test(result.id)) throw new Error("The saved edit lineage identity could not be checked.");
          saved.selected = {job: p.job, plan: p.plan, run: result.id, timing: ""}; timing = timingPlan = null; $("timing-form").hidden = true;
        }
        saved.pending = null;
        if (!persist()) return;
        completed = true;
      }
    } catch (e) {
      if (current()) {
        if (saved.pending && definitiveRejection(saved.pending, e)) {
          const admission = ["admit", "edit"].includes(saved.pending.kind);
          saved.pending.rejected = `${e.code}: ${e.message}`;
          if (!persist()) return;
          if (checked && document.visibilityState === "visible") {
            const editSources = saved.pending.kind === "context" && e.status === 400 && e.code === "DIRECTOR_SOURCES";
            rejectionProof = {pending: saved.pending, generation: token, body: saved.pending.body, path: saved.pending.path, editSources};
            error((admission ? "The studio confirmed this request did not queue a run. " : "The studio rejected this step before it was saved. ")
              + (editSources ? "Check Source records: use up to eight short excerpts, each with a unique ID, a title, and an HTTPS URL or null. " : "")
              + "Choose Keep the rejection and start a revised request to make changes.", true);
          } else {
            error("The studio reported a refusal. No revision is available from this check. Use Retry the same save for a current result.", true);
          }
        } else {
          error("Could not confirm whether this save finished. Refresh saved state to check, or use Retry the same save to keep the original request.", true);
        }
        status("The exact original save remains retained. A retry never uses edited fields.");
      }
    } finally { if (current()) { busy = false; controls(); } }
    if (completed && current()) {
      review = plan = run = timing = timingPlan = null; unloadMedia();
      $("detail").hidden = true; $("run-section").hidden = true; $("timing-form").hidden = true;
      await refresh(); if (!halted) $("state-title").focus();
    }
  }
  function requestID() { return crypto.randomUUID(); }
  function integer(value, low, high, label) {
    if (!/^\d+$/.test(value.trim())) throw new Error(`${label} must be a whole number.`);
    const number = Number(value); if (!Number.isSafeInteger(number) || number < low || number > high) throw new Error(`${label} must be between ${low} and ${high}.`); return number;
  }
  function quoteCap(value) {
    const input = value.trim();
    if (!input) return null;
    const match = /^(\d{1,5})(?:\.(\d{1,2}))?$/.exec(input);
    const cents = match ? Number(match[1]) * 100 + Number((match[2] || "").padEnd(2, "0")) : NaN;
    if (!isQuoteCap(cents)) throw new Error("Planning budget must be $0.01–$10,000.00 USD using up to two decimal places. Nothing was sent.");
    return cents;
  }
  class DurationProposalInputError extends Error {
    constructor(field, message) { super(message + " Nothing was sent."); this.field = field; }
  }

  class DurationProposalSizeError extends Error {}

  function durationProposalField(field, read, message) {
    try { return read(); }
    catch (_) { throw new DurationProposalInputError(field, message); }
  }

  function durationProposalList(field, message) {
    return durationProposalField(field, () => {
      const list = JSON.parse($(field).value);
      if (!Array.isArray(list)) throw new Error();
      return list;
    }, message);
  }

  function durationProposalPayload() {
    const maximum = durationProposalField("maximum", () => integer($("maximum").value, 15, 60, "Maximum length"),
      "Enter an original maximum from 15 to 60 whole seconds.");
    const minimum = $("minimum-mode").value === "on"
      ? durationProposalField("minimum", () => integer($("minimum").value, 15, maximum, "Original minimum"),
        "Enter a whole-second minimum of at least 15, no longer than the original maximum, or choose No minimum.") * 30 : null;
    const sources = durationProposalList("sources", "Enter source records as a JSON list, or use [] for none.");
    const modes = durationProposalList("modes", "Enter required generation modes as a JSON list, or use [] for none.");
    const ceiling = durationProposalField("quote-cap", () => quoteCap($("quote-cap").value),
      "Enter a planning budget ceiling from $0.01 to $10,000.00 USD with up to two decimal places, or leave it blank.");
    const body = JSON.stringify({api_version: version,
      duration_intent: {schema_version: "cutline.duration-intent.v1", minimum_frames: minimum, preferred_frames: null},
      maximum_frames: maximum * 30, quote_ceiling_cents: ceiling, sources, response: $("response").value,
      brief: {brief: $("brief").value, genre: $("genre").value.trim() || "Unspecified",
        audience: $("audience").value.trim() || "Unspecified", narration: $("narration").value,
        factual_mode: $("factual").value, required_video_modes: modes}});
    if (new TextEncoder().encode(body).length > 262144) throw new DurationProposalSizeError();
    return body;
  }
  async function showDurationProposal() {
    if ($("duration-proposal-check").disabled || !durationProposalActive()) return;
    clearDurationProposal();
    const output = $("duration-proposal-status"), token = durationProposalEpoch, view = generation;
    const signal = new AbortController();
    const current = () => token === durationProposalEpoch && view === generation && !signal.signal.aborted
      && durationProposalActive();
    durationProposalController = signal; controls();
    try {
      let body;
      try { body = durationProposalPayload(); }
      catch (cause) {
        if (cause instanceof DurationProposalInputError && current()) {
          output.textContent = cause.message;
          const field = $(cause.field), details = field.closest("details");
          if (details) details.open = true;
          field.focus();
        } else if (cause instanceof DurationProposalSizeError && current()) {
          output.textContent = "This draft is too large to preview. Shorten the brief, saved response or source excerpts, then try again. Nothing was sent.";
        } else if (current()) {
          output.textContent = "The supplied draft could not be checked here. Nothing was sent.";
        }
        return;
      }
      output.textContent = "Checking the supplied plan…";
      const value = await request(base + "/duration-proposal", body, signal.signal);
      if (!current() || durationProposalPayload() !== body) return;
      if (!exactKeys(value.scope, "account_id,workspace_id")
          || typeof value.scope.account_id !== "string" || typeof value.scope.workspace_id !== "string")
        throw new Error();
      checkScope(value.scope);
      const bound = JSON.parse(body), low = bound.duration_intent.minimum_frames ?? 450;
      const frames = n => Number.isInteger(n) && n >= low && n <= bound.maximum_frames;
      if (!exactKeys(value, "api_version,fps,length_adopted,planned_frames,preview_digest,proposed_preferred_frames,provider_dispatch_authorized,requested_preferred_frames,schema_version,scope")
          || value.schema_version !== "cutline.director-duration-proposal.v1" || value.fps !== 30
          || value.requested_preferred_frames !== null || value.length_adopted !== false || value.provider_dispatch_authorized !== false
          || typeof value.preview_digest !== "string" || value.preview_digest.length !== 64
          || !/^[a-f0-9]{64}$/.test(value.preview_digest) || !frames(value.proposed_preferred_frames) || !frames(value.planned_frames))
        throw new Error();
      output.textContent = "No preferred length set. The supplied plan proposes " + seconds(value.proposed_preferred_frames)
        + ". Its planned timeline is " + seconds(value.planned_frames) + ". No length was adopted.";
      if (durationActionsOffered) {
        durationChoice = {body,value};
        if (durationPointer) $("duration-actions-status").textContent = "Check the original saved receipt before starting another action.";
      }
    } catch (e) {
      if (current()) output.textContent = /^DURATION_/.test(e.code || "")
        ? e.message : "The duration proposal could not be checked. No length was adopted.";
    } finally {
      if (token === durationProposalEpoch) { durationProposalController = null; controls(); }
    }
  }
  function refreshDurationActions() {
    if (!durationActionsOffered) return;
    const open = !halted && (durationPointer || durationProposalEligible() && checkingWithoutPreference());
    $("duration-actions").hidden = !open;
    const ready = open && checked && !durationAction && durationStorageOK && !busy && !saved.pending
      && document.visibilityState === "visible";
    const activeWriter = ready && durationWriteOffered && durationProposalActive();
    $("duration-freeze").disabled = !activeWriter || !durationChoice || !!durationPointer;
    $("duration-adopt").disabled = !activeWriter || !durationChoice || !durationEvidence || !!durationPointer?.adopt;
    const retry = pendingDurationBytes && pendingDurationBytes.pointer === durationPointer && !durationKnown;
    $("duration-retry").hidden = !retry;
    $("duration-retry").disabled = !activeWriter || !retry || durationChoice?.body !== pendingDurationBytes.preview;
    $("duration-receipt").disabled = !ready || !durationPointer;
    $("duration-new-draft").disabled = !ready || !durationWriteOffered || !durationKnown || !durationPointer;
  }

  function shaPointer(bytes) {
    return crypto.subtle.digest("SHA-256", new TextEncoder().encode(bytes))
      .then(digest => [...new Uint8Array(digest)].map(x => x.toString(16).padStart(2,"0")).join(""));
  }

  function durationReceipt(p, value) {
    if (!exactKeys(value,"api_version,preview_digest,replayed,snapshot_sha256,witness,witness_sha256")
        || value.preview_digest !== p.preview || value.snapshot_sha256 !== p.snapshot
        || typeof value.replayed !== "boolean" || !durationHash(value.witness_sha256)) throw new Error();
    const d = value.witness;
    checkScope(d?.scope);
    if (d?.schema_version !== "cutline.director-draft-witness.v1" || d.request_id !== p.freeze
        || d.draft_id !== p.draft || d.generation !== 1 || d.original_intent?.preferred_frames !== null
        || d.length_adopted !== false || d.provider_dispatch_authorized !== false || d.fps !== 30
        || !validDurationFrames(d.proposed_preferred_frames) || !validDurationFrames(d.planned_frames)) throw new Error();
    return d;
  }

  function adoptedDuration(p, value) {
    if (!exactKeys(value,"api_version,authority_epoch,draft_id,receipt,receipt_sha256,replayed,witness_sha256")
        || value.authority_epoch !== p.epoch || value.draft_id !== p.draft || value.witness_sha256 !== p.witness
        || typeof value.replayed !== "boolean" || !durationHash(value.receipt_sha256)) throw new Error();
    const r = value.receipt;
    checkScope(r?.binding?.scope);
    if (r?.schema_version !== "cutline.director-duration-adoption-receipt.v1" || r.request_id !== p.adopt
        || r.binding?.draft_revision_id !== p.freeze || r.binding?.input_digests?.preview_sha256 !== p.preview
        || r.binding?.original_intent?.preferred_frames !== null || r.binding?.fps !== 30
        || !validDurationFrames(r.adopted_preferred_frames) || !validDurationFrames(r.binding.planned_frames)
        || r.adopted_preferred_frames !== r.binding.proposed_preferred_frames
        || r.import_started !== false || r.provider_dispatch_authorized !== false) throw new Error();
    return r;
  }

  function rememberDuration(p) {
    try {
      if (!validDurationPointer(p)) throw new Error();
      sessionStorage.setItem(durationStorageKey, JSON.stringify(p));
      durationPointer = p;
      return true;
    } catch (_) {
      durationStorageOK = false;
      $("duration-actions-status").textContent = "This tab couldn’t retain the exact receipt reference. No further action will be sent.";
      controls();
      return false;
    }
  }

  function durationLookup(p) {
    return {api_version: version, request_id: p.freeze, draft_id: p.draft,
      preview_digest: p.preview, snapshot_sha256: p.snapshot};
  }

  function adoptedAction(p, confirm) {
    return {...durationLookup(p), request_id: p.adopt, schema_version: "cutline.director-duration-adopt-frozen.v2",
      authority_epoch: p.epoch,
      freeze_request_id: p.freeze, witness_sha256: p.witness, generation: 1,
      ...(confirm ? {confirmed_use_proposed_length: true} : {})};
  }

  function adoptionDefinitelyNotAdmitted(p, value) {
    return exactKeys(value,"api_version,authority_epoch,draft_id,freeze_request_id,generation,outcome,preview_digest,request_id,schema_version,snapshot_sha256,witness_sha256")
      && value.schema_version === "cutline.director-duration-adoption-nonadmission.v1"
      && value.outcome === "different_request_permanently_owns_frozen_revision"
      && value.authority_epoch === p.epoch && value.request_id === p.adopt && value.draft_id === p.draft
      && value.freeze_request_id === p.freeze && value.generation === 1 && value.witness_sha256 === p.witness
      && value.preview_digest === p.preview && value.snapshot_sha256 === p.snapshot;
  }

  function showAdoptionNonadmission() {
    // Keep the exact pending reference until an explicit Start another click.
    // Never enable another attempt against the already-used frozen revision.
    pendingDurationBytes = null; durationEvidence = null; durationKnown = true;
    $("duration-actions-status").textContent = "A different saved action already used this draft. The original reference is kept here. Start another draft to continue.";
  }

  async function sendExactDuration(p, savedBytes, choice, signal, current) {
    if (p !== durationPointer || savedBytes !== pendingDurationBytes || savedBytes.pointer !== p
        || choice?.body !== savedBytes.preview || durationProposalPayload() !== savedBytes.preview
        || !current()) return;
    const output = $("duration-actions-status");
    output.textContent = p.adopt ? "Saving the suggested duration for this draft…" : "Saving checked draft fingerprints…";
    const value = await request(savedBytes.path, savedBytes.body, signal, savedBytes.command,
                                p.adopt ? undefined : p.epoch);
    if (!current() || durationPointer !== p || durationProposalPayload() !== savedBytes.preview) return;
    if (p.adopt) {
      if (adoptionDefinitelyNotAdmitted(p,value)) { showAdoptionNonadmission(); return; }
      const r = adoptedDuration(p,value);
      if (r.adopted_preferred_frames !== choice.value.proposed_preferred_frames || r.binding.planned_frames !== choice.value.planned_frames) throw new Error();
      pendingDurationBytes = null; durationKnown = true; durationEvidence = null;
      output.textContent = "Saved duration: " + seconds(r.adopted_preferred_frames) + ". Planned timeline: " +
        seconds(r.binding.planned_frames) + ". Original preference unchanged. No import or paid work started.";
    } else {
      const d = durationReceipt(p,value);
      if (d.planned_frames !== choice.value.planned_frames || d.proposed_preferred_frames !== choice.value.proposed_preferred_frames) throw new Error();
      if (!rememberDuration({...p,witness:value.witness_sha256})) return;
      pendingDurationBytes = null; durationEvidence = value.witness_sha256; durationKnown = true;
      output.textContent = "Draft evidence saved. No preferred duration has been set.";
    }
  }

  async function performDurationAction(kind) {
    const button = $(kind === "recover" ? "duration-receipt" : "duration-" + kind);
    if (!durationActionsOffered || button.disabled || durationAction) return;
    const run = new AbortController(), epoch = durationProposalEpoch, page = generation;
    const current = () => durationAction === run && epoch === durationProposalEpoch && page === generation
      && !run.signal.aborted && (kind === "recover" ? checked && !halted && !saved.pending && document.visibilityState === "visible" : durationProposalActive());
    const output = $("duration-actions-status");
    durationAction = run; durationKnown = false; controls();
    try {
      const choice = durationChoice;
      if (kind === "freeze") {
        if (!choice || durationProposalPayload() !== choice.body) throw new Error();
        const p = {identity, epoch: durationEpoch, draft: requestID().replaceAll("-",""), freeze: requestID().replaceAll("-",""),
          preview: choice.value.preview_digest, snapshot: await shaPointer(choice.body), witness: null, adopt: null};
        if (!current() || durationProposalPayload() !== choice.body) return;
        if (!rememberDuration(p)) return;
        const command = ["freeze-v2",p.freeze,p.draft,"0","-",p.preview,p.snapshot,"save-digest-only"].join(".");
        pendingDurationBytes = Object.freeze({pointer:p, path:base + "/draft-freeze", body:choice.body, preview:choice.body, command});
        await sendExactDuration(p,pendingDurationBytes,choice,run.signal,current);
      } else if (kind === "adopt") {
        const savedPointer = durationPointer;
        if (!choice || !durationEvidence || savedPointer?.witness !== durationEvidence
            || savedPointer.preview !== choice.value.preview_digest || durationProposalPayload() !== choice.body) throw new Error();
        const hash = await shaPointer(choice.body);
        if (!current() || durationPointer !== savedPointer || durationProposalPayload() !== choice.body) return;
        if (hash !== savedPointer.snapshot) throw new Error();
        const p = {...savedPointer,adopt:requestID().replaceAll("-","")};
        if (!rememberDuration(p)) return;
        pendingDurationBytes = Object.freeze({pointer:p, path:base + "/duration-adoption",
          body:JSON.stringify(adoptedAction(p,true)), preview:choice.body});
        await sendExactDuration(p,pendingDurationBytes,choice,run.signal,current);
      } else if (kind === "retry") {
        if (!pendingDurationBytes || !durationPointer) return;
        await sendExactDuration(durationPointer,pendingDurationBytes,choice,run.signal,current);
      } else {
        const p = durationPointer;
        if (!p) return;
        output.textContent = "Checking the exact saved receipt. No action is being repeated…";
        if (p.adopt) {
          const value = await request(base + "/duration-adoption/receipt",JSON.stringify(adoptedAction(p,false)),run.signal);
          if (!current() || durationPointer !== p) return;
          if (adoptionDefinitelyNotAdmitted(p,value)) { showAdoptionNonadmission(); return; }
          const r = adoptedDuration(p,value); pendingDurationBytes = null; durationKnown = true;
          output.textContent = "Previous saved duration: " + seconds(r.adopted_preferred_frames) + ". Planned timeline: " +
            seconds(r.binding.planned_frames) + ". This check did not start any work.";
        } else {
          const value = await request(base + "/draft-freeze/receipt",JSON.stringify({...durationLookup(p),
            schema_version:"cutline.director-draft-freeze-receipt-query.v2"}),run.signal);
          if (!current() || durationPointer !== p) return;
          const d = durationReceipt(p,value);
          if (!rememberDuration({...p,witness:value.witness_sha256})) return;
          pendingDurationBytes = null; durationKnown = true;
          output.textContent = "Previous draft evidence verified. Check the same current preview before using its duration.";
          if (choice && choice.value.preview_digest === p.preview && durationProposalPayload() === choice.body) {
            const hash = await shaPointer(choice.body);
            if (!current() || durationProposalPayload() !== choice.body) return;
            if (hash === p.snapshot && d.planned_frames === choice.value.planned_frames
                && d.proposed_preferred_frames === choice.value.proposed_preferred_frames) {
              durationEvidence = value.witness_sha256;
              output.textContent = "Draft evidence verified against the current preview. No preferred duration has been set.";
            }
          }
        }
      }
    } catch (_) {
      if (current()) output.textContent = durationPointer
        ? pendingDurationBytes?.pointer === durationPointer
          ? "The saved result wasn’t verified. Check its receipt, or explicitly retry the same action with the original checked draft. Nothing will retry automatically."
          : "The saved result wasn’t verified. You can still check its receipt. This page no longer has the original request bytes; it cannot retry the action."
        : "This draft could not be checked safely. No action was sent.";
    } finally {
      if (durationAction === run) { durationAction = null; controls(); }
    }
  }

  function importPayload() {
    const target = integer($("target").value, 15, 60, "Preferred length"), maximum = integer($("maximum").value, target, 60, "Maximum length");
    const floorEnabled = $("minimum-mode").value === "on";
    const floor = floorEnabled ? $("minimum").value.trim() : "";
    if (/^\d+$/.test(floor) && Number(floor) > 60)
      throw new Error("This offline preview supports up to 60 seconds. Your minimum was not shortened and nothing was sent.");
    const minimumSeconds = floorEnabled ? integer(floor, 15, 60, "Original minimum") : null;
    if (minimumSeconds !== null && minimumSeconds > target)
      throw new Error(`The minimum is ${minimumSeconds} s, but the preferred length is ${target} s. Check both against the original brief; the preferred length cannot be below its minimum. Nothing was sent.`);
    const minimum = minimumSeconds === null ? null : minimumSeconds * 30;
    if (!["fiction", "nonfiction"].includes($("factual").value)) throw new Error("Choose fiction or nonfiction explicitly.");
    if (!$("brief").value.trim() || !$("response").value.trim()) throw new Error("Provide the original brief and the saved structured response.");
    if (new TextEncoder().encode($("response").value).length > 262144) throw new Error("The imported response exceeds the supported size.");
    let sources, modes;
    try { sources = JSON.parse($("sources").value); modes = JSON.parse($("modes").value); } catch (_) { throw new Error("Sources and required modes must each be a JSON list."); }
    if (!Array.isArray(sources) || !Array.isArray(modes)) throw new Error("Sources and required modes must each be a JSON list.");
    const brief = {brief: $("brief").value, genre: $("genre").value.trim() || "Unspecified", audience: $("audience").value.trim() || "Unspecified",
      narration: $("narration").value, factual_mode: $("factual").value, duration_policy: {minimum_frames: minimum, target_frames: target * 30, maximum_frames: maximum * 30}, required_video_modes: modes};
    const continuation = {request_id: requestID(), mode: "offline_import", brief, responses: [$("response").value],
      quote_ceiling_cents: quoteCap($("quote-cap").value)};
    if (new TextEncoder().encode(JSON.stringify({api_version: version, ...continuation, source_context_revision_id: `source_context_${"0".repeat(32)}`})).length > 262144)
      throw new Error("The complete saved brief and response exceed the supported request size. Reduce the input before saving its context.");
    return {kind: "context", path: `${base}/contexts`, body: JSON.stringify({api_version: version, request_id: requestID(), sources}), continuation};
  }
  function input(label, id, value, minimum, maximum) {
    const group = el("div"), title = el("label", label), n = el("input"); n.id = id; title.htmlFor = id;
    n.type = "number"; n.min = String(minimum); n.max = String(maximum); n.step = "1"; n.required = true; n.value = value;
    group.append(title, n); return {group, n};
  }
  function timingDraft() {
    if (!timing) return;
    saved.timing[timing.run_id] = {digest: timing.parent_execution_digest, reason: $("timing-reason").value,
      video: Object.fromEntries([...videoFields].map(([id, v]) => [id, {duration: v.duration.value, source: v.source.value, reason: v.reason.value}])),
      silence: Object.fromEntries([...silenceFields].map(([id, v]) => [id, {duration: v.duration.value, reason: v.reason.value}]))};
    persist();
  }
  function renderTiming(value) {
    if (value.run_id !== saved.selected.run || value.parent_execution_digest !== run.execution_digest) throw new Error("The timing evidence does not match the selected source revision.");
    timing = value; videoFields.clear(); silenceFields.clear(); $("video-edits").replaceChildren(); $("silence-edits").replaceChildren();
    const retained = saved.timing[value.run_id]?.digest === value.parent_execution_digest ? saved.timing[value.run_id] : null;
    $("timing-reason").value = retained?.reason || "";
    const lines = [`Original bounds: ${JSON.stringify(value.duration_policy)}`];
    for (const audio of value.audio) lines.push(audio.kind === "silence" ? `${audio.placement_id}: explicit silence ${seconds(audio.duration_frames)}` : `${audio.placement_id}: ${audio.sample_count} samples / ${audio.sample_rate} Hz; whole utterance uses ${seconds(audio.window_frames)}. Word alignment is not established.`);
    $("timing-evidence").textContent = lines.join("\n");
    for (const entry of value.video) {
      const old = retained?.video?.[entry.placement_id], available = Math.floor(entry.available_frames_num / entry.available_frames_den), box = el("section");
      box.append(el("h4", `${entry.placement_id} · ${entry.purpose}`), el("p", `Original source bounds: ${seconds(available)}; original placement: ${seconds(entry.original_placement.duration_frames)}.`));
      const duration = input("Selected moving frames", `edit-${entry.placement_id}-duration`, old?.duration ?? entry.original_placement.duration_frames, 1, available);
      const source = input("First source frame", `edit-${entry.placement_id}-source`, old?.source ?? entry.original_placement.source_in_frame, 0, available - 1);
      const reason = el("textarea"), label = el("label", "Why this placement duration?"); reason.id = `edit-${entry.placement_id}-reason`; label.htmlFor = reason.id; reason.rows = 2; reason.maxLength = 512; reason.required = true; reason.value = old?.reason || "";
      box.append(duration.group, source.group, label, reason); $("video-edits").append(box); videoFields.set(entry.placement_id, {duration: duration.n, source: source.n, reason, available});
    }
    for (const entry of value.audio.filter(a => a.kind === "silence")) {
      const old = retained?.silence?.[entry.placement_id], box = el("section"); box.append(el("h4", `${entry.placement_id} · declared silence`));
      const duration = input("Silent frames", `edit-${entry.placement_id}-duration`, old?.duration ?? entry.duration_frames, 1, 1800), reason = el("textarea"), label = el("label", "Why this silent observation?");
      reason.id = `edit-${entry.placement_id}-reason`; label.htmlFor = reason.id; reason.rows = 2; reason.maxLength = 512; reason.required = true; reason.value = old?.reason || "";
      box.append(duration.group, label, reason); $("silence-edits").append(box); silenceFields.set(entry.placement_id, {duration: duration.n, reason});
    }
    $("timing-form").hidden = false;
  }
  function renderTimingPlan(value) {
    checkScope(value.scope);
    if (value.plan_id !== saved.selected.timing || value.parent?.run_id !== saved.selected.run) throw new Error("The saved edit belongs to another parent run.");
    timingPlan = value;
    $("timing-status").textContent = value.current_binding ? `Saved explicit edit: ${seconds(value.timeline.duration_frames)}. The original source assets are bound; use the separate start button to admit it.` : `Timing edit held: ${value.hold_reason}.`;
  }
  async function readTiming() {
    if (busy || halted || !checked || saved.pending || !run) return;
    busy = true; const token = ++generation; controller?.abort(); controller = new AbortController(); controls(); error("");
    try { const value = await request(`/api/v3/runs/${run.id}/timing-inputs`, undefined, controller.signal); if (token === generation && !halted) renderTiming(value); }
    catch (e) { if (token === generation && !halted) error(e.message, true); }
    finally { if (token === generation && !halted) { busy = false; controls(); } }
  }
  function timingPayload() {
    const reason = $("timing-reason").value.trim(); if (!reason) throw new Error("Explain the explicit timing decision.");
    const video = [...videoFields].map(([id, fields]) => {
      const duration = integer(fields.duration.value, 1, fields.available, `Duration for ${id}`), source = integer(fields.source.value, 0, fields.available - 1, `First source frame for ${id}`);
      if (source + duration > fields.available) throw new Error(`${id} exceeds its original moving source. Choose a shorter explicit placement.`);
      if (!fields.reason.value.trim()) throw new Error(`Explain the placement for ${id}.`);
      return {placement_id: id, duration_frames: duration, source_in_frame: source, reason: fields.reason.value.trim()};
    });
    const silence = [...silenceFields].map(([id, fields]) => {
      if (!fields.reason.value.trim()) throw new Error(`Explain the silent observation for ${id}.`);
      return {placement_id: id, duration_frames: integer(fields.duration.value, 1, 1800, `Silence for ${id}`), reason: fields.reason.value.trim()};
    });
    return {kind: "timing", ...saved.selected, path: `/api/v3/runs/${run.id}/timing-plans`, body: JSON.stringify({api_version: version, request_id: requestID(), parent_execution_digest: timing.parent_execution_digest, reason, video, silence})};
  }
  function attempt(fn) { try { const result = fn(); if (result?.catch) result.catch(e => error(e.message, true)); } catch (e) { error(e.message, true); } }
  $("edit-constraint-focus").addEventListener("click", () => {
    if (!constraintEdit || !checked || busy || halted || !storageOK || saved.pending ||
        review?.job_id !== saved.selected.job || $("edit-constraint-focus").disabled) return;
    if (constraintEdit.field === "modes") $("source-options").open = true;
    const field = $(constraintEdit.field);
    if (!field.disabled) field.focus();  // Navigation only: no form updates, persistence or network.
  });
  $("create-handoff-apply")?.addEventListener("click", async () => {
    if (!createNonce || $("create-handoff-apply").disabled) return;
    const before = $("brief").value, token = generation;
    handoffBusy = true; controls();
    const status = $("create-handoff-status");
    status.textContent = "Checking the private workspace…";
    try {
      await createHandoff.apply(scope, createNonce,
        () => token === generation && checked && !busy && !halted && storageOK && !saved.pending && $("brief").value === before,
        brief => {
          const previous = saved.form.brief;
          saved.form.brief = brief;
          if (!persist()) { saved.form.brief = previous; return; }
          $("brief").value = brief;
          handoffUsed = true;
          history.replaceState(null, "", location.pathname + location.search);
          status.textContent = "";
          $("status").textContent = "Brief brought from Create. Nothing has been saved or started.";
          $("brief").focus();
        });
    } catch (_) {
      status.textContent = "This brief transfer expired, was already used, or is no longer safe in this workspace. Return to Create to try again.";
    } finally { handoffBusy = false; controls(); }
  });
  function formChanged(event) {
    clearDurationProposal();
    if (event.target === $("no-preferred-length") && event.type === "change") {
      if (!checked || busy || halted || !storageOK || saved.pending) { controls(); return; }
      saved.noPreferredPreview = event.target.checked === true;  // Same tab/scope only, never part of a job body.
      captureForm(); controls();
      return;
    }
    if (event.target === $("no-preferred-length")) return;  // Wait for explicit change, not its preceding input.
    captureForm();
    if (checkingWithoutPreference()) controls();
  }
  $("import-form").addEventListener("input", formChanged);
  $("import-form").addEventListener("change", formChanged);
  $("duration-proposal-check")?.addEventListener("click", showDurationProposal);
  if (durationActionsOffered) {
    $("duration-freeze").addEventListener("click", () => performDurationAction("freeze"));
    $("duration-adopt").addEventListener("click", () => performDurationAction("adopt"));
    $("duration-retry").addEventListener("click", () => performDurationAction("retry"));
    $("duration-receipt").addEventListener("click", () => performDurationAction("recover"));
    $("duration-new-draft").addEventListener("click", () => {
      if ($("duration-new-draft").disabled || !durationKnown) return;
      try {
        sessionStorage.removeItem(durationStorageKey);
        durationPointer = null; pendingDurationBytes = null; clearDurationProposal(); controls();
        $("duration-actions-status").textContent = "Previous saved history was kept. Check the current draft before saving again.";
        $("duration-proposal-check").focus();
      } catch (_) {
        durationStorageOK = false; controls();
      }
    });
  }
  $("minimum-mode").addEventListener("change", controls);
  $("import-form").addEventListener("submit", event => { event.preventDefault(); if (!checked || busy || halted || saved.pending || !storageOK || checkingWithoutPreference()) return; attempt(() => { captureForm(); if (storageOK) return queue(importPayload()); }); });
  $("local-confirm").addEventListener("change", controls);
  $("prepare").addEventListener("click", () => { if ($("prepare").disabled) return; attempt(() => queue({kind: "prepare", job: review.job_id, path: `${base}/jobs/${review.job_id}/execution-plans`, body: JSON.stringify({api_version: version, request_id: requestID(), confirmed_offline: true})})); });
  $("admit").addEventListener("click", () => { if ($("admit").disabled) return; attempt(() => queue({kind: "admit", job: review.job_id, plan: plan.plan_id, path: `${base}/execution-plans/${plan.plan_id}/admit`, body: JSON.stringify({api_version: version, request_id: requestID(), confirmed_offline: true})})); });
  $("retry").addEventListener("click", () => attempt(sendPending));
  $("revise").addEventListener("click", () => {
    if (busy || halted || !checked || !storageOK || !currentRejection(saved.pending)) return;
    const editSources = rejectionProof.editSources === true;
    disarmRejection();
    saved.rejected = saved.pending; saved.pending = null;
    if (persist()) {
      error(""); controls();
      if (editSources) {
        $("source-options").open = true;
        $("sources").focus();
      } else $("import-title").focus();
    }
  });
  $("refresh").addEventListener("click", () => { error(""); attempt(refresh); });
  $("timing-read").addEventListener("click", () => attempt(readTiming));
  $("timing-form").addEventListener("input", timingDraft);
  $("timing-form").addEventListener("change", timingDraft);
  $("timing-form").addEventListener("submit", event => { event.preventDefault(); if (!checked || busy || halted || saved.pending || !storageOK || !timing) return; attempt(() => { timingDraft(); if (storageOK) return queue(timingPayload()); }); });
  $("edit-admit").addEventListener("click", () => { if ($("edit-admit").disabled) return; attempt(() => queue({kind: "edit", ...saved.selected, path: `${base}/timing-plans/${timingPlan.plan_id}/admit`, body: JSON.stringify({api_version: version, request_id: requestID(), confirmed_offline: true})})); });
  window.addEventListener("focus", () => attempt(refresh));
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") attempt(refresh);
    else { disarmRejection(); clearDurationProposal(); controls(); }
  });
  window.addEventListener("pagehide", () => { identityChanged(); });
  controls(); refresh();
})();
