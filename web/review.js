/* Authenticated, offline review client. No provider or release actions. */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const meta = name => document.querySelector(`meta[name="review-${name}"]`).content;
  const scope = meta("scope"), account = meta("account"), workspace = meta("workspace");
  const identityScope = `${account}/${workspace}`, runID = meta("run");
  let selectedSession = meta("session");
  const api = `/api/v3/runs/${runID}`, version = "cutline.api.v3";
  const sessionPattern = /^review_session_[a-f0-9]{32}$/;
  const playbackAttestation = "I personally reviewed the stated media and time range in this session.";
  const ratingAttestation = "These are my own ratings of this session's exact export; unavailable checks are inconclusive.";
  const dimensions = [
    ["story_relevance", "Story relevance", "Do the scenes communicate the requested story?"],
    ["motion_intent", "Intended movement", "Do subjects and the camera move as the scene requires?"],
    ["temporal_stability", "Stability over time", "Look for flicker, jumps, unwanted changes and broken movement."],
    ["object_quality", "People and objects", "Check anatomy, shapes, details and readable objects."],
    ["continuity", "Continuity between scenes", "Check identity, appearance, location and state across cuts."],
    ["pacing", "Pacing", "Does each scene have enough time, without needless repetition?"],
    ["speech_intelligibility", "Clear speech", "Can you understand the narration throughout?"],
    ["audio_visual_fit", "Narration and picture", "Does the picture support what is being said at that moment?"],
    ["sound_intent", "Sound choices", "Check levels, unwanted noise, gaps, and whether silence is intentional."],
    ["caption_accuracy", "Captions", "Compare the whole caption track with the spoken words and timing."],
    ["factual_support", "Factual support", "Can factual claims be checked against complete, trusted sources?"]
  ];
  const labels = Object.fromEntries(dimensions.map(([id, label]) => [id, label]));
  const statusLabels = {pass: "Pass", fail: "Fail", inconclusive: "Inconclusive", not_applicable: "Not required"};
  const kindLabels = {full_playback: "Whole video", temporal_segment: "Specific moment", audio_playback: "Sound throughout", caption_comparison: "Caption comparison"};
  const holds = {
    SOURCE_CONTEXT_UNAVAILABLE: "Factual support is incomplete: trusted source context is not available for this video.",
    SYNTHETIC_MEDIA_ONLY: "This video uses offline test media. These ratings cannot establish the quality of generated production footage.",
    PRODUCTION_PROMOTION_UNAVAILABLE: "Production release is not available from this review.",
    REVIEW_SESSION_EXPIRED: "This review session expired. Your notes remain here; start a new review to continue.",
    REVIEW_STALE: "The saved video changed. This record no longer describes the current export."
  };
  const localRecoveryCopy = Object.freeze({
    READY_LOCAL_RESUME: "Check whether this saved work can resume locally. Checking does not start a render.",
    RUN_NOT_HELD: "There is no local resume action for the saved state. Use the existing review controls when a video is ready.",
    PRIVATE_REEXECUTION_REQUIRED: "This isolated attempt needs a separate compatible execution. Refresh will not create one.",
    LONG_SILENT_WORKER_UNAVAILABLE: "The compatible offline render worker is unavailable. Keep this saved run and check again after it is restored.",
    ORIGINAL_APPROVAL_HELD: "The original approval is on hold. Check the saved costs and reconcile the original work before considering further spending.",
    ORIGINAL_OPERATION_UNRESOLVED: "The original operation still needs to be checked or reconciled. Refresh shows saved status only and will not send another operation.",
    LOCAL_ATTEMPT_LIMIT_REACHED: "The local retry limit was reached. Keep the saved work; refreshing will not reset the limit.",
    ORIGINAL_PLAN_REVIEW_REQUIRED: "The original approval needs review. This page does not authorize a replacement.",
    ORIGINAL_SPEND_REVIEW_REQUIRED: "This run has a saved spending record. Review the original record before trying recovery. No payment is available here."
  });
  const storageKey = `cutline.review-ui.v1:${identityScope}:${runID}`;
  let saved = {version: 1, selected: "", drafts: {}, pending: null};
  let run = null, session = null, busy = false, halted = false, storageOK = true, checked = false;
  let costRequest = null, technicalRequest = null, scopeEpoch = 0, costScopeChecked = false;
  let generation = 0, controller = null, builtSession = "", activeMedia = "", confirmation = null;
  const fields = new Map(), evidenceJumps = new Set();
  let factualPanel = null, factualFields = null, factualRead = null, factualReadSession = "", factualAction = null;
  let evidenceSeek = null, scopeCheck = null, recoveryRead = 0, recoveryRequest = null;
  let localCommandContext = null, localCommandOwner = null, localCommandChoice = null;
  const el = (tag, text, className) => {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (className) n.className = className;
    return n;
  };
  const link = (text, href) => { const n = el("a", text); n.href = href; return n; };
  const pin = path => `${path}${path.includes("?") ? "&" : "?"}workspace_scope=${encodeURIComponent(scope)}&review_scope=${encodeURIComponent(identityScope)}`;
  const reviewLink = id => pin(`/reviews/${runID}${id ? `?session=${id}` : ""}`);
  const status = text => { $("review-status").textContent = text; };
  const error = text => { $("review-error").textContent = text; $("review-error").hidden = !text; };
  const measuredStoryboard = window.cutlineMeasuredStoryboard?.({account, workspace, el,
    getRun: () => checked && !busy && !halted && !scopeCheck && !document.hidden && run?.state === "review" ? run : null,
    load: signal => request(api + "/compiled-storyboard", undefined, signal, true),
    onScopeFailure: stopForScope});
  const validText = text => typeof text === "string" && text.trim().length > 0 && text.length <= 600 && !/[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(text);
  const canEdit = () => checked && !halted && !busy && !scopeCheck && storageOK && !saved.pending && session?.state === "open" && session.current_binding;
  const draft = () => saved.drafts[session?.session_id] || {evidence: {}, ratings: {}};

  function cancelEvidenceSeek() {
    if (evidenceSeek) { clearTimeout(evidenceSeek.timer); evidenceSeek.controller.abort(); evidenceSeek = null; }
  }
  function unloadMedia() {
    cancelEvidenceSeek();
    $("review-evidence-playback-status").textContent = "";
    const player = $("review-video");
    player.pause(); player.removeAttribute("src"); player.replaceChildren(); player.load();
    activeMedia = ""; $("review-downloads").replaceChildren();
    updateEvidenceJumps();
    $("review-media-status").textContent = "Playback is unavailable until this review's account, workspace and saved video can be checked.";
  }
  let savedOutcomeEpoch = 0, shownSavedOutcome = null;
  function clearSavedOutcome() {
    savedOutcomeEpoch++;
    shownSavedOutcome = null;
    if ($("review-saved-outcome").textContent) $("review-saved-outcome").textContent = "";
  }

  function stopForScope() {
    scopeCheck?.abort(); scopeCheck = null;
    factualRead?.abort(); factualRead = null; factualReadSession = "";
    factualAction?.abort(); factualAction = null;
    $("review-scoped-content").hidden = true;
    clearSavedOutcome();
    clearRunRecovery();
    clearPrivateNative(); clearNormalization(); clearQuietJoin();
    halted = true; generation++; controller?.abort(); resetCosts(); resetTechnical(); unloadMedia();
    repair.controller?.abort(); $("repair-workbench").hidden = true;
    clearRepairRehearsal(true);
    $("long-silent-workbench").hidden = true;
    closeConfirmation(); $("review-detail").hidden = true; $("review-index").hidden = true;
    status("Review paused: the signed-in account or workspace changed.");
    error("Return to Video reviews in the current account and workspace. Notes and the exact unfinished save are retained in this tab under the original account and workspace.");
    updateControls();
  }
  function persist() {
    if (!storageOK || !runID) return false;
    try { sessionStorage.setItem(storageKey, JSON.stringify(saved)); return true; }
    catch (_) {
      storageOK = false;
      error("This tab cannot retain a recoverable save. Your visible notes are still here and earlier requests may already be saved. Enable session storage before submitting; no further save will be sent.");
      updateControls(); return false;
    }
  }
  try {
    const raw = runID && sessionStorage.getItem(storageKey);
    if (raw) {
      const value = JSON.parse(raw);
      if (value.version !== 1 || !value.drafts || typeof value.drafts !== "object" || Array.isArray(value.drafts)
          || (value.selected && !sessionPattern.test(value.selected))) throw new Error("Unsupported draft");
      if (value.pending) {
        const p = value.pending, body = JSON.parse(p.body);
        const expected = p.kind === "start" ? `${api}/review-sessions` : `${api}/review-sessions/${p.session}/${p.kind}`;
        if (!["start", "evidence", "submit"].includes(p.kind) || p.path !== expected
            || (p.kind !== "start" && !sessionPattern.test(p.session)) || body.api_version !== version
            || typeof body.request_id !== "string" || p.body.length > 32768) throw new Error("Unsupported pending save");
      }
      saved = value;
    }
  } catch (_) { storageOK = false; error("Saved notes in this tab could not be read safely. No request will be sent. Preserve any visible notes and use a new tab to review saved history."); }

  function scopeFailure(message, optional) {
    if (!optional) stopForScope();
    return Object.assign(new Error(message), {scopeFailure: true});
  }
  async function request(path, body, signal, optional = false, observeStatus) {
    const response = await fetch(path, {method: body === undefined ? "GET" : "POST", credentials: "same-origin",
      cache: "no-store", signal, redirect: "error", headers: {"X-Cutline-Workspace": scope,
        "X-Cutline-Review-Scope": identityScope,
        ...(body === undefined ? {} : {"Content-Type": "application/json", "X-Cutline-Intent": "studio"})},
      ...(body === undefined ? {} : {body})});
    observeStatus?.(response.status);
    if (response.status === 401 || response.status === 403) {
      throw scopeFailure("This review's account or workspace is no longer active.", optional);
    }
    let value;
    try { value = await response.json(); } catch (_) { throw new Error("The server response could not be checked. Keep the same save and retry when available."); }
    if (value?.code === "WORKSPACE_CHANGED") {
      throw scopeFailure("This review's account or workspace is no longer active.", optional);
    }
    if (!response.ok) {
      const failure = new Error(value.error || "Saved review data is unavailable. Your notes are retained.");
      failure.code = value.code; failure.status = response.status; throw failure;
    }
    if (response.headers.get("X-Cutline-Workspace") !== scope || response.headers.get("X-Cutline-Review-Scope") !== identityScope) {
      throw scopeFailure("The response does not match this review's account and workspace.", optional);
    }
    const supported = path === "/api/v3/capabilities"
      ? value?.schema_version === "cutline.capabilities.v1" : value?.api_version === version;
    if (!supported) throw new Error("Unsupported saved response version. Use a compatible app version before continuing.");
    return value;
  }
  function checkSession(value, expected) {
    if (value.run_id !== runID || !sessionPattern.test(value.session_id) || (expected && value.session_id !== expected)
        || value.binding?.scope?.account_id !== account || value.binding?.scope?.workspace_id !== workspace
        || value.binding.run_id !== runID) {
      stopForScope(); throw new Error("The saved review does not match this page.");
    }
    return value;
  }
  function captureDraft() {
    if (!session || builtSession !== session.session_id || session.review) return;
    const ratings = {};
    for (const [name, field] of fields) ratings[name] = {status: field.status.value, score: field.score.value,
      critical: field.critical.checked, reason: field.reason.value,
      evidence: [...field.choices.querySelectorAll("input")].filter(n => n.checked).map(n => n.value)};
    saved.drafts[session.session_id] = {ratings, evidence: {kind: $("review-evidence-kind").value,
      note: $("review-evidence-note").value, start: $("review-start-time").value, end: $("review-end-time").value}};
    // Viewing/rating declarations are never restored as checked boxes.
    persist();
  }
  function updateControls() {
    const locked = !canEdit();
    $("review-evidence-fields").disabled = locked;
    if (factualFields) factualFields.disabled = locked;
    $("review-submit-open").disabled = locked || claimSavePending();
    for (const field of fields.values()) field.box.disabled = locked;
    $("review-start").disabled = !checked || halted || busy || !!scopeCheck || !storageOK || !!saved.pending || run?.state !== "review" || session?.state === "open";
    $("review-refresh").disabled = halted || busy;
    $("review-cost-read").disabled = halted || busy || !checked || !costScopeChecked || !run;
    $("review-retry").disabled = !checked || halted || busy || !!scopeCheck || !storageOK || !saved.pending;
    $("review-pending").hidden = !saved.pending;
    updateEvidenceJumps();
    if (saved.pending) $("review-pending-text").textContent = "The last save has not been confirmed in this tab. It may already be saved. Retry sends the identical saved request, including the original notes, ratings and request identifier. It does not use edited fields. Refresh reads saved state without sending a save.";
  }
  function pairs(container, values) {
    container.replaceChildren();
    for (const [label, value] of values) container.append(el("dt", label), el("dd", String(value)));
  }
  function resetCosts() {
    costRequest?.abort(); costRequest = null;
    $("review-cost-read").removeAttribute("aria-busy");
    $("review-costs").replaceChildren();
    $("review-cost-status").textContent = "";
  }
  function fixtureRows(result, dollars) {
    const preview = result.fixture_holds;
    // Older reads and runs without a plan have no breakdown. An explicit
    // null or invalid breakdown withholds only the hypothetical adjustment.
    if (preview === undefined) return [];
    if (preview?.schema_version !== "cutline.fixture-holds.v1" || preview.basis !== "synthetic_fixture_only"
        || preview.read_only !== true || !Array.isArray(preview.groups)) return null;
    const reasons = {
      prepared: "No send intent is recorded. A release needs proof of non-dispatch or no charge.",
      dispatching: "Send intent recorded. The outcome is unknown.",
      uncertain: "No reliable acknowledgement. A timeout is not proof of no charge.",
      operation_receipt: "The receipt confirms acceptance, not a charge.",
      local_marker: "The local handler returned. That is not a bill."
    };
    let total = 0;
    const rows = [];
    for (const group of preview.groups) {
      if (!group) return null;
      const {kind, count, reason, each_cents: cents, run_held_after_one_resolved_cents: remaining} = group;
      if (!["narration", "motion"].includes(kind) || typeof reason !== "string" || !Object.hasOwn(reasons, reason)
          || !Number.isSafeInteger(count) || count < 1 || !Number.isSafeInteger(cents) || cents < 1
          || !Number.isSafeInteger(remaining) || remaining < 0 || remaining !== result.unresolved_cents - cents) {
        return null;
      }
      total += count * cents;
      const label = kind === "motion" ? "Motion" : "Narration";
      const charge = reason === "prepared" ? "" : ` A full charge instead would move ${dollars(cents)} to settled.`;
      rows.push([`${label} · ${count > 1 ? count + " × " : ""}${dollars(cents)}`,
        `${reasons[reason]} With proof of no charge for one request, ${dollars(remaining)} would stay reserved for this run.${charge}`]);
    }
    if (total !== result.unresolved_cents) return null;
    if (!rows.length) return [];
    return [["Offline example", "Without evidence, holds carry over. This preview cannot change a balance or retry a request."],
      ...rows];
  }
  function motionProfileRows(contract, revision) {
    const rules = contract?.modes?.text_to_video;
    const limits = [rules?.minimum_seconds, rules?.maximum_seconds, ...(
      Array.isArray(rules?.size) && rules.size.length === 2 ? rules.size : [])];
    if (contract?.schema_version !== "cutline.motion-capabilities.v2" || typeof revision !== "string"
        || !revision || contract.revision !== revision || limits.length !== 4
        || limits.some(n => !Number.isSafeInteger(n) || n <= 0)
        || limits[0] > limits[1] || rules.offline_adapter !== true
        || contract.dispatch_authorized !== false || rules.references !== 0
        || !Array.isArray(contract.holds) || !contract.holds.includes("COMPLETE_QUOTE_REQUIRED")) return [];
    return [["Motion profile", `Text-only, ${limits[2]} × ${limits[3]}, ${limits[0]}–${limits[1]} seconds per source. Offline contract only.`],
      ["Paid generation", "Unavailable. Account access and a complete spending quote are not verified."]];
  }
  async function readCosts() {
    if (!checked || !costScopeChecked || halted || busy || costRequest || !run) return;
    resetCosts();
    const pending = new AbortController(), token = generation, revision = run.revision_id;
    costRequest = pending;
    const current = () => costRequest === pending && token === generation && !halted && run?.revision_id === revision;
    const button = $("review-cost-read"), note = $("review-cost-status");
    button.setAttribute("aria-busy", "true"); note.textContent = "Checking saved costs…";
    try {
      const [result, capabilities] = await Promise.all([
        request(api + "/cost-projection", undefined, pending.signal),
        request("/api/v3/capabilities", undefined, pending.signal).catch(() => null)
      ]);
      if (!current()) return;
      const amount = value => Number.isSafeInteger(value) && value >= 0;
      const dollars = cents => "$" + (cents / 100).toFixed(2);
      if (result.schema_version !== "cutline.cost-projection.v1" || result.run_id !== runID
          || result.revision_id !== revision || result.mode !== "offline"
          || result.basis !== "dated_720p_video_output_only" || result.registry_revision !== "gemini-standard:2026-12-09"
          || result.provider_dispatch_authorized !== false || result.estimated_microusd !== null
          || result.maximum_microusd !== null || typeof result.requote_required !== "boolean"
          || (result.lower_bound_microusd !== null && !amount(result.lower_bound_microusd))
          || ![result.settled_cents, result.unresolved_cents, result.historical_authorizations_cents].every(amount)) {
        throw new Error("This saved cost record is not supported.");
      }
      const lower = result.lower_bound_microusd;
      const basis = result.purchase_unit === "generated_source_second"
        ? "The output figure counts generated source seconds before trimming and uses 9 Dec 2026 rates. It is not a bill. "
        : "The output figure uses 9 Dec 2026 rates, not a bill. ";
      const holds = fixtureRows(result, dollars);
      pairs($("review-costs"), [
        ["Settled", dollars(result.settled_cents)],
        ["Still reserved", dollars(result.unresolved_cents)],
        ["Past approvals", dollars(result.historical_authorizations_cents)],
        ["720p output only", lower === null ? "Not available" : "$" + (lower / 1_000_000).toFixed(6)],
        ["Full estimate", "Unknown"], ["New spending limit", "No paid quote"],
        ...motionProfileRows(capabilities?.motion_contract, result.motion_contract_revision), ...(holds ?? [])
      ]);
      note.textContent = (result.requote_required ? "On hold. Reconcile earlier requests before a new quote. " : "")
        + "Offline record. " + (lower === null ? "This source mix has no output estimate. "
          : basis)
        + "Input costs and billing rules are unverified."
        + (holds === null ? " Hold details unavailable for this run. No adjustment preview is shown." : "");
    } catch (_) {
      if (current()) note.textContent = "Costs unavailable. Check again before relying on any amount.";
    } finally {
      if (costRequest === pending) { costRequest = null; button.removeAttribute("aria-busy"); }
    }
  }
  function media() {
    const exports = run?.exports || [];
    const permitted = !halted && run?.state === "review" && (!session || session.current_binding);
    const render = exports.find(item => item.label === "Clean video");
    if (!permitted || !render || (session && render.revision_id !== session.binding.artifacts._render.revision_id)) { unloadMedia(); return; }
    const safe = item => item && item.url === `${api}/exports/${item.revision_id}` && /^asset_[a-f0-9]{32}$/.test(item.revision_id);
    if (!safe(render) || exports.some(item => !safe(item))) { unloadMedia(); throw new Error("The saved export links could not be checked."); }
    const src = pin(render.url);
    if (activeMedia !== src) {
      unloadMedia(); activeMedia = src; $("review-video").src = src;
      const captions = exports.find(item => item.label === "Captions");
      if (captions) {
        const track = el("track"); track.kind = "captions"; track.label = "Saved captions"; track.src = pin(captions.url);
        $("review-video").append(track);
      }
    }
    $("review-downloads").replaceChildren(...exports.map(item => link(`Download ${item.label.toLowerCase()}`, pin(item.url))));
    $("review-media-status").textContent = "Protected saved export. Captions are available in the player's controls when a caption track exists.";
  }
  function clearRunRecovery() {
    clearLocalCommand();
    recoveryRead++;
    recoveryRequest?.abort(); recoveryRequest = null;
    $("review-recovery").hidden = true;
    $("review-recovery-reason").textContent = "";
  }
  async function syncRunRecovery(canonical, token, epoch, recoveryToken) {
    const exactScope = value => value?.account_id === account && value.workspace_id === workspace;
    const current = () => checked && !halted && !scopeCheck && document.visibilityState === "visible"
      && recoveryToken === recoveryRead && token === generation && epoch === scopeEpoch && run === canonical;
    if (!current() || recoveryRequest || account !== "owner" || canonical?.id !== runID
        || !exactScope(canonical.scope) || typeof canonical.execution_digest !== "string"
        || !/^[a-f0-9]{64}$/.test(canonical.execution_digest)
        || canonical.revision_id !== "execution_" + canonical.execution_digest
        || !["queued", "running", "hold", "review", "cancelled"].includes(canonical.state)) return;
    const owner = new AbortController();
    recoveryRequest = owner;
    try {
      const value = await request(api + "/offline-recovery", undefined, owner.signal, true);
      if (recoveryRequest !== owner || !current()) return;
      const recovery = value?.recovery, local = recovery?.local_resume;
      const serverObject = item => item && typeof item === "object" && !Array.isArray(item);
      if (!serverObject(value) || Object.keys(value).sort().join(",") !== "api_version,execution_digest,recovery,revision_id,run_id,scope,state"
          || value.run_id !== canonical.id || !exactScope(value.scope)
          || !serverObject(value.scope) || Object.keys(value.scope).sort().join(",") !== "account_id,workspace_id"
          || value.revision_id !== canonical.revision_id || value.execution_digest !== canonical.execution_digest
          || value.state !== canonical.state
          || !serverObject(recovery) || Object.keys(recovery).sort().join(",") !== "local_resume,schema_version"
          || recovery.schema_version !== "cutline.offline-run-recovery.v1"
          || !serverObject(local) || Object.keys(local).sort().join(",") !== "eligible,may_start_paid_work,message,reason_code"
          || typeof local.eligible !== "boolean" || local.may_start_paid_work !== false || !validText(local.message)
          || typeof local.reason_code !== "string" || !Object.hasOwn(localRecoveryCopy, local.reason_code)
          || local.eligible !== (local.reason_code === "READY_LOCAL_RESUME")
          || (local.eligible && !["hold", "cancelled"].includes(canonical.state))) return;
      // The dedicated scoped read is descriptive; its copy cannot create
      // controls, and it cannot authorize a command or keep its place in line.
      $("review-recovery-reason").textContent = localRecoveryCopy[local.reason_code];
      $("review-recovery").hidden = false;
      void openLocalCommand(canonical, current, local.eligible);
    } catch (failure) {
      if (recoveryRequest === owner && current() && failure.scopeFailure === true) stopForScope();
      // An unavailable status never blocks verified Review or starts another GET.
    } finally {
      if (recoveryRequest === owner) recoveryRequest = null;
    }
  }
  const recoveryIntentSchema = "cutline.offline-render-recovery-intent.v1";
  const recoveryCommandSchema = "cutline.offline-render-recovery-command.v1";
  const recoveryCommandKind = "resume_local_render";
  const recoveryIntentPath = api + "/offline-render-recovery-intent";
  const recoveryCommandPath = api + "/offline-render-recovery-commands";
  const localCommandKey = "cutline.local-render-recovery.v1:" + identityScope + ":" + runID;
  const commandHash = value => typeof value === "string" && value.length === 64 && /^[a-f0-9]{64}$/.test(value);
  const commandID = value => typeof value === "string" && value.length === 35 && /^rr_[a-f0-9]{32}$/.test(value);
  const recordKeys = (value, keys) => value && typeof value === "object" && !Array.isArray(value)
    && Object.keys(value).sort().join(",") === keys;
  const localCommandScope = value => recordKeys(value, "account_id,workspace_id")
    && value.account_id === account && value.workspace_id === workspace;
  const orderedJSON = value => JSON.stringify(value, (_, item) =>
    item && typeof item === "object" && !Array.isArray(item)
      ? Object.fromEntries(Object.keys(item).sort().map(key => [key, item[key]])) : item);
  const savedCommandStatus = "A local request is saved here. Check its exact outcome before any retry.";
  const committedStatus = "Local recovery was recorded. The original work remains saved. This does not tell you whether rendering has finished.";
  const unknownStatus = "This request is not proven rejected. Keep the exact saved request. Do not start a replacement.";
  const noLocalCommand = "No local resume command is available for this saved state. Check status again after the saved state changes.";
  const localIntentUnavailable = " Current local recovery availability could not be checked. No retry is offered from this result.";
  const localIntentHeld = failure => failure.status === 409 && failure.code === "LOCAL_RECOVERY_HELD";
  const localOnlyCopy = "This resumes the saved local render using the same inputs. No new provider request or payment.";
  function localCommandSupport() {
    return window.isSecureContext === true && typeof navigator !== "undefined"
      && typeof navigator.locks?.request === "function" && typeof crypto.randomUUID === "function"
      && typeof crypto.subtle?.digest === "function";
  }
  function localCommandUI(message = "", choice = null, checkingOwner = null) {
    localCommandChoice = choice;
    $("recovery-command-status").textContent = message;
    $("recovery-command").hidden = !message;
    const check = $("recovery-command-check");
    const current = localCommandContext?.current() === true;
    // Only this still-current Check may keep its Tab stop. Its synchronous
    // owner guard, not aria-disabled, prevents another activation.
    const checking = current && checkingOwner !== null && commandActive(localCommandContext, checkingOwner);
    check.disabled = !current || (!!localCommandOwner && !checking);
    if (checking) check.setAttribute("aria-disabled", "true");
    else check.removeAttribute("aria-disabled");
    $("recovery-command-send").hidden = !choice;
    $("recovery-command-send").disabled = !choice || !!localCommandOwner;
    $("recovery-command-send").textContent = choice?.retry ? "Retry the same local command" : "Resume local render";
  }
  function clearLocalCommand() {
    localCommandOwner?.abort(); localCommandOwner = null;
    localCommandContext = null; localCommandUI();
  }
  function savedLocalCommand(ctx) {
    const raw = localStorage.getItem(localCommandKey);
    if (raw === null) return null;
    if (typeof raw !== "string" || raw.length > 4096) throw new Error("Invalid saved recovery");
    const data = JSON.parse(raw);
    if (!recordKeys(data, "api_version,confirmed_offline,execution_digest,incarnation,intent,intent_version,request_id")
        || data.api_version !== version || data.confirmed_offline !== true || data.intent !== recoveryCommandKind
        || data.intent_version !== recoveryIntentSchema || data.execution_digest !== ctx.canonical.execution_digest
        || !commandID(data.request_id) || !commandHash(data.incarnation)
        || orderedJSON(data) !== raw) throw new Error("Invalid saved recovery");
    return {raw, data};
  }
  function commandActive(ctx, owner) {
    return ctx === localCommandContext && owner === localCommandOwner && !owner.signal.aborted && ctx.current();
  }
  async function localIntent(ctx, owner) {
    // A new GET must still agree with the exact admitted held run already
    // proven by this Review GET. Pending outcome reads still work in any state.
    if (ctx.canonical.state !== "hold") throw new Error("Local intent needs a checked hold");
    const value = await request(recoveryIntentPath, undefined, owner.signal, true);
    if (!recordKeys(value, "api_version,execution_digest,incarnation,intent,may_start_paid_work,run_id,schema_version,scope")
        || value.api_version !== version || value.schema_version !== recoveryIntentSchema
        || value.intent !== recoveryCommandKind || value.may_start_paid_work !== false
        || value.run_id !== runID || !localCommandScope(value.scope)
        || value.execution_digest !== ctx.canonical.execution_digest
        || !commandHash(value.incarnation)) {
      throw new Error("Unbound local intent");
    }
    return value;
  }
  async function commandResult(value, saved) {
    const common = value?.api_version === version && value.schema_version === recoveryCommandSchema
      && value.run_id === runID && localCommandScope(value.scope) && value.request_id === saved.data.request_id
      && value.provider_dispatch_authorized === false;
    if (!common) throw new Error("Unbound local outcome");
    if (value.outcome === "unknown"
        && recordKeys(value, "api_version,outcome,provider_dispatch_authorized,request_id,run_id,schema_version,scope")) return "unknown";
    if (value.outcome !== "local_transition_committed"
        || !recordKeys(value, "api_version,binding_event,command_sha256,execution_digest,incarnation,outcome,provider_dispatch_authorized,request_id,resume_event,run_id,schema_version,scope")
        || value.execution_digest !== saved.data.execution_digest || value.incarnation !== saved.data.incarnation
        || !Number.isSafeInteger(value.resume_event) || value.resume_event < 1
        || !Number.isSafeInteger(value.binding_event) || value.binding_event !== value.resume_event + 1) {
      throw new Error("Unbound local receipt");
    }
    const raw = orderedJSON({scope: {account_id: account, workspace_id: workspace}, run_id: runID, command: saved.data});
    const digest = [...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(raw)))]
      .map(byte => byte.toString(16).padStart(2, "0")).join("");
    if (value.command_sha256 !== digest) throw new Error("Unbound local receipt");
    return "committed";
  }
  async function readLocalOutcome(saved, owner) {
    return commandResult(await request(recoveryCommandPath + "/" + saved.data.request_id,
                                       undefined, owner.signal, true), saved);
  }
  function commandChoice(saved, outcome, intent) {
    if (!intent) return null;
    if (!saved || (outcome === "committed" && intent.incarnation !== saved.data.incarnation)) {
      return {raw: saved?.raw || null, incarnation: intent.incarnation, retry: false};
    }
    if (outcome === "unknown" && intent.incarnation === saved.data.incarnation) {
      return {raw: saved.raw, incarnation: intent.incarnation, retry: true};
    }
    return null;
  }
  async function openLocalCommand(canonical, current, descriptiveEligible) {
    if (!current() || !localCommandSupport() || localCommandContext) return;
    const ctx = localCommandContext = {canonical, current};
    try {
      if (savedLocalCommand(ctx)) { localCommandUI(savedCommandStatus); return; }
      if (!descriptiveEligible) { clearLocalCommand(); return; }
    } catch (_) { localCommandUI("Local recovery is read-only because the saved command could not be checked."); return; }
    // This discovery is read-only; the opt-in controls only appear after the
    // owner-specific command service has provided a fresh exact intent.
    const owner = localCommandOwner = new AbortController();
    try {
      const intent = await localIntent(ctx, owner);
      if (!commandActive(ctx, owner)) return;
      const saved = savedLocalCommand(ctx);
      localCommandOwner = null;
      localCommandUI(saved ? savedCommandStatus : localOnlyCopy, saved ? null : commandChoice(null, null, intent));
    } catch (failure) {
      if (!commandActive(ctx, owner)) return;
      if (failure.scopeFailure === true) stopForScope();
      else if (localIntentHeld(failure)) {
        // The descriptive status is not command authority. A refusal has no
        // scoped receipt and must never reveal a reason or create a choice.
        localCommandOwner = null;
        localCommandUI(noLocalCommand);
      } else clearLocalCommand();
    }
  }
  async function checkLocalCommand() {
    const ctx = localCommandContext;
    if (!ctx?.current() || localCommandOwner) return;
    const owner = localCommandOwner = new AbortController();
    localCommandUI("Checking the saved local recovery…", null, owner);
    let saved = null, outcome = null, intent = null, intentUnavailable = false, failed = false;
    try {
      saved = savedLocalCommand(ctx);
      if (saved) outcome = await readLocalOutcome(saved, owner);
      if (!commandActive(ctx, owner)) return;
      if (ctx.canonical.state === "hold") {
        try { intent = await localIntent(ctx, owner); }
        catch (error) {
          if (error.scopeFailure === true || (!saved && !localIntentHeld(error))) throw error;
          // The original outcome and today's ability to retry are different reads.
          // A valid earlier receipt remains valid; only an exact refusal proves a hold.
          intentUnavailable = !localIntentHeld(error);
        }
      }
    } catch (error) {
      if (commandActive(ctx, owner) && error.scopeFailure === true) stopForScope();
      failed = true;
    } finally {
      if (commandActive(ctx, owner)) {
        localCommandOwner = null;
        const choice = failed ? null : commandChoice(saved, outcome, intent);
        localCommandUI(failed ? "Could not check local recovery. Any saved command was not replaced."
          : outcome === "committed" && choice
            ? "The earlier local recovery was recorded. This is a new saved interruption. " + localOnlyCopy
          : outcome === "committed" ? committedStatus + (intentUnavailable ? localIntentUnavailable : "")
          : outcome === "unknown" ? unknownStatus + (choice?.retry
              ? " Only the exact saved local command can be retried."
              : intentUnavailable ? localIntentUnavailable : " No retry is available from this check.")
          : intent ? localOnlyCopy : noLocalCommand, choice);
      }
    }
  }
  async function sendLocalCommand() {
    const ctx = localCommandContext, pick = localCommandChoice;
    if (!ctx?.current() || !pick || localCommandOwner) return;
    const hadFocus = document.activeElement === $("recovery-command-send");
    const owner = localCommandOwner = new AbortController();
    localCommandUI("Rechecking this exact local command…");
    let message = "Local recovery was not submitted. Check the saved state again.";
    try {
      await navigator.locks.request(localCommandKey, {mode:"exclusive", ifAvailable:true}, async lock => {
        if (!commandActive(ctx, owner)) return;
        if (!lock) { message = "Another tab is checking or sending local recovery. Check the saved outcome."; return; }
        let saved = savedLocalCommand(ctx);
        if ((saved?.raw || null) !== pick.raw) { message = savedCommandStatus; return; }
        // A click consumes the prior UI check. Under the one origin lock
        // recheck exact receipt (if present) and fresh server intent before
        // writing a new record or retrying the same stored bytes.
        const outcome = saved ? await readLocalOutcome(saved, owner) : null;
        if (!commandActive(ctx, owner)) return;
        if (pick.retry && outcome === "committed") { message = committedStatus; return; }
        const intent = await localIntent(ctx, owner);
        if (!commandActive(ctx, owner)) return;
        const choice = commandChoice(saved, outcome, intent);
        if (!choice || choice.retry !== pick.retry || choice.incarnation !== pick.incarnation) {
          message = saved ? unknownStatus : "Local recovery changed before submission. Check the saved state again.";
          return;
        }
        if (!pick.retry) {
          const data = {api_version:version, confirmed_offline:true, execution_digest:intent.execution_digest,
                        incarnation:intent.incarnation, intent:recoveryCommandKind, intent_version:recoveryIntentSchema,
                        request_id:"rr_" + crypto.randomUUID().replaceAll("-", "")};
          const raw = orderedJSON(data);
          localStorage.setItem(localCommandKey, raw);
          saved = savedLocalCommand(ctx);
          if (saved?.raw !== raw) throw new Error("Could not retain exact local command");
        }
        if (!commandActive(ctx, owner) || savedLocalCommand(ctx)?.raw !== saved.raw) { message = savedCommandStatus; return; }
        message = unknownStatus;
        const reply = await request(recoveryCommandPath, saved.raw, owner.signal, true);
        if (!commandActive(ctx, owner)) return;
        if (await commandResult(reply, saved) === "committed") message = committedStatus;
      });
    } catch (error) {
      if (commandActive(ctx, owner) && error.scopeFailure === true) stopForScope();
    } finally {
      if (commandActive(ctx, owner)) {
        localCommandOwner = null;
        localCommandUI(message);
        if (hadFocus && (document.activeElement === document.body || document.activeElement === $("recovery-command-send"))) {
          $("recovery-command-check").focus();
        }
      }
    }
  }
  $("recovery-command-check").addEventListener("click", () => { void checkLocalCommand(); });
  $("recovery-command-send").addEventListener("click", () => { void sendLocalCommand(); });
  window.addEventListener("storage", event => {
    if ((event.key !== localCommandKey && event.key !== null) || !localCommandContext?.current()) return;
    localCommandOwner?.abort(); localCommandOwner = null;
    localCommandUI("Local recovery changed in another tab. Check the saved outcome before continuing.");
  });
  function renderHistory(history) {
    if (history.run_id !== runID || !Array.isArray(history.sessions)) throw new Error("Review history could not be checked.");
    $("review-history").replaceChildren();
    for (const item of history.sessions) {
      if (!sessionPattern.test(item.session_id)) throw new Error("A review history link could not be checked.");
      const row = el("li"), date = new Date(item.created_at * 1000).toLocaleString();
      row.append(link(`${item.review_id ? "Saved review" : "Review session"} · ${date}`, reviewLink(item.session_id)),
        el("span", item.review_id ? `Recorded result: ${statusLabels[item.recorded_creative_status] || "Inconclusive"}` : "No submitted review"));
      $("review-history").append(row);
    }
    if (!history.sessions.length) $("review-history").append(el("li", "No review has been saved yet.", "review-empty"));
  }
  function evidenceRegistry(view) {
    const frames = view.binding?.context?.frames, hash = view.binding?.artifacts?._render?.sha256;
    const byId = new Map(), duplicates = new Set();
    if (!Number.isSafeInteger(frames) || frames < 1 || typeof hash !== "string" || !/^[a-f0-9]{64}$/.test(hash)
        || !Array.isArray(view.evidence)) return byId;
    for (const item of view.evidence) {
      const id = item?.id;
      if (typeof id !== "string" || !/^evidence_[a-f0-9]{32}$/.test(id)) continue;
      if (byId.has(id) || duplicates.has(id)) { byId.delete(id); duplicates.add(id); continue; }
      if (item.session_id !== view.session_id || item.artifact_sha256 !== hash
          || !Object.hasOwn(kindLabels, item.kind)
          || !Number.isSafeInteger(item.start_frame) || !Number.isSafeInteger(item.end_frame)
          || item.start_frame < 0 || item.start_frame >= item.end_frame || item.end_frame > frames) {
        duplicates.add(id); continue;
      }
      byId.set(id, item);
    }
    return byId;
  }
  function frameTime(frame) {
    const ms = Math.round(frame * 1000 / 30);
    const pad = (value, length) => String(value).padStart(length, "0");
    return `${pad(Math.floor(ms / 60000), 2)}:${pad(Math.floor(ms / 1000) % 60, 2)}.${pad(ms % 1000, 3)}`;
  }
  function evidenceRange(item) {
    return `${frameTime(item.start_frame)} to ${frameTime(item.end_frame)} (frames ${item.start_frame} to ${item.end_frame}, end excluded)`;
  }
  const canSeekEvidence = () => !halted && checked && !busy && !scopeCheck
    && document.visibilityState !== "hidden" && !!activeMedia && session?.current_binding === true;
  function updateEvidenceJumps() {
    for (const button of evidenceJumps) button.disabled = !canSeekEvidence();
  }
  function evidenceButton(item) {
    const boundSession = session;
    const jump = el("button", `Jump to ${evidenceRange(item)}`, "secondary observation-jump");
    jump.type = "button"; jump.setAttribute("aria-controls", "review-video");
    jump.addEventListener("click", () => { if (session === boundSession) void jumpToEvidence(item); });
    evidenceJumps.add(jump);
    return jump;
  }
  function seekIsCurrent(pending) {
    return evidenceSeek === pending && canSeekEvidence() && pending.generation === generation
      && pending.epoch === scopeEpoch && pending.session === session && pending.src === activeMedia;
  }
  function evidenceUnavailable(message) {
    checked = false;
    unloadMedia();
    updateControls();
    $("review-evidence-playback-status").textContent = message;
  }
  function seekWhenReady() {
    const pending = evidenceSeek, player = $("review-video");
    if (!pending || !pending.checked || !seekIsCurrent(pending) || player.readyState < 1) return;
    const start = pending.item.start_frame / 30;
    const end = pending.item.end_frame / 30;
    try {
      const expected = new URL(pending.src, document.baseURI).href;
      if (player.currentSrc !== expected || !Number.isFinite(player.duration) || start >= player.duration
          || end > player.duration + 1e-6) throw new Error("Playback timeline unavailable");
      player.currentTime = start;
      player.focus();
      $("review-evidence-playback-status").textContent = `Playback positioned at ${evidenceRange(pending.item)}.`;
      cancelEvidenceSeek();
    } catch (_) {
      evidenceUnavailable("This saved playback interval is unavailable. Refresh the review before trying again.");
    }
  }
  async function jumpToEvidence(item) {
    if (!canSeekEvidence()) return;
    cancelEvidenceSeek();
    const pending = {session, generation, epoch: scopeEpoch, src: activeMedia, item,
      checked: false, controller: new AbortController()};
    evidenceSeek = pending;
    pending.timer = setTimeout(() => {
      if (seekIsCurrent(pending)) evidenceUnavailable("The playback interval did not load. Refresh the review before trying again.");
    }, 12000);
    $("review-evidence-playback-status").textContent = "Checking the saved playback interval…";
    try {
      const fresh = await request(`${api}/review-sessions/${session.session_id}`, undefined, pending.controller.signal, true);
      if (!seekIsCurrent(pending)) return;
      checkSession(fresh, pending.session.session_id);
      const boundRender = pending.session.binding.artifacts._render, freshRender = fresh.binding.artifacts?._render;
      const current = evidenceRegistry(fresh).get(item.id);
      if (fresh.current_binding !== true || freshRender?.revision_id !== boundRender.revision_id
          || freshRender?.sha256 !== boundRender.sha256 || fresh.binding.context?.frames !== pending.session.binding.context.frames
          || fresh.binding.manifest_sha256 !== pending.session.binding.manifest_sha256
          || fresh.binding.execution_digest !== pending.session.binding.execution_digest
          || fresh.review?.id !== pending.session.review?.id
          || !current || current.kind !== item.kind
          || current.start_frame !== item.start_frame || current.end_frame !== item.end_frame) {
        evidenceUnavailable("This interval no longer matches the saved video. Refresh the review before trying again.");
        return;
      }
      pending.checked = true;
      seekWhenReady();
    } catch (failure) {
      if (!seekIsCurrent(pending)) return;
      if (failure.scopeFailure === true) stopForScope();
      else evidenceUnavailable("This saved playback interval could not be checked. Refresh the review before trying again.");
    }
  }
  function renderEvidence() {
    evidenceJumps.clear();
    $("review-evidence-list").replaceChildren();
    for (const item of evidenceRegistry(session).values()) {
      const row = el("li");
      row.append(evidenceButton(item), el("strong", kindLabels[item.kind]), el("p", item.note));
      $("review-evidence-list").append(row);
    }
    if (!$("review-evidence-list").children.length) $("review-evidence-list").append(el("li", "No observations saved. Playback alone does not add one."));
    for (const field of fields.values()) {
      const old = new Set([...field.choices.querySelectorAll("input")].filter(n => n.checked).map(n => n.value));
      field.choices.replaceChildren();
      const retained = draft().ratings?.[field.name]?.evidence || [];
      for (const [index, item] of session.evidence.entries()) {
        const label = el("label", undefined, "check"), input = el("input"); input.type = "checkbox"; input.value = item.id;
        input.checked = old.has(item.id) || retained.includes(item.id);
        label.append(input, el("span", `Observation ${index + 1}: ${kindLabels[item.kind]} · ${item.note}`)); field.choices.append(label);
      }
      if (!session.evidence.length) field.choices.append(el("p", "Save an observation before giving a scored rating.", "small"));
    }
  }
  function labelled(control, title, id) { control.id = id; const label = el("label", title); label.htmlFor = id; return [label, control]; }
  function buildRatings() {
    if (builtSession === session.session_id) return;
    fields.clear(); $("review-dimensions").replaceChildren(); builtSession = session.session_id;
    const retained = draft();
    for (const [name, label, help] of dimensions) {
      const box = el("fieldset"); box.append(el("legend", label), el("p", help, "review-dimension-help"));
      if (!session.applicable_dimensions.includes(name)) {
        box.append(el("p", "Not required for this video's saved review criteria.", "small")); $("review-dimensions").append(box); continue;
      }
      const row = el("div", undefined, "review-rating-row"), statusInput = el("select"), score = el("select"), reason = el("textarea"), critical = el("input");
      statusInput.required = true;
      for (const [value, title] of [["", "Choose a result"], ["pass", "Pass"], ["fail", "Fail"], ["inconclusive", "Inconclusive"]]) {
        const option = el("option", title); option.value = value;
        if (value === "pass" && ((name === "factual_support" && !session.binding.context.source_map_complete)
            || (name === "caption_accuracy" && !session.binding.caption_evidence_available))) option.disabled = true;
        statusInput.append(option);
      }
      for (const [value, title] of [["", "Choose a score"], ["1", "1 · Severe defects"], ["2", "2 · Major defects"], ["3", "3 · Needs improvement"], ["4", "4 · Meets expectations"], ["5", "5 · Strong result"]]) {
        const option = el("option", title); option.value = value; score.append(option);
      }
      const left = el("div"), right = el("div"); left.append(...labelled(statusInput, "Result", `rating-${name}-status`));
      right.append(...labelled(score, "Score (pass or fail only)", `rating-${name}-score`)); row.append(left, right); box.append(row);
      critical.type = "checkbox"; critical.id = `rating-${name}-critical`;
      const criticalLabel = el("label", undefined, "check"); criticalLabel.append(critical, el("span", "A critical defect makes this area fail, even with a high score."));
      reason.rows = 3; reason.maxLength = 600; reason.required = true;
      box.append(criticalLabel, ...labelled(reason, "Your reason", `rating-${name}-reason`));
      if (name === "factual_support" && !session.binding.context.source_map_complete) box.append(el("p", "A factual pass is unavailable because trusted source context is incomplete. Choose Inconclusive, or Fail if your observation identifies a problem.", "rating-note"));
      if (name === "caption_accuracy" && !session.binding.caption_evidence_available) box.append(el("p", "The measured caption track is incomplete. A caption pass is unavailable.", "rating-note"));
      const choices = el("div", undefined, "review-evidence-choices"); box.append(el("p", "Supporting observations", "small"), choices);
      const prior = retained.ratings?.[name] || {};
      statusInput.value = prior.status || ""; score.value = prior.score || ""; critical.checked = prior.critical === true; reason.value = prior.reason || "";
      const controls = () => { const scored = ["pass", "fail"].includes(statusInput.value); score.disabled = !scored; critical.disabled = statusInput.value !== "fail"; };
      statusInput.addEventListener("change", () => { controls(); captureDraft(); }); controls();
      fields.set(name, {name, box, status: statusInput, score, critical, reason, choices}); $("review-dimensions").append(box);
    }
    const observation = retained.evidence || {};
    $("review-evidence-kind").value = observation.kind || ""; $("review-evidence-note").value = observation.note || "";
    $("review-start-time").value = observation.start || "0";
    $("review-end-time").value = observation.end || String(session.binding.context.frames / 30);
    $("review-evidence-attest").checked = false;
    $("review-range").hidden = $("review-evidence-kind").value !== "temporal_segment";
    const captionOption = [...$("review-evidence-kind").options].find(n => n.value === "caption_comparison");
    captionOption.disabled = !session.binding.context.captions || !session.binding.caption_evidence_available;
  }
  const resourceHoldCopy = {
    MEDIA_DISK_SPACE: "Render stopped at the disk check. Make sure the render volume is available and has enough free space before resuming. The saved inputs were kept.",
    MEDIA_TIMEOUT: "Render reached its time limit. Try again when the render computer is idle. If it keeps timing out, use a shorter supported edit. The saved inputs were kept.",
    TOOL_CAPABILITY: "The installed FFmpeg lacks a feature this render requires. Use the supported FFmpeg build before resuming. The saved inputs were kept."
  };
  function renderResourceHoldCopy(value) {
    if (account !== "owner" || value.mode !== "offline" || value.state !== "hold" || value.cancel_requested !== false
        || typeof value.public_error !== "string" || !Array.isArray(value.nodes)) return null;
    const code = value.public_error.split(":", 1)[0];
    // Match the exact current local Render failure, not a prior event, a
    // different node, an unrecognized reason, or arbitrary tool text.
    if (!Object.hasOwn(resourceHoldCopy, code) || value.public_error !==
        code + ": A local node stopped. Saved inputs were kept; review the issue before resuming.") return null;
    const failed = value.nodes.filter(node => node?.kind === "render" && node.state === "failed");
    return failed.length === 1 && failed[0].asset_revision_id === null && failed[0].reason === value.public_error
      ? resourceHoldCopy[code] : null;
  }

  function speechHoldCopy(value) {
    const item = value.speech_timing_hold;
    if (value.state !== "hold" || item?.schema_version !== "cutline.speech-timing-hold.v1"
        || !["SPEECH_WINDOW_SHORT", "SPEECH_WINDOW_EXTRA_SILENCE"].includes(item.code)
        || item.fps !== 30 || item.original_audio_retained !== true || item.automatic_correction !== false
        || ![item.planned_frames, item.required_frames].every(n => Number.isInteger(n) && 1 <= n && n <= 1800)
        || !Number.isSafeInteger(item.difference_microseconds) || item.difference_microseconds <= 0
        || item.difference_microseconds > 60_000_000) return null;
    const short = item.code === "SPEECH_WINDOW_SHORT";
    if (short ? item.planned_frames >= item.required_frames : item.planned_frames <= item.required_frames) return null;
    const millis = item.difference_microseconds / 1000;
    const difference = short ? `${millis} ms too short` : `${millis} ms of unexplained silence`;
    return `Narration timing hold: ${difference}. Planned ${item.planned_frames} frames; the original take needs ${item.required_frames} frames at 30 fps. The original audio was kept. Revise the edit rather than retrying the same timing.`;
  }
  function captionTimingRows(value) {
    const delivery = value.binding.caption_delivery;
    if (delivery?.schema_version !== "cutline.pinned-caption-delivery.v1") return [];
    if (!value.current_binding) return [["Caption timing", "Not current for this video"]];
    const coverage = new Map([["complete", "Measured utterance windows"], ["partial_preview", "Inconclusive · partial preview"],
      ["inconclusive", "Inconclusive · no verified captions"], ["not_applicable", "Not applicable"]]);
    return [["Caption timing", coverage.get(delivery.coverage) || "Inconclusive"],
      ["Spoken words", "Not automatically verified; listen to the saved video"]];
  }
  function declaredFactualRows(view) {
    const context = view.declared_factual_context;
    if (view.current_binding !== true || !context || Object.keys(context).length !== 2
        || !Number.isSafeInteger(context.claims_count) || context.claims_count < 0
        || !Number.isSafeInteger(context.sources_count) || context.sources_count < 0) return [];
    return [["Declared nonfiction context", `Planned claims: ${context.claims_count}. Supplied sources: ${context.sources_count}. Sources, speech and on-screen claims are not verified.`]];
  }
  const factualChannels = {narration_heard: ["Heard in narration", "audio_playback"],
    on_screen_seen: ["Seen on screen (not captions)", "temporal_segment"]};
  function checkedFactualPanel(view) {
    const data = view.factual_observations;
    if (data?.schema_version !== "cutline.claim-observations.v1"
        || data.source_support !== "inconclusive" || data.review_basis !== "personal_declaration"
        || typeof data.basis !== "string" || !/^[a-f0-9]{64}$/.test(data.basis)
        || !Array.isArray(data.claims) || !data.claims.length || data.claims.length > 128
        || !Array.isArray(data.links) || data.links.length > 128
        || !Array.isArray(data.narration_windows) || data.narration_windows.length > 32
        || !data.narration_windows.every(row => Array.isArray(row) && row.length === 2
          && row.every(Number.isSafeInteger) && row[0] >= 0 && row[0] < row[1]
          && row[1] <= view.binding.context.frames)) return null;
    if (!data.claims.every((claim, i) => claim?.ordinal === i + 1 && typeof claim.statement === "string"
        && claim.statement.length > 0 && claim.statement.length <= 4096)) return null;
    const registry = evidenceRegistry(view);
    if (!data.links.every(item => item && Number.isInteger(item.claim) && item.claim >= 1
        && item.claim <= data.claims.length && Object.hasOwn(factualChannels, item.channel)
        && registry.get(item.evidence_id)?.kind === factualChannels[item.channel][1]
        && Number.isInteger(item.start_frame) && Number.isInteger(item.end_frame)
        && item.start_frame >= registry.get(item.evidence_id).start_frame
        && item.start_frame < item.end_frame && item.end_frame <= registry.get(item.evidence_id).end_frame)) return null;
    return data;
  }
  const claimKey = view => `${storageKey}:claim-observation.v1:${view.session_id}`;
  const claimPath = view => `${api}/review-sessions/${view.session_id}/factual-observations`;
  const claimRequestFields = ["request_id", "basis", "claim", "channel", "evidence_id", "start_frame", "end_frame", "confirmed"];
  function readClaimPending(view) {
    let raw;
    try { raw = sessionStorage.getItem(claimKey(view)); }
    catch (_) { return null; }
    if (raw === null) return null;
    try {
      const data = JSON.parse(raw);
      if (raw.length > 32768 || !data || Object.keys(data).length !== claimRequestFields.length + 1
          || data.api_version !== version || !claimRequestFields.every(key => Object.hasOwn(data, key))
          || typeof data.request_id !== "string" || !/^[a-f0-9-]{36}$/.test(data.request_id)
          || typeof data.basis !== "string" || !/^[a-f0-9]{64}$/.test(data.basis)
          || !Number.isInteger(data.claim) || data.claim < 1 || data.claim > 128
          || !Object.hasOwn(factualChannels, data.channel) || typeof data.evidence_id !== "string"
          || !/^evidence_[a-f0-9]{32}$/.test(data.evidence_id)
          || !Number.isInteger(data.start_frame) || !Number.isInteger(data.end_frame)
          || data.start_frame < 0 || data.end_frame <= data.start_frame || data.confirmed !== true) return {invalid: true};
      return {raw, data};
    } catch (_) { return {invalid: true}; }
  }
  function claimSavePending() { return !!(session && readClaimPending(session)?.raw); }
  function sameClaimBinding(view, other) {
    return view.binding.execution_digest === other.binding.execution_digest
      && view.binding.manifest_sha256 === other.binding.manifest_sha256
      && view.binding.artifacts?._render?.sha256 === other.binding.artifacts?._render?.sha256
      && view.binding.artifacts?._render?.revision_id === other.binding.artifacts?._render?.revision_id;
  }
  function renderClaimPending(panel, view, pending, text, retry) {
    const section = el("section", undefined, "review-claim-pending");
    section.append(el("h4", "Claim link not confirmed"), el("p", text));
    if (!pending.invalid) {
      const check = el("button", "Check saved claim link"); check.type = "button";
      check.addEventListener("click", () => { void claimAction(view, pending, false); });
      section.append(check);
      if (retry) {
        const send = el("button", "Retry the exact claim link"); send.type = "button";
        send.addEventListener("click", () => { void claimAction(view, pending, true); });
        section.append(send);
      }
    }
    panel.append(section);
  }
  async function claimAction(view, pending, write) {
    if (!pending?.raw || factualAction || session !== view || !checked || halted || scopeCheck || busy
        || document.hidden || readClaimPending(view)?.raw !== pending.raw || write && !canEdit()) return;
    // A background panel read must not replace this exact receipt's view.
    const background = factualRead;
    factualRead = null;
    background?.abort();
    const active = factualAction = new AbortController(), epoch = scopeEpoch, token = generation;
    const current = () => factualAction === active && session === view && epoch === scopeEpoch && token === generation
      && checked && !halted && !scopeCheck && !busy && !document.hidden && readClaimPending(view)?.raw === pending.raw;
    renderFactualObservations(view, write ? "Sending this exact saved link…" : "Checking the saved request without sending it…");
    updateControls();
    try {
      const path = write ? claimPath(view) : `${claimPath(view)}/${pending.data.request_id}`;
      const fresh = await request(path, write ? pending.raw : undefined, active.signal, true);
      if (!current()) return;
      checkSession(fresh, view.session_id);
      const receipt = fresh.factual_observation_receipt, panel = checkedFactualPanel(fresh);
      const ack = sameClaimBinding(view, fresh) && panel?.basis === pending.data.basis
        && receipt?.status === "recorded" && Object.keys(receipt).length === claimRequestFields.length + 1
        && claimRequestFields.every(key => receipt[key] === pending.data[key])
        && panel.links.some(link => ["claim", "channel", "evidence_id", "start_frame", "end_frame"]
          .every(key => link[key] === pending.data[key]));
      if (ack) {
        sessionStorage.removeItem(claimKey(view));
        if (fresh.state !== view.state || fresh.current_binding !== view.current_binding) renderSession(fresh);
        else {
          session = {...view, factual_observations: fresh.factual_observations, declared_factual_context: fresh.declared_factual_context};
          renderFactualObservations(session); updateControls();
        }
        status("Claim observation linked. Source support is still Inconclusive.");
      } else if (!write && sameClaimBinding(view, fresh) && panel?.basis === pending.data.basis
          && receipt?.status === "not_found" && receipt.request_id === pending.data.request_id
          && fresh.current_binding === true && fresh.state === "open") {
        renderFactualObservations(view, "No receipt found for this request. You can retry the identical saved link explicitly.", true);
      } else renderFactualObservations(view, "The exact claim link could not be confirmed. Check saved state; no request will be sent automatically.");
    } catch (failure) {
      if (!current()) return;
      if (failure.scopeFailure === true) stopForScope();
      else if (failure.status === 404 || failure.status === 409) renderFactualObservations(view,
        "The original claim link cannot be confirmed in this saved review. The exact request is retained; no resend is available from this check.");
      else renderFactualObservations(view, "The claim link could not be confirmed. You can check the saved request without resending it.");
    } finally { if (factualAction === active) factualAction = null; }
  }
  function startClaimSave(view, payload) {
    if (session !== view || !canEdit() || factualAction || readClaimPending(view) !== null) return;
    try {
      const raw = JSON.stringify({api_version: version, request_id: crypto.randomUUID(), ...payload});
      sessionStorage.setItem(claimKey(view), raw);
      const pending = readClaimPending(view);
      if (pending?.raw !== raw) throw new Error("Claim save could not be retained");
      void claimAction(view, pending, true);
    } catch (_) { error("This claim request could not be saved for recovery. No claim request was sent."); }
  }
  function renderFactualObservations(view, pendingText, retry = false) {
    factualPanel?.remove(); factualPanel = factualFields = null;
    const data = checkedFactualPanel(view), pending = readClaimPending(view);
    if (pending && (!view.current_binding || !data)) {
      // Never expose claim content from a stale view. The scoped receipt read
      // may still acknowledge an exact earlier save on an expired session.
      const section = factualPanel = el("section", undefined, "review-claims");
      renderClaimPending(section, view, pending, pending.invalid ? "Claim request storage could not be read. Ordinary Review still works."
        : (pendingText || "The earlier link still needs an exact receipt. This check will not send it."), retry);
      $("review-observations").after(section); return;
    }
    if (!view.current_binding || !data) return;
    const panel = factualPanel = el("section", undefined, "review-claims");
    panel.append(el("h3", "Declared claims and playback notes"),
      el("p", "Source support: Inconclusive. These are personal observations, not source verification or proof of what another reviewer saw or heard."));
    const list = el("ol");
    for (const claim of data.claims) {
      const row = el("li"), details = el("ul"); row.append(el("strong", claim.statement), details);
      for (const [channel, [label]] of Object.entries(factualChannels)) {
        const links = data.links.filter(item => item.claim === claim.ordinal && item.channel === channel);
        details.append(el("li", links.length
          ? `${label}: Note linked · ${links.map(evidenceRange).join("; ")}`
          : `${label}: No observation linked · Inconclusive`));
      }
      list.append(row);
    }
    panel.append(list);
    if (pending) {
      renderClaimPending(panel, view, pending, pending.invalid ? "Claim request storage could not be read. Ordinary Review still works."
        : (pendingText || "The earlier link still needs an exact receipt. This check will not send it."), retry);
      $("review-observations").after(panel); return;
    }
    const registry = evidenceRegistry(view);
    if (view.state === "open" && [...registry.values()].some(item => ["audio_playback", "temporal_segment"].includes(item.kind))) {
      const form = el("form"), group = factualFields = el("fieldset");
      const claim = el("select"), channel = el("select"), evidence = el("select");
      const start = el("input"), end = el("input"), confirmation = el("input"), save = el("button", "Link claim observation");
      const label = (text, field) => { const node = el("label"); node.append(el("span", text), field); return node; };
      const option = (value, text) => { const node = el("option", text); node.value = value; return node; };
      start.type = end.type = "number"; start.step = end.step = "1"; start.required = end.required = true;
      confirmation.type = "checkbox"; confirmation.required = true; save.type = "submit";
      claim.append(...data.claims.map(item => option(String(item.ordinal), item.statement)));
      const choices = key => {
        const kind = factualChannels[key]?.[1];
        return [...registry.values()].filter(item => item.kind === kind && (key !== "narration_heard" ||
          data.narration_windows.some(([a, b]) => Math.max(a, item.start_frame) < Math.min(b, item.end_frame))));
      };
      const possible = Object.entries(factualChannels).filter(([key]) => choices(key).length);
      channel.append(...possible.map(([key, [text]]) => option(key, text)));
      const resetRange = () => {
        confirmation.checked = false;
        const item = registry.get(evidence.value);
        if (!item) return;
        start.min = String(item.start_frame); end.min = String(item.start_frame + 1);
        start.max = String(item.end_frame - 1); end.max = String(item.end_frame);
        const window = channel.value === "narration_heard" && data.narration_windows.find(([a, b]) =>
          Math.max(a, item.start_frame) < Math.min(b, item.end_frame));
        start.value = String(window ? Math.max(window[0], item.start_frame) : item.start_frame);
        end.value = String(window ? Math.min(window[1], item.end_frame) : item.end_frame);
      };
      const refreshEvidence = () => {
        evidence.replaceChildren(...choices(channel.value)
          .map(item => option(item.id, `${evidenceRange(item)} · ${item.note}`)));
        resetRange();
      };
      channel.addEventListener("change", refreshEvidence); evidence.addEventListener("change", resetRange);
      for (const control of [claim, start, end]) control.addEventListener("input", () => { confirmation.checked = false; });
      group.append(el("legend", "Link a saved playback note to a claim"), label("Declared claim", claim),
        label("Observation channel", channel), label("Saved note", evidence), label("Start frame", start),
        label("End frame (excluded)", end),
        label("I personally heard or saw this claim in the selected channel and range.", confirmation), save);
      form.append(group); if (possible.length) panel.append(form); refreshEvidence();
      form.addEventListener("submit", event => {
        event.preventDefault();
        if (!canEdit() || view !== session || !confirmation.checked) return;
        const item = registry.get(evidence.value), a = Number(start.value), b = Number(end.value);
        if (!item || !start.value || !end.value || !Number.isInteger(a) || !Number.isInteger(b)
            || a < item.start_frame || a >= b || b > item.end_frame) {
          error("Choose a range within the saved note."); return;
        }
        if (channel.value === "narration_heard" && !data.narration_windows.some(([first, last]) => first <= a && b <= last)) {
          error("Choose a range inside one measured narration window, without spanning silence."); return;
        }
        if (data.links.some(link => link.claim === Number(claim.value) && link.channel === channel.value
            && link.evidence_id === item.id && link.start_frame === a && link.end_frame === b)) {
          error("That exact observation is already linked."); return;
        }
        startClaimSave(view, {basis: data.basis, claim: Number(claim.value), channel: channel.value,
          evidence_id: item.id, start_frame: a, end_frame: b, confirmed: true});
      });
    } else if (view.state === "open") {
      panel.append(el("p", "First save a listening note or a specific visual observation. Caption comparisons cannot be linked here."));
    }
    $("review-observations").after(panel);
  }
  function knownFactualRead(previous, view) {
    if (previous?.current_binding !== true || previous.session_id !== view.session_id
        || !sameClaimBinding(previous, view)) return null;
    const panel = checkedFactualPanel(previous);
    return panel ? {session: view.session_id, basis: panel.basis} : null;
  }
  function showFactualUnavailable(view) {
    // Preserve only the independently saved Review and pending link envelope,
    // never the previous claim statements, timestamps or availability.
    const clean = {...view};
    delete clean.factual_observations;
    delete clean.declared_factual_context;
    session = clean;
    renderFactualObservations(clean);
    const panel = factualPanel || (factualPanel = el("section", undefined, "review-claims"));
    panel.append(el("h3", "Claim notes unavailable"),
      el("p", "The previous claim notes could not be checked for this saved review. Refresh to recheck the scope and video without sending a save."));
    const reload = el("button", "Refresh saved review"); reload.type = "button";
    reload.addEventListener("click", () => { if (session === clean) void refresh(); });
    panel.append(reload);
    if (!panel.parentNode) $("review-observations").after(panel);
    updateControls();
  }
  function showFactualReadRetry(view, known) {
    if (readClaimPending(view)) { renderFactualObservations(view); return; }
    factualPanel?.remove(); factualPanel = null; factualFields = null;
    const panel = factualPanel = el("section", undefined, "review-claims");
    panel.append(el("h3", "Declared claim notes"),
      el("p", "Review saved. The optional claim notes could not be loaded. Checking again only reads saved data."));
    const retry = el("button", "Check saved claim notes"); retry.type = "button";
    retry.addEventListener("click", () => { void loadFactualReadback(view, known); });
    panel.append(retry); $("review-observations").after(panel);
  }
  async function loadFactualReadback(view, known) {
    if (session !== view || !view.current_binding || !checked || halted || scopeCheck || busy || factualAction
        || document.hidden) return;
    factualRead?.abort();
    const active = factualRead = new AbortController(), epoch = scopeEpoch, token = generation;
    factualReadSession = view.session_id;
    const current = () => session === view && factualRead === active && epoch === scopeEpoch && token === generation
      && checked && !halted && !scopeCheck && !busy && !factualAction && !document.hidden;
    try {
      const fresh = await request(`${api}/review-sessions/${view.session_id}/factual-observations`, undefined, active.signal, true);
      if (!current()) return;
      checkSession(fresh, view.session_id);
      const panel = checkedFactualPanel(fresh);
      if (known?.session === view.session_id && panel?.basis !== known.basis) { showFactualUnavailable(view); return; }
      if (fresh.current_binding !== true || fresh.state !== view.state || fresh.review?.id !== view.review?.id
          || fresh.binding.execution_digest !== view.binding.execution_digest
          || fresh.binding.manifest_sha256 !== view.binding.manifest_sha256
          || fresh.binding.artifacts?._render?.sha256 !== view.binding.artifacts?._render?.sha256
          || fresh.binding.artifacts?._render?.revision_id !== view.binding.artifacts?._render?.revision_id
          || !panel) { showFactualReadRetry(view, known); return; }
      // The accepted mutation owns its acknowledgment; this read owns only
      // the optional panel. Do not replace ratings, draft, focus or pending data.
      session = {...view, declared_factual_context: fresh.declared_factual_context, factual_observations: fresh.factual_observations};
      renderFactualObservations(session); updateControls();
    } catch (failure) {
      if (!current()) return;
      if (failure.scopeFailure === true) stopForScope();
      else if (failure.status === 404) {
        if (known?.session === view.session_id) showFactualUnavailable(view);
      } else if (failure.name !== "AbortError") showFactualReadRetry(view, known);
    } finally { if (factualRead === active) factualRead = null; }
  }
  function renderSession(value) {
    session = value;
    saved.selected = session.session_id; persist();
    $("review-observe").hidden = session.state !== "open";
    $("review-rate").hidden = session.state !== "open";
    $("review-observations").hidden = false;
    $("review-start").textContent = session.state === "open" ? "Review in progress" : "Start another review";
    $("review-start-note").textContent = session.state === "open"
      ? `This review session expires ${new Date(session.expires_at * 1000).toLocaleString()}. A saved review remains in history.`
      : "A new review keeps previous notes and records. Observations must be made again for the new session.";
    const decision = session.review?.decision;
    const factual = decision?.dimensions.find(item => item.dimension === "factual_support");
    pairs($("review-state"), [["Technical checks", statusLabels[session.binding.technical_status] || "Inconclusive"],
      ["Creative review", session.review ? statusLabels[session.current_creative_status] : "Not submitted"],
      ["Factual support", session.current_binding && factual ? statusLabels[factual.status] : "Inconclusive — source context unavailable"],
      ["Current saved video", session.current_binding ? "Matches this review" : "This review is held"],
      ...declaredFactualRows(session), ...captionTimingRows(session), ["Production release", "Unavailable here"]]);
    $("review-holds").replaceChildren(...[...new Set([...session.binding.holds, ...(decision?.holds || []), ...(session.hold_reason ? [session.hold_reason] : [])])]
      .map(code => el("li", holds[code] || "This record cannot currently be validated. Restore its saved media and review data, or start a new review when available.")));
    $("review-identity").textContent = session.reviewer.shared_owner_account
      ? "Recorded under the signed-in owner account, which may be shared. This does not verify a separate person's identity or monitor their viewing."
      : "Recorded under your signed-in account. Viewing is your explicit declaration; a separate person's identity is not independently verified.";
    pairs($("review-binding"), [["Session", session.session_id], ["Saved video", session.binding.artifacts._render.sha256],
      ["Review criteria", session.binding.rubric], ["Duration", `${session.binding.context.frames / 30} seconds`]]);
    buildRatings(); renderEvidence(); renderFactualObservations(session);
    const retained = draft(), notes = [];
    if (retained.evidence?.note) notes.push(el("p", `Observation note: ${retained.evidence.note}`));
    for (const [name, row] of Object.entries(retained.ratings || {})) if (row.reason) notes.push(el("p", `${labels[name] || "Rating"}: ${row.reason}`));
    $("review-retained-notes").replaceChildren(...notes);
    $("review-retained-draft").hidden = session.state === "open" || !notes.length;
    $("review-result").hidden = !session.review;
    if (session.review) {
      const evidenceById = evidenceRegistry(session);
      $("review-result-summary").textContent = `Recorded creative result: ${statusLabels[decision.creative_status] || "Inconclusive"}. ${session.current_binding ? "The export still matches this record." : "This record no longer establishes a current result."} Factual and production holds remain separate.`;
      $("review-result-dimensions").replaceChildren(...decision.dimensions.map(item => {
        const row = el("section", undefined, `result-row status-${item.status}`);
        row.append(el("h3", `${labels[item.dimension]} · ${statusLabels[item.status]}${item.score === null ? "" : ` · ${item.score}/5`}${item.critical ? " · Critical defect" : ""}`), el("p", item.reason));
        if (item.gate_reason) row.append(el("p", "The required supporting checks for a pass are incomplete.", "small"));
        if (item.status === "fail" || item.status === "inconclusive") {
          const matched = Array.isArray(item.evidence) ? [...new Set(item.evidence)].map(id => evidenceById.get(id)).filter(Boolean) : [];
          if (matched.length) {
            const list = el("ul");
            for (const observation of matched) {
              const entry = el("li");
              entry.append(evidenceButton(observation), el("p", observation.note));
              list.append(entry);
            }
            row.append(list);
          } else {
            row.append(el("p", "No linked playback evidence for this result.", "small"));
          }
        }
        return row;
      }));
    }
    media(); updateControls();
  }
  let repairEnabled = false, repairCapability = null, repairRehearsalEnabled = false;
  let repairQuoteBasis = null, repairRehearsal = null, repairRehearsalGate = null;
  let repairRehearsalRequest = null, repairRehearsalCapability = null;
  const repairRehearsalEndpoint = api + "/repair-quote-rehearsal";
  const repairRehearsalAck = "I acknowledge this exact offline rehearsal. This does not authorize a purchase.";
  function repairAvailable() {
    if (account !== "owner") return Promise.resolve(false);
    if (!repairCapability) repairCapability = request("/api/v3/repair-workbench", undefined, undefined, true)
      .then(value => {
        const allowed = value.enabled === true && value.provider_dispatch_authorized === false;
        repairRehearsalEnabled = allowed && value.quote_rehearsal === true;
        return allowed;
      }, () => false);
    return repairCapability;
  }
  const repair = {busy: false, controller: null, selection: null, proposal: null, binding: "", run: "", shots: []};
  const repairAsset = /^asset_[a-f0-9]{32}$/, repairRun = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
  const repairStatus = message => { $("repair-status").textContent = message; };
  function repairError(message) {
    $("repair-error").textContent = message; $("repair-error").hidden = !message;
  }
  function repairButtons() {
    $("repair-author-save").disabled = repair.busy;
    $("repair-queue").disabled = repair.busy || !repair.binding || !!repair.run || !$("repair-queue-confirm").checked;
    $("repair-prepare").disabled = repair.busy || !repair.selection || !session?.review || !session.current_binding;
    $("repair-select").disabled = repair.busy || !repair.selection || !repair.proposal;
    $("repair-clear").disabled = repair.busy || !repair.selection || !["selected", "held"].includes(repair.selection.status);
    $("repair-quote-check").disabled = !checked || halted || !!scopeCheck || repair.busy || !repair.controller
      || !!repairRehearsalCapability || repair.selection?.status !== "selected";
    const eligible = rehearsalScopeCurrent(repairRehearsalGate)
      && repair.selection?.status === "selected" && !!repairQuoteBasis;
    const canStart = eligible && !repair.busy && !repairRehearsalRequest;
    $("repair-rehearsal").hidden = !eligible;
    $("repair-rehearsal-prepare").disabled = !canStart;
    const needsAck = canStart && repairRehearsal?.status === "prepared";
    $("repair-rehearsal-confirm").disabled = !needsAck;
    $("repair-rehearsal-ack").disabled = !needsAck || !$("repair-rehearsal-confirm").checked;
  }
  const repairRequest = (path, payload, signal, optional = false, observeStatus) => request(path,
    payload === undefined ? undefined : JSON.stringify({api_version: version, ...payload}), signal, optional, observeStatus);
  function clearRepairRehearsal(revokeScope = false) {
    repairRehearsalRequest?.abort(); repairRehearsalRequest = null;
    if (revokeScope) {
      repairRehearsalCapability?.abort(); repairRehearsalCapability = null;
      repairRehearsalGate = null;
    }
    repairRehearsal = null; repairQuoteBasis = null;
    $("repair-rehearsal").hidden = true;
    $("repair-rehearsal-confirm").checked = false;
    $("repair-rehearsal-status").textContent = "";
  }
  function rehearsalScopeCurrent(pin) {
    return !!pin && checked && !busy && !halted && !scopeCheck && account === "owner" && pin.run === run && run?.id === runID
      && run.scope?.account_id === account && run.scope?.workspace_id === workspace
      && pin.epoch === scopeEpoch && pin.generation === generation && pin.controller === repair.controller
      && pin.session === session;
  }

  async function verifyRepairRehearsalScope(active) {
    if (!repairRehearsalEnabled || !runID || !checked || busy || halted || scopeCheck || repair.controller !== active) return;
    clearRepairRehearsal(true);
    const owner = new AbortController();
    repairRehearsalCapability = owner;
    repairButtons();
    const pin = {run, epoch: scopeEpoch, generation, controller: active, session};
    try {
      const value = await request("/api/v3/repair-workbench", undefined, owner.signal, true);
      if (repairRehearsalCapability === owner && rehearsalScopeCurrent(pin) && value.enabled === true
          && value.quote_rehearsal === true && value.provider_dispatch_authorized === false) {
        repairRehearsalGate = pin;
      }
    } catch (_) {
      if (repairRehearsalCapability === owner) clearRepairRehearsal(true);
    } finally {
      if (repairRehearsalCapability === owner) repairRehearsalCapability = null;
      repairButtons();
    }
  }

  function repairView(value) {
    if (!value || !["empty", "selected", "held", "cleared"].includes(value.status)
        || typeof value.version !== "object" || !Number.isSafeInteger(value.version?.generation)
        || value.version.generation < 0 || (value.version.generation === 0 ? value.version.event_sha256 !== null
          : !/^[a-f0-9]{64}$/.test(value.version.event_sha256 || "")) || value.provider_dispatch_authorized !== false) {
      throw new Error("The saved repair selection could not be verified.");
    }
    repair.selection = value;
    clearRepairRehearsal();
    $("repair-quote-status").textContent = "";
    $("repair-selection-status").textContent = {
      empty: "No proposal selected.", selected: "One proposal is selected for offline review.",
      held: "The selected evidence is held. It no longer verifies.",
      cleared: "The previous selection was cleared. Its history is retained."
    }[value.status];
    repairImpact(repair.proposal || value.impact);
  }
  function repairImpact(value) {
    const target = $("repair-impact");
    if (!value) { target.textContent = ""; return; }
    const checkedShots = shots => Array.isArray(shots) && shots.length <= 96
      && shots.every(s => typeof s === "string" && /^[a-zA-Z0-9_-]{1,80}$/.test(s));
    if (!checkedShots(value.affected_shots) || !checkedShots(value.unchanged_shots))
      throw new Error("The proposed shot evidence could not be checked.");
    target.textContent = `Needs reassessment: ${value.affected_shots.join(", ") || "none"}. Preserved: ${value.unchanged_shots.join(", ") || "none"}.`;
  }
  function showRepairShot() {
    const selected = repair.shots.find(shot => shot.id === $("repair-shot").value);
    $("repair-prompt").value = selected?.prompt || "";
  }
  async function syncRepair() {
    const checkedAt = generation, epoch = scopeEpoch;
    if (halted || !await repairAvailable() || halted || checkedAt !== generation || epoch !== scopeEpoch) return;
    repairEnabled = true;
    if (!runID) {
      $("repair-author-form").hidden = false; $("repair-workbench").hidden = false; repairButtons(); return;
    }
    repair.controller?.abort();
    clearRepairRehearsal(true);
    const active = new AbortController(), currentSession = session?.session_id;
    repair.controller = active;
    $("repair-workbench").hidden = true;
    $("repair-edit-form").hidden = true; $("repair-selection-controls").hidden = true;
    repair.selection = null; repair.proposal = null;
    const current = () => repair.controller === active && !halted && epoch === scopeEpoch && currentSession === session?.session_id;
    try {
      const state = await repairRequest(`${api}/repair-selection`, undefined, active.signal);
      if (!current()) return;
      repairView(state); repairError(""); repairStatus("");
      if (state.status !== "empty") {
        $("repair-workbench").hidden = false; $("repair-selection-controls").hidden = false;
      }
      if (!session?.review || !session.current_binding || run?.state !== "review") return;
      const workbench = await repairRequest(`${api}/repair-workbench`, undefined, active.signal);
      if (!current()) return;
      if (workbench.run_id !== runID || workbench.provider_dispatch_authorized !== false
          || !Array.isArray(workbench.shots) || !workbench.shots.length || workbench.shots.length > 96
          || workbench.shots.some(s => !/^[a-zA-Z0-9_-]{1,80}$/.test(s.id) || typeof s.prompt !== "string"))
        throw new Error("The saved offline draft could not be checked.");
      repair.shots = workbench.shots;
      $("repair-shot").replaceChildren(...repair.shots.map(shot => {
        const option = el("option", shot.id); option.value = shot.id; return option;
      }));
      showRepairShot(); repairView(state); repairError(""); repairStatus("");
      $("repair-edit-form").hidden = false; $("repair-selection-controls").hidden = false;
      $("repair-workbench").hidden = false;
    } catch (failure) {
      if (failure.name === "AbortError" || !current()) return;
      if (failure.code !== "REPAIR_WORKBENCH_HELD") {
        repairError(failure.message); $("repair-workbench").hidden = false;
      }
    } finally {
      if (repair.controller === active) {
        repairButtons();
        if (current() && repair.selection) void verifyRepairRehearsalScope(active);
      }
    }
  }
  async function repairAction(work) {
    if (!repairEnabled || repair.busy || halted || scopeCheck || !checked) return;
    const current = repair.controller, activeSession = session?.session_id, epoch = scopeEpoch;
    const accepts = () => !halted && epoch === scopeEpoch && repair.controller === current && activeSession === session?.session_id;
    repair.busy = true; repairButtons(); repairError("");
    try { await work(accepts); }
    catch (failure) {
      if (!accepts() || failure.name === "AbortError") return;
      if (failure.code === "REPAIR_REHEARSAL_STALE") {
        clearRepairRehearsal();
        repairStatus("Test receipt no longer current. Recheck the selected repair.");
        repairError(failure.message);
        return;
      }
      if (failure.code === "REPAIR_SELECTION_STALE") {
        repair.selection = null; repair.proposal = null; repairImpact(null);
        $("repair-quote-status").textContent = "";
        clearRepairRehearsal();
      }
      repairError(failure.message); repairStatus("No new selection confirmed.");
    } finally { repair.busy = false; repairButtons(); }
  }
  $("repair-author-form").addEventListener("input", () => {
    repair.binding = ""; repair.run = ""; $("repair-queue-confirm").checked = false;
    $("repair-queue-controls").hidden = true; $("repair-run-link").replaceChildren(); repairButtons();
  });
  $("repair-author-form").addEventListener("submit", e => {
    e.preventDefault();
    void repairAction(async accepts => {
      let manifest, entities;
      try {
        manifest = JSON.parse($("repair-manifest").value);
        entities = JSON.parse($("repair-entities").value);
      } catch (_) { throw new Error("Enter valid JSON for the draft and entity declarations."); }
      if (!manifest || typeof manifest !== "object" || Array.isArray(manifest) || !Array.isArray(entities))
        throw new Error("Enter an offline draft object and an array of entities.");
      const inputs = [$("repair-manifest"), $("repair-entities"), $("repair-author-confirm")];
      inputs.forEach(n => { n.disabled = true; });
      try {
        const value = await repairRequest("/api/v3/repair-workbench/bindings",
          {manifest, entities, confirmed_offline: $("repair-author-confirm").checked});
        if (!accepts()) return;
        if (!repairAsset.test(value.binding_revision) || value.provider_dispatch_authorized !== false)
          throw new Error("The new binding could not be checked.");
        repair.binding = value.binding_revision; repair.run = "";
        $("repair-binding-id").textContent = `Saved binding: ${repair.binding}`;
        $("repair-queue-confirm").checked = false; $("repair-queue-controls").hidden = false;
        repairStatus("Offline binding saved. No run has started.");
      } finally { inputs.forEach(n => { n.disabled = false; }); }
    });
  });
  $("repair-queue-confirm").addEventListener("change", repairButtons);
  $("repair-queue").addEventListener("click", () => void repairAction(async accepts => {
    if (!repair.binding || repair.run || !$("repair-queue-confirm").checked) return;
    const binding = repair.binding;
    const value = await repairRequest(`/api/v3/continuity-bindings/${binding}/admit`,
      {request_id: binding, confirmed_offline: true});
    if (!accepts() || binding !== repair.binding) return;
    if (!repairRun.test(value.id) || value.provider_dispatch_authorized !== false)
      throw new Error("The queued run could not be checked. Try the same saved binding to recover it.");
    repair.run = value.id;
    $("repair-run-link").replaceChildren(link("Open offline video run", pin(`/reviews/${repair.run}`)));
    repairStatus("Local test queued. It may take a moment to finish.");
  }));
  $("repair-shot").addEventListener("change", showRepairShot);
  $("repair-edit-form").addEventListener("input", () => {
    repair.proposal = null; repairImpact(repair.selection?.impact); repairButtons();
  });
  $("repair-edit-form").addEventListener("submit", e => {
    e.preventDefault();
    void repairAction(async accepts => {
      if (!repair.selection || !session?.review || !session.current_binding) return;
      const shot = $("repair-shot").value, prompt = $("repair-prompt").value;
      const value = await repairRequest(`${api}/repair-workbench`,
        {shot_id: shot, prompt, session_id: session.session_id}, repair.controller?.signal);
      if (!accepts() || shot !== $("repair-shot").value || prompt !== $("repair-prompt").value) return;
      if (!repairAsset.test(value.repair_revision) || value.provider_dispatch_authorized !== false)
        throw new Error("The new repair proposal could not be verified.");
      repairImpact(value); repair.proposal = value;
      repairStatus("Proposal prepared. Select it separately to save your choice.");
    });
  });
  function changeRepair(action) {
    void repairAction(async accepts => {
      if (!repair.selection || (action === "select" && !repair.proposal)) return;
      const fields = action === "clear" ? {} : {repair_revision: repair.proposal.repair_revision, session_id: session.session_id};
      const value = await repairRequest(`${api}/repair-selection`,
        {action, expected_version: repair.selection.version, ...fields}, repair.controller?.signal);
      if (!accepts()) return;
      repair.proposal = null; repairView(value);
      repairStatus(action === "clear" ? "Selection cleared. Prior history was kept." : "Proposal selected. No regeneration was started.");
    });
  }
  $("repair-select").addEventListener("click", () => changeRepair("select"));
  $("repair-clear").addEventListener("click", () => changeRepair("clear"));
  function verifiedRepairImpact(value, selection) {
    const chosen = selection?.selection, current = selection?.impact, returned = value?.selection;
    const sameFields = (a, b, keys) => !!a && !!b && keys.every(k => typeof a[k] === "string" && a[k] === b[k]);
    const shotIds = ids => Array.isArray(ids) && ids.length <= 96 && new Set(ids).size === ids.length
      && ids.every(id => typeof id === "string" && /^[a-zA-Z0-9_-]{1,80}$/.test(id));
    const sameIds = (a, b) => shotIds(a) && shotIds(b) && a.length === b.length && a.every((id, i) => id === b[i]);
    const affected = value?.affected_shots, unchanged = value?.unchanged_shots;
    if (value?.scope?.account_id !== account || value?.scope?.workspace_id !== workspace
        || value.edit_id !== selection.edit_id || value.run_id !== runID
        || !sameFields(returned, chosen, ["repair_revision", "repair_set_digest",
          "proposed_binding_revision", "proposed_lineage_revision"])
        || !sameFields(returned.previous, chosen.previous, ["run_id", "session_id", "decision_id",
          "binding_sha256", "decision_sha256", "export_revision_id", "export_sha256"])
        || !sameIds(affected, current?.affected_shots) || !sameIds(unchanged, current?.unchanged_shots)
        || !Array.isArray(value.replacement_candidates) || affected.some(id => unchanged.includes(id))
        || typeof value.export_reassessment_required !== "boolean"
        || value.export_reassessment_required !== current?.export_reassessment_required
        || value.consent_available !== false || !/^[a-f0-9]{64}$/.test(value.graph_digest || "")) {
      throw new Error("The selected repair changed or no longer verifies. Refresh saved state.");
    }
    return {affected, unchanged, exportReassessment: value.export_reassessment_required};
  }

  $("repair-quote-check").addEventListener("click", () => {
    if ($("repair-quote-check").disabled) return;
    void repairAction(async accepts => {
      if (repair.selection?.status !== "selected" || !repair.controller || repairRehearsalCapability) return;
      const target = $("repair-quote-status"), expected = repair.selection.version;
      const gate = repairRehearsalGate, selection = repair.selection;
      clearRepairRehearsal();
      target.textContent = "Checking the exact selected repair…";
      try {
        const value = await repairRequest(api + "/repair-quote-basis", undefined, repair.controller?.signal);
        if (!accepts() || repair.selection !== selection) return;
        if (value.schema_version !== "cutline.repair-quote-basis.v1" || value.run_id !== runID
            || value.selection_version?.generation !== expected.generation
            || value.selection_version?.event_sha256 !== expected.event_sha256
            || !/^[a-f0-9]{64}$/.test(value.basis_sha256 || "")
            || value.maximum_provider_cost_cents !== null || value.is_paid_quote !== false
            || value.provider_dispatch_authorized !== false || value.quote_status !== "held") {
          throw new Error("The selected repair changed or no longer verifies. Refresh saved state.");
        }
        const impact = verifiedRepairImpact(value, selection), names = ids => ids.join(", ") || "none";
        target.textContent = "No verified maximum cost. Paid replacements cannot start from this workspace. "
          + `Needs reassessment: ${names(impact.affected)}. Preserved shots: ${names(impact.unchanged)}. `
          + (impact.exportReassessment ? "A new export needs review. " : "") + "The previous export is retained.";
        if (gate === repairRehearsalGate && rehearsalScopeCurrent(gate)) repairQuoteBasis = value;
      } catch (failure) {
        if (accepts() && repair.selection === selection) {
          target.textContent = "";
          repair.selection = null; repair.proposal = null; repairImpact(null);
          clearRepairRehearsal();
        }
        throw failure;
      }
    });
  });

  function viewRepairRehearsal(value, basis, displayed = null) {
    const receipt = value.receipt, version = repair.selection?.version, ack = value.acknowledgement;
    if (value.schema_version !== "cutline.repair-quote-rehearsal.v1" || !["prepared", "acknowledged"].includes(value.status)
        || value.real_consent !== false || value.provider_dispatch_authorized !== false
        || value.production_qualified !== false || value.acknowledgement_text !== repairRehearsalAck
        || receipt?.scope?.account_id !== account || receipt?.scope?.workspace_id !== workspace || receipt.run_id !== runID
        || receipt.selection_version?.generation !== version?.generation
        || receipt.selection_version?.event_sha256 !== version?.event_sha256
        || receipt.basis_sha256 !== basis.basis_sha256 || receipt.graph_sha256 !== basis.graph_digest
        || receipt.edit_id !== basis.edit_id || receipt.principal_id !== basis.principal_id
        || receipt.selected_repair?.repair_set_digest !== repair.selection?.selection?.repair_set_digest
        || receipt.terms_version !== "cutline.synthetic-repair-work-units.v1" || receipt.is_paid_quote !== false
        || receipt.maximum_provider_cost_cents !== null || receipt.real_consent !== false
        || receipt.provider_dispatch_authorized !== false || receipt.production_qualified !== false
        || !/^repair_rehearsal_[a-f0-9]{32}$/.test(receipt.receipt_id || "")
        || !/^[a-f0-9]{64}$/.test(value.receipt_sha256 || "") || !Number.isSafeInteger(receipt.synthetic_work_units)
        || receipt.synthetic_work_units <= 0
        || (displayed === null ? (value.status !== "prepared" || ack !== null) : (
          value.status !== "acknowledged" || receipt.receipt_id !== displayed.receipt.receipt_id
          || value.receipt_sha256 !== displayed.receipt_sha256 || receipt.synthetic_work_units !== displayed.receipt.synthetic_work_units
          || ack?.kind !== "offline_rehearsal_acknowledgement" || ack.receipt_id !== receipt.receipt_id
          || ack.receipt_sha256 !== value.receipt_sha256 || ack.synthetic_work_units !== receipt.synthetic_work_units
          || ack.run_id !== runID || ack.scope?.account_id !== account || ack.scope?.workspace_id !== workspace
          || ack.edit_id !== receipt.edit_id || ack.principal_id !== receipt.principal_id
          || ack.selection_version?.generation !== version?.generation || ack.selection_version?.event_sha256 !== version?.event_sha256
          || ack.basis_sha256 !== basis.basis_sha256 || ack.graph_sha256 !== basis.graph_digest
          || ack.terms_version !== receipt.terms_version || ack.acknowledgement !== repairRehearsalAck
          || ack.real_consent !== false || ack.provider_dispatch_authorized !== false || ack.production_qualified !== false))) {
      throw new Error("This test receipt does not match the current repair selection.");
    }
    repairRehearsal = value;
    $("repair-rehearsal-confirm").checked = false;
    $("repair-rehearsal-status").textContent = value.status === "acknowledged"
      ? "Offline acknowledgment recorded. No purchase or regeneration authorized."
      : `Exact test receipt prepared: ${receipt.synthetic_work_units} synthetic work units. Not a payment quote.`;
  }

  async function runRepairRehearsal(action) {
    const gate = repairRehearsalGate, basis = repairQuoteBasis, selection = repair.selection, current = repairRehearsal;
    if (!rehearsalScopeCurrent(gate) || repair.busy || repairRehearsalRequest || !basis
        || selection?.status !== "selected" || (action === "acknowledge"
            && (current?.status !== "prepared" || !$("repair-rehearsal-confirm").checked))) return;
    const owner = new AbortController();
    repairRehearsalRequest = owner;
    repairRehearsal = null;
    $("repair-rehearsal-confirm").checked = false;
    $("repair-rehearsal-status").textContent = action === "prepare"
      ? "Preparing the exact offline test receipt…" : "Matching only this offline test receipt…";
    repairButtons();
    const accept = () => repairRehearsalRequest === owner && !owner.signal.aborted
      && repairRehearsalGate === gate && rehearsalScopeCurrent(gate)
      && repairQuoteBasis === basis && repair.selection === selection;
    try {
      const payload = action === "prepare" ? {request_id: crypto.randomUUID(),
        expected_version: selection.version, basis_sha256: basis.basis_sha256} : {
        receipt_id: current.receipt.receipt_id, receipt_sha256: current.receipt_sha256,
        synthetic_work_units: current.receipt.synthetic_work_units, acknowledgement: repairRehearsalAck, confirmed: true};
      // Scope/auth errors from an obsolete rehearsal response may not
      // displace unrelated Review/repair work from a newer checked scope.
      let value, httpStatus;
      try {
        value = await repairRequest(repairRehearsalEndpoint + "/" + action, payload, owner.signal, true,
          action === "acknowledge" ? status => { httpStatus = status; } : undefined);
      } catch (failure) {
        // Only an ambiguous acknowledgement may be recovered. Do not
        // reinterpret a scope refusal or explicit stale/held outcome.
        if (action !== "acknowledge" || !accept() || failure.name === "AbortError" || failure.scopeFailure
            || failure.code === "REPAIR_REHEARSAL_STALE" || failure.code === "REPAIR_REHEARSAL_HELD"
            || (httpStatus !== undefined && ![200, 201, 500, 502, 503, 504].includes(httpStatus))) throw failure;
        $("repair-rehearsal-status").textContent = "Checking whether this exact offline acknowledgment was saved…";
        try {
          const saved = await repairRequest(repairRehearsalEndpoint, undefined, owner.signal, true);
          if (accept()) viewRepairRehearsal(saved, basis, current);
        } catch (unconfirmed) {
          if (accept()) {
            clearRepairRehearsal(!!unconfirmed.scopeFailure);
            repairStatus("Offline acknowledgment could not be confirmed. Recheck the selected repair. Nothing was resent.");
          }
        }
        return;
      }
      if (accept()) viewRepairRehearsal(value, basis, action === "acknowledge" ? current : null);
    } catch (failure) {
      if (accept() && failure.name !== "AbortError") {
        if (failure.code === "REPAIR_REHEARSAL_STALE") {
          clearRepairRehearsal();
          repairStatus("Test receipt no longer current. Recheck the selected repair.");
        } else if (failure.code === "REPAIR_REHEARSAL_HELD") {
          $("repair-rehearsal-status").textContent = "No current offline record could be verified.";
        } else {
          clearRepairRehearsal(true);
          repairStatus("The offline rehearsal could not be verified. Refresh saved Review state before continuing.");
        }
      }
    } finally {
      if (repairRehearsalRequest === owner) repairRehearsalRequest = null;
      repairButtons();
    }
  }
  $("repair-rehearsal-confirm").addEventListener("change", repairButtons);
  $("repair-rehearsal-prepare").addEventListener("click", () => { void runRepairRehearsal("prepare"); });
  $("repair-rehearsal-ack").addEventListener("click", () => { void runRepairRehearsal("acknowledge"); });

  let longCapability, longPlan, longBusy = false;
  const longStatus = text => { $("long-silent-status").textContent = text; };
  const longError = text => { $("long-silent-error").textContent = text; $("long-silent-error").hidden = !text; };
  function longButtons() {
    $("long-silent-preview").disabled = longBusy || halted;
    $("long-silent-queue").disabled = longBusy || halted || !longPlan || !$("long-silent-ack").checked;
  }
  async function syncLongSilent() {
    if (runID || halted || account !== "owner") return;
    const epoch = scopeEpoch, token = generation;
    if (!longCapability) longCapability = request("/api/v3/capabilities", undefined, undefined, true)
      .then(data => {
        const value = data.long_silent_render;
        return value?.profile === "long-silent-1801-1830-v1" && value.fps === 30
          && value.minimum_frames === 1801 && value.maximum_profile_frames === 1830
          && value.required_shots === 5 && value.minimum_only === true && value.full_silence === true
          && value.mode === "synthetic_offline" && value.provider_dispatch_authorized === false;
      }, () => false);
    if (await longCapability && !halted && epoch === scopeEpoch && token === generation) $("long-silent-workbench").hidden = false;
  }
  function longDraft() {
    const floor = $("long-silent-minimum").valueAsNumber;
    const lengths = Array.from({length: 5}, (_, index) => $("long-silent-shot-" + index).valueAsNumber);
    const total = lengths.reduce((a, b) => a + b, 0);
    if (!Number.isSafeInteger(floor) || floor < 1801 || floor > 1830
        || lengths.some(n => !Number.isSafeInteger(n) || n < 90 || n > 450) || total < floor || total > 1830)
      throw new Error("The five cuts must cover the chosen minimum, with a total no greater than 1,830 frames.");
    const events = lengths.map((_, i) => ({id: "event_" + i, description: "Moving local test pattern for cut " + (i + 1),
      repeat_of: null, repeat_reason: null}));
    let cursor = 0;
    return {schema_version: "cutline.v3", stage: "draft", revision_id: "private_long_silent",
      duration_policy: {minimum_frames: floor, target_frames: null, maximum_frames: null},
      entities: [], events, scenes: [{id: "scene_0", event_ids: events.map(e => e.id), description: "Moving local test cuts"}],
      shots: lengths.map((frames, i) => ({id: "shot_" + i, scene_id: "scene_0", event_ids: [events[i].id],
        purpose: "Inspect synthetic test movement in cut " + (i + 1), prompt: "Distinct local calibration pattern " + (i + 1),
        entity_states: [], generation: {capability_id: "fixture-video", mode: "text_to_video",
          duration_frames: Math.ceil(frames / 30) * 30, width: 720, height: 1280, reference_asset_ids: []},
        depends_on: [], repeat_of: null, repeat_reason: null})),
      audio: [{id: "quiet", kind: "silence", text: "", planned_duration_frames: total, measured_duration_frames: null,
        depends_on: []}], assets: [], timeline: {duration_frames: total,
        video: lengths.map((frames, i) => {const start = cursor; cursor += frames; return {id: "cut_" + i,
          shot_id: "shot_" + i, start_frame: start, duration_frames: frames, source_in_frame: 0};}),
        audio: [{id: "silence", audio_id: "quiet", start_frame: 0, duration_frames: total, source_in_frame: 0}]}};
  }
  function longClear() {
    longPlan = null; $("long-silent-ack").checked = false; $("long-silent-confirm").hidden = true; longButtons();
  }
  $("long-silent-form").addEventListener("input", longClear);
  $("long-silent-ack").addEventListener("change", longButtons);
  $("long-silent-form").addEventListener("submit", e => {
    e.preventDefault();
    if (longBusy || halted || scopeCheck || !checked) return;
    const epoch = scopeEpoch;
    void (async () => {
      const pixels = Array.from($("long-silent-form").querySelectorAll("input"));
      longBusy = true; longClear(); longError(""); $("long-silent-result").replaceChildren();
      pixels.forEach(n => { n.disabled = true; });
      try {
        const manifest = longDraft();
        const value = await repairRequest("/api/v3/plans", {mode: "offline", manifest});
        if (halted || epoch !== scopeEpoch) return;
        const total = manifest.timeline.duration_frames;
        if (!/^plan_[a-f0-9]{32}$/.test(value.plan_id || "") || value.summary?.duration_frames !== total
            || value.long_silent_render?.profile !== "long-silent-1801-1830-v1" || value.provider_dispatch_authorized !== false)
          throw new Error("The exact offline preview could not be checked.");
        longPlan = {id: value.plan_id, request: "long_" + value.plan_id, frames: total};
        $("long-silent-confirm").hidden = false;
        longStatus("Preview saved: " + total + " frames (" + (total / 30).toFixed(3) + " s). Nothing queued yet.");
      } catch (failure) { if (!halted && epoch === scopeEpoch) longError(failure.message); }
      finally { longBusy = false; pixels.forEach(n => { n.disabled = false; }); longButtons(); }
    })();
  });
  $("long-silent-queue").addEventListener("click", () => {
    if (!longPlan || longBusy || halted || scopeCheck || !checked || !$("long-silent-ack").checked) return;
    const epoch = scopeEpoch;
    void (async () => {
      const plan = longPlan;
      longBusy = true; longError(""); longButtons();
      try {
        const value = await repairRequest("/api/v3/runs", {plan_id: plan.id, request_id: plan.request, confirmed_offline: true});
        if (halted || epoch !== scopeEpoch) return;
        if (!repairRun.test(value.id || "")) throw new Error("The queued local run could not be checked.");
        const current = longPlan === plan;
        if (current) longClear();
        $("long-silent-result").replaceChildren(link("Open saved offline run", pin("/reviews/" + value.id)));
        longStatus("The offline test is queued. Its saved video appears only after native checks pass.");
      } catch (failure) { if (!halted && epoch === scopeEpoch) longError(failure.message + " Retry only the same saved preview to recover its run."); }
      finally { longBusy = false; longButtons(); }
    })();
  });
  const normalizationURL = "/api/v3/offline-narration-normalization";
  const normalizationSchema = "cutline.offline-normalization-review.v1";
  const normalizationSha = /^[a-f0-9]{64}$/;
  const normalizationRun = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
  let narrationRequest = null, narrationSource = null, narrationPoll = null, narrationPolls = 0;
  let narrationPhase = "";
  function narrationControls() {
    const blocked = !checked || !!scopeCheck || !!narrationRequest || halted;
    const confirm = $("normalization-confirm");
    $("normalization-controls").hidden = narrationPhase !== "ready";
    confirm.disabled = blocked || narrationPhase !== "ready";
    $("normalization-start").disabled = confirm.disabled || !confirm.checked;
    $("normalization-refresh").hidden = !["queued", "running", "unknown"].includes(narrationPhase);
    $("normalization-refresh").disabled = blocked;
  }
  function narrationMedia(id, files) {
    const panel = $(id), player = $(id + "-video"), links = $(id + "-links");
    panel.hidden = !files;
    if (!files) {
      player.pause(); player.removeAttribute("src"); player.replaceChildren(); player.load();
      links.replaceChildren();
      return;
    }
    const href = pin(files.mp4.path);
    if (player.getAttribute("src") !== href) {
      player.src = href;
      const track = el("track");
      track.kind = "captions"; track.label = "Captions"; track.srclang = "en"; track.src = pin(files.vtt.path);
      player.replaceChildren(track);
    }
    links.replaceChildren(link("Download MP4", href), link("Download captions", pin(files.vtt.path)));
  }
  function clearNormalization() {
    narrationRequest?.abort(); narrationRequest = null; clearTimeout(narrationPoll);
    narrationPoll = null; narrationSource = null; narrationPolls = 0; narrationPhase = "";
    $("normalization-workbench").hidden = true;
    $("normalization-confirm").checked = false; $("normalization-status").textContent = "";
    narrationMedia("normalization-original", null); narrationMedia("normalization-result", null);
    narrationControls();
  }
  function validateNormalization(data) {
    const validFiles = (files, side, digest) => normalizationSha.test(digest)
      && ["mp4", "vtt"].every(kind => files?.[kind]?.path === `${normalizationURL}/${side}/${digest}/${kind}`
        && normalizationSha.test(files[kind].sha256) && Number.isSafeInteger(files[kind].bytes)
        && files[kind].bytes > 0 && files[kind].bytes <= (kind === "mp4" ? 67108864 : 1048576));
    if (data.schema_version !== normalizationSchema || data.scope?.account_id !== account
        || data.scope?.workspace_id !== workspace || data.provider_dispatch_authorized !== false
        || data.publication_authorized !== false || !normalizationRun.test(data.source_run_id)
        || !["ready", "queued", "running", "held", "verified"].includes(data.status)
        || !validFiles(data.original, "original", data.source_sha256)
        || (data.status === "verified" ? (!validFiles(data.normalized, "normalized", data.result_sha256)
          || !["unchanged", "reduced"].includes(data.level_change)
          || data.normalized.vtt.sha256 !== data.original.vtt.sha256
          || data.normalized.vtt.bytes !== data.original.vtt.bytes) : data.normalized !== null)
        || (narrationSource && data.source_sha256 !== narrationSource)) throw new Error("Unsupported narration evidence.");
  }
  async function syncNormalization() {
    if (runID || account !== "owner" || workspace !== "default" || halted || narrationRequest) return;
    const token = generation, epoch = scopeEpoch, owner = new AbortController();
    narrationRequest = owner;
    narrationControls();
    try {
      const data = await request(normalizationURL, undefined, owner.signal, true);
      if (owner !== narrationRequest || token !== generation || epoch !== scopeEpoch || halted) return;
      validateNormalization(data);
      narrationSource = data.source_sha256;
      narrationPhase = data.status;
      narrationMedia("normalization-original", data.original); narrationMedia("normalization-result", data.normalized);
      $("normalization-workbench").hidden = false;
      const stateCopy = {
        ready: "Original verified. Start a separate offline check when you’re ready.",
        queued: "Queued. The original stays available.",
        running: "Checking the level and verifying the comparison video. The original stays available.",
        held: data.hold_reason === "too_quiet" ? "Narration is below the supported level. Cutline didn’t boost it or change the original."
          : data.hold_reason === "outside_trial" ? "No supported adjustment was found. The original hasn’t changed."
          : "The comparison could not be verified. The original hasn’t changed.",
        verified: data.level_change === "unchanged" ? "Verified: no level change was needed." : "Verified: the narration level was reduced."
      };
      $("normalization-status").textContent = stateCopy[narrationPhase];
      if (["queued", "running"].includes(narrationPhase) && narrationPolls++ < 18 && document.visibilityState !== "hidden") {
        narrationPoll = setTimeout(() => { narrationPoll = null; void syncNormalization(); }, 3500);
      }
    } catch (failure) {
      if (owner !== narrationRequest || halted) return;
      if (failure.status === 404 || !narrationSource || failure.message === "Unsupported narration evidence.") {
        clearNormalization();
      } else {
        narrationPhase = "unknown";
        narrationMedia("normalization-result", null);
        $("normalization-status").textContent = "Status couldn’t be checked. Refresh to see whether the request was saved.";
      }
    } finally {
      if (owner === narrationRequest) { narrationRequest = null; narrationControls(); }
    }
  }
  for (const [playing, other] of [["original", "result"], ["result", "original"]]) {
    $(`normalization-${playing}-video`).addEventListener("play", () => $(`normalization-${other}-video`).pause());
  }
  $("normalization-confirm").addEventListener("change", narrationControls);
  $("normalization-refresh").addEventListener("click", () => {
    if ($("normalization-refresh").disabled) return;
    clearTimeout(narrationPoll); narrationPoll = null; narrationPolls = 0; void syncNormalization();
  });
  $("normalization-start").addEventListener("click", () => {
    if ($("normalization-start").disabled || !narrationSource || halted) return;
    void (async () => {
      const owner = new AbortController(), savedSource = narrationSource;
      narrationRequest = owner; narrationPhase = "unknown";
      $("normalization-confirm").checked = false;
      $("normalization-status").textContent = "Saving the offline request…";
      narrationControls();
      try {
        const reply = await request(normalizationURL, JSON.stringify({api_version: version,
          source_sha256: savedSource, confirmed_offline: true}), owner.signal, true);
        if (owner !== narrationRequest || halted) return;
        if (reply.schema_version !== normalizationSchema || reply.status !== "submitted"
            || reply.source_sha256 !== savedSource || reply.scope?.account_id !== account
            || reply.scope?.workspace_id !== workspace) throw new Error("Unsupported narration receipt.");
      } catch (_) {
        if (owner !== narrationRequest || halted) return;
      }
      if (owner === narrationRequest) {
        narrationRequest = null; narrationPolls = 0;
        await syncNormalization(); // Recover the saved request without another POST.
      }
    })();
  });

  const privateNativeURL = "/api/v3/private-native-export";
  let privateNativeRequest = null;
  function clearPrivateNative() {
    privateNativeRequest?.abort(); privateNativeRequest = null;
    $("private-native-evidence").hidden = true;
    $("private-native-status").textContent = "";
    $("private-native-receipt").replaceChildren();
    $("private-native-downloads").replaceChildren();
  }
  async function syncPrivateNative(token, epoch) {
    if (runID || account !== "owner" || workspace !== "default" || halted) return;
    clearPrivateNative();
    const owner = new AbortController();
    privateNativeRequest = owner;
    try {
      const value = await request(privateNativeURL, undefined, owner.signal, true);
      if (privateNativeRequest !== owner || token !== generation || epoch !== scopeEpoch || halted) return;
      const sha = /^[a-f0-9]{64}$/, asset = /^asset_[a-f0-9]{32}$/;
      const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
      const valid = (entry, kind) => entry?.path === `${privateNativeURL}/${value.receipt_sha256}/${kind}`
        && asset.test(entry.revision_id) && sha.test(entry.sha256)
        && Number.isSafeInteger(entry.bytes) && entry.bytes > 0;
      const gain = value.profile === "gain";
      const narratedDissolve = value.profile === "narrated_dissolve";
      const snapshot = gain || narratedDissolve;
      if (value.schema_version !== "cutline.private-native-readback.v1"
          || !["narrated", "silent", "dissolve", "gain", "narrated_dissolve"].includes(value.profile)
          || value.scope?.account_id !== account || value.scope?.workspace_id !== workspace
          || !uuid.test(value.run_id) || !uuid.test(value.verify_attempt_id)
          || !/^execution_[a-f0-9]{64}$/.test(value.execution_revision_id) || !sha.test(value.receipt_sha256)
          || value.technical_status !== "pass" || value.creative_status !== "not_assessed"
          || value.production_qualified !== false || value.publication_authorized !== false
          || value.provider_dispatch_authorized !== false
          || (snapshot ? (value.native_committed_render_verified !== true || value.retained_snapshot !== true
                           || !uuid.test(value.render_attempt_id) || value.render_attempt_id === value.verify_attempt_id)
                       : value.native_same_attempt_verified !== true)
          || (narratedDissolve && (!uuid.test(value.caption_attempt_id)
              || [value.render_attempt_id, value.verify_attempt_id].includes(value.caption_attempt_id)))
          || !Number.isSafeInteger(value.measured_frames) || value.measured_frames < 450 || value.measured_frames > 1800
          || ((value.profile === "dissolve" || narratedDissolve) && value.measured_frames !== 450)
          || !valid(value.downloads?.mp4, "mp4") || !valid(value.downloads?.vtt, "vtt")) return;
      const profileLabel = gain ? "Saved offline narration gain snapshot"
        : narratedDissolve ? "Saved offline narrated dissolve snapshot"
        : value.profile === "dissolve" ? "Fixed silent dissolve" : `${value.profile} synthetic test`;
      $("private-native-status").textContent = `Native technical verification passed · ${profileLabel} · ${value.measured_frames} frames`;
      pairs($("private-native-receipt"), [["Assessed execution", value.execution_revision_id],
        ...(narratedDissolve ? [["Captions attempt", value.caption_attempt_id]] : []),
        ...(snapshot ? [["Render attempt", value.render_attempt_id]] : []),
        ["Verify attempt", value.verify_attempt_id], ["Receipt SHA-256", value.receipt_sha256]]);
      $("private-native-downloads").replaceChildren(link("Download exact MP4", pin(value.downloads.mp4.path)),
        link("Download matching VTT", pin(value.downloads.vtt.path)));
      $("private-native-evidence").hidden = false;
    } catch (_) {
      // Missing, disabled, held, mis-scoped and stale native receipts never
      // render an ordinary Review result or leave previously shown links.
      if (privateNativeRequest === owner) clearPrivateNative();
    }
  }

  const savedStepStates = Object.freeze({
    pending: "Waiting", running: "Running", dispatching: "Sending request",
    accepted: "Accepted; waiting for a result", uncertain: "Outcome not confirmed",
    done: "Complete", failed: "Needs attention", cancelled: "Cancelled"
  });
  const savedStepKinds = Object.freeze({
    audio: "Narration", silence: "Silence", timeline: "Timeline",
    render: "Render", captions: "Captions", verify: "Technical check"
  });
  const savedOutcomeCopy = Object.freeze({
    queued: "Saved run: waiting to start.", running: "Saved run: in progress.",
    hold: "Saved run: on hold.", review: "Saved run: ready for review.",
    cancelled: "Saved run: cancelled.",
    accepted: "Saved run: a step was accepted and is awaiting a result.",
    uncertain: "Saved run: a step's outcome is not confirmed."
  });
  function savedOutcomeFor(canonical) {
    if (canonical?.id !== runID || !localCommandScope(canonical.scope) || !commandHash(canonical.execution_digest) ||
        canonical.revision_id !== "execution_" + canonical.execution_digest ||
        typeof canonical.state !== "string" || !["queued", "running", "hold", "review", "cancelled"].includes(canonical.state) ||
        !Array.isArray(canonical.nodes) || !canonical.nodes.length ||
        canonical.nodes.some(node => typeof node?.state !== "string" || !Object.hasOwn(savedStepStates, node.state))) return null;
    const outstanding = canonical.nodes.some(node => node.state === "uncertain") ? "uncertain"
      : canonical.nodes.some(node => node.state === "accepted") ? "accepted" : null;
    if (canonical.state === "review" &&
        (canonical.cancel_requested !== false || canonical.nodes.some(node => node.state !== "done"))) return null;
    if (canonical.state === "cancelled" &&
        (canonical.cancel_requested !== true || canonical.nodes.some(node =>
          ["running", "dispatching", "accepted", "uncertain"].includes(node.state)))) return null;
    return {digest: canonical.execution_digest, category: outstanding || canonical.state};
  }
  function paintSavedOutcome(next) {
    const region = $("review-saved-outcome");
    if (!next) {
      if (region.textContent) region.textContent = "";
      // Absence is not an outcome and does not manufacture a new identity.
      shownSavedOutcome = null;
      return;
    }
    if (shownSavedOutcome?.digest === next.digest && shownSavedOutcome.category === next.category) return;
    shownSavedOutcome = next;
    const copy = savedOutcomeCopy[next.category];
    if (region.textContent !== copy) region.textContent = copy;
  }
  function renderSavedSteps(nodes) {
    const rows = Array.isArray(nodes) ? nodes : [];
    let shot = 0;
    $("review-steps").replaceChildren(...rows.map(node => {
      const kind = node?.kind, state = node?.state;
      const label = kind === "video" ? "Shot step " + (++shot)
        : typeof kind === "string" && Object.hasOwn(savedStepKinds, kind) ? savedStepKinds[kind] : "Saved step";
      const detail = typeof state === "string" && Object.hasOwn(savedStepStates, state)
        ? savedStepStates[state] : "Status unavailable";
      return el("li", label + ": " + detail);
    }));
    $("review-steps-empty").hidden = rows.length > 0;
  }

  const technicalCopy = {
    VERIFY_PASSED: ["pass", "The recorded technical checks passed for this exact saved export."],
    VERIFY_FAILED: ["hold", "The saved Verify result failed. This export is on hold."],
    VERIFY_INCONCLUSIVE: ["inconclusive", "The saved Verify result did not establish a pass."],
    VERIFY_PENDING: ["inconclusive", "This run has not finished its technical check."],
    RUN_CANCELLED: ["hold", "This run was cancelled. No current technical pass is shown."],
    RUN_HELD: ["hold", "The run is on hold. No current technical pass is shown."],
    EVIDENCE_MISMATCH: ["hold", "The saved video and technical evidence no longer match. No current pass is shown."]
  };
  const verifyHoldCopy = {
    EXPORT_VIDEO_PROFILE: "The saved video does not match the expected portrait size, frame rate or duration. Check those settings before trying again.",
    EXPORT_AUDIO_PROFILE: "The saved video is missing its required 48 kHz stereo AAC audio track or the track format is wrong. Check the soundtrack before trying again.",
    CAPTION_REVISION: "The saved captions do not match this video’s timeline. Check the caption timings before trying again.",
    EXPORT_VISUAL_CONTRADICTION: "The saved export shows an unexpected black or frozen interval. Compare it with the saved original shot before trying again.",
    EXPORT_NARRATION_LOSS: "Expected narration is missing from part of the saved export. Compare it with the original voice take before trying again.",
    EXPORT_VISUAL_COVERAGE: "The visual check could not cover the whole saved export. Check the saved video and try again.",
    EXPORT_MIX_COVERAGE: "The audio check could not cover the saved soundtrack. Check the saved video and voice take before trying again.",
    EXPORT_REVISION_CHANGED: "The saved video changed during verification. Reopen the current export before trying again."
  };
  const audioCoverageCopy = {
    declared_silence_checked: "Decoded soundtrack checked against declared silence.",
    selected_waveform_windows_matched: "Selected narration waveform windows matched the saved source; individual words were not checked.",
    mix_windows_partially_assessed: "Some planned narration was too weak or short to check. Only the measurable parts were assessed; individual words were not checked.",
    mix_windows_unassessed: "The planned narration was too weak or short to check against the saved takes. Individual words were not checked.",
    sound_present_only: "Sound detected in the decoded soundtrack; speech and the final words were not checked.",
    not_reported: "No audio coverage summary is available for this saved check."
  };
  function technicalCoverage(value) {
    const visual = value?.visual, count = visual?.sample_count;
    let sampled = "No visual sampling summary is available for this saved check.";
    if (Number.isSafeInteger(count) && count >= 2 && count <= 301) {
      if (visual.method === "whole_video_samples") sampled = count + " samples across the video, not a continuous check.";
      if (visual.method === "per_cut_samples") sampled = count + " samples, two per cut, not a continuous check.";
    }
    return [["Visual sampling", sampled],
      ["Audio coverage", typeof value?.audio === "string" && Object.hasOwn(audioCoverageCopy, value.audio)
        ? audioCoverageCopy[value.audio] : audioCoverageCopy.not_reported],
      ["Not established", "Continuous black or frozen footage checks, individual spoken words, and creative quality."]];
  }
  function resetTechnical() {
    measuredStoryboard?.clear();
    technicalRequest?.abort(); technicalRequest = null;
    $("review-technical").hidden = true;
    $("review-technical-read").disabled = true;
    $("review-technical-status").textContent = "";
    $("review-technical-evidence").replaceChildren();
  }

  async function readTechnical() {
    if (!checked || halted || busy || !run || technicalRequest || account !== "owner") return;
    const expected = run, epoch = scopeEpoch, owner = new AbortController();
    technicalRequest = owner;
    const button = $("review-technical-read"), output = $("review-technical-status");
    button.disabled = true;
    output.textContent = "Checking the exact saved export…";
    $("review-technical-evidence").replaceChildren();
    try {
      const value = await request(`${api}/export-technical-status`, undefined, owner.signal);
      if (owner !== technicalRequest || epoch !== scopeEpoch || halted || run !== expected) return;
      const reason = technicalCopy[value.reason], checkedEvidence = value.evidence;
      const sha = /^[a-f0-9]{64}$/, asset = /^asset_[a-f0-9]{32}$/;
      const saved = (label, id) => expected.exports?.some(item => item.label === label && item.revision_id === id);
      if (value.schema_version !== "cutline.export-technical-status.v1" || value.run_id !== runID
          || value.scope?.account_id !== account || value.scope?.workspace_id !== workspace
          || value.execution_digest !== expected.execution_digest || !sha.test(value.execution_digest)
          || value.execution_revision_id !== "execution_" + value.execution_digest
          || value.basis !== "ordinary_local_verify" || value.native_success_receipt !== false
          || value.production_qualified !== false || value.provider_dispatch_authorized !== false
          || !reason || reason[0] !== value.status
          || (["VERIFY_PASSED", "VERIFY_FAILED", "VERIFY_INCONCLUSIVE"].includes(value.reason)) !== !!checkedEvidence) {
        throw new Error("The technical result could not be matched to the current saved video.");
      }
      const rows = [["Assessed execution", value.execution_revision_id]];
      if (checkedEvidence) {
        const r = checkedEvidence.render_revision_id, v = checkedEvidence.verification_revision_id;
        if (!asset.test(r) || !asset.test(v) || !sha.test(checkedEvidence.render_sha256)
            || !sha.test(checkedEvidence.verification_sha256) || !saved("Clean video", r) || !saved("Technical evidence", v)
            || !Number.isSafeInteger(checkedEvidence.frame_count) || checkedEvidence.frame_count !== expected.timeline?.duration_frames
            || checkedEvidence.fps !== 30) {
          throw new Error("The technical result refers to a different saved export.");
        }
        rows.push(["Saved video revision", r], ["Verify revision", v],
          ["Measured frames", String(checkedEvidence.frame_count)]);
      }
      if (value.reason === "VERIFY_PASSED") rows.push(...technicalCoverage(value.coverage));
      const hold = value.verify_hold;
      output.textContent = value.reason === "RUN_HELD" && typeof hold === "string" && Object.hasOwn(verifyHoldCopy, hold)
        ? verifyHoldCopy[hold] : reason[1];
      pairs($("review-technical-evidence"), rows);
    } catch (failure) {
      if (owner !== technicalRequest || epoch !== scopeEpoch || halted || failure.name === "AbortError") return;
      output.textContent = failure.status === 404
        ? "Technical export status is unavailable here."
        : "The current export evidence could not be checked. No pass is shown.";
    } finally {
      if (owner === technicalRequest) { technicalRequest = null; button.disabled = !checked || halted; }
    }
  }

  $("review-technical-read").addEventListener("click", () => { void readTechnical(); });

  let quietJoinRequest = null;
  const quietJoinButton = $("quiet-join-submit");
  const quietJoinConfirm = $("quiet-join-confirm");
  const quietJoinStatus = $("quiet-join-status");
  function quietJoinAllowed() {
    return !halted && checked && account === "owner" && run?.state === "review"
      && run.id === runID && run.can_try_quiet_join_revision === true
      && /^[a-f0-9]{64}$/.test(run.execution_digest || "");
  }
  function quietJoinControls() {
    $("review-quiet-joins").hidden = !quietJoinAllowed();
    quietJoinButton.disabled = !quietJoinAllowed() || !quietJoinConfirm.checked || !!quietJoinRequest;
  }
  function clearQuietJoin() {
    quietJoinRequest?.abort(); quietJoinRequest = null;
    $("review-quiet-joins").hidden = true;
    quietJoinConfirm.checked = false; quietJoinButton.disabled = true;
    quietJoinStatus.textContent = ""; $("quiet-join-result").replaceChildren();
  }
  quietJoinConfirm.addEventListener("change", quietJoinControls);
  quietJoinButton.addEventListener("click", () => {
    if (!quietJoinAllowed() || quietJoinButton.disabled) return;
    const owner = new AbortController();
    const expected = run.execution_digest, epoch = scopeEpoch;
    quietJoinRequest = owner; quietJoinControls();
    quietJoinStatus.textContent = "Checking saved media and queuing the local copy…";
    void (async () => {
      try {
        const reply = await request(api + "/quiet-join-revision",
          JSON.stringify({api_version: version, parent_execution_digest: expected, confirmed_offline: true}), owner.signal);
        if (quietJoinRequest !== owner || epoch !== scopeEpoch || !quietJoinAllowed()) return;
        if (reply.parent_run_id !== runID || reply.parent_execution_digest !== expected
            || reply.profile !== "cutline.offline-quiet-narration-join.v1" || reply.provider_dispatch_authorized !== false
            || reply.id === runID || !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(reply.id || ""))
          throw new Error("The saved local copy could not be matched to this video.");
        quietJoinConfirm.checked = false;
        $("quiet-join-result").replaceChildren(link("Open separate offline render", pin("/reviews/" + reply.id)));
        quietJoinStatus.textContent = "Separate offline render saved. It appears for playback only after export checks pass.";
      } catch (failure) {
        if (quietJoinRequest !== owner || epoch !== scopeEpoch || halted || failure.name === "AbortError") return;
        quietJoinStatus.textContent = failure.status === 409 ? failure.message
          : failure.message + " Use the same action to recover any saved copy.";
      } finally {
        if (quietJoinRequest === owner) { quietJoinRequest = null; quietJoinControls(); }
      }
    })();
  });

  async function refresh() {
    factualRead?.abort(); factualRead = null;
    factualAction?.abort(); factualAction = null;
    clearPrivateNative(); clearNormalization(); clearQuietJoin();
    clearRepairRehearsal(true);
    if (halted || busy) return;
    const epoch = scopeEpoch; costScopeChecked = false;
    clearRunRecovery();
    const recoveryToken = recoveryRead, outcomeEpoch = savedOutcomeEpoch;
    let outcomeToPublish;
    cancelEvidenceSeek();
    $("review-evidence-playback-status").textContent = "";
    captureDraft(); resetCosts(); resetTechnical(); controller?.abort(); controller = new AbortController(); const token = ++generation;
    busy = true; checked = false; updateControls(); if (storageOK) error(""); status("Checking saved state…");
    $("review-run-hold").hidden = true; $("review-run-hold").textContent = "";
    try {
      if (!runID) {
        const data = await request("/api/v3/runs", undefined, controller.signal, true);
        if (token !== generation || epoch !== scopeEpoch || halted) return;
        $("review-runs").replaceChildren(...data.runs.map(item => {
          if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(item.id)) throw new Error("A video link could not be checked.");
          const row = el("li"); row.append(link(`Video ${item.id.slice(0, 8)}`, pin(`/reviews/${item.id}`)), el("span", item.state === "review" ? "Ready for review" : "Not ready for review")); return row;
        }));
        if (!data.runs.length) $("review-runs").append(el("li", "No saved videos in this workspace yet.", "review-empty"));
        checked = true; status("Saved video list checked."); void syncRepair(); void syncLongSilent();
        void syncPrivateNative(token, epoch); void syncNormalization(); return;
      }
      const id = selectedSession || session?.session_id || saved.selected;
      const values = await Promise.all([request(api, undefined, controller.signal, true), request(`${api}/reviews`, undefined, controller.signal, true),
        id ? request(`${api}/review-sessions/${id}`, undefined, controller.signal, true) : Promise.resolve(null)]);
      if (token !== generation || epoch !== scopeEpoch || halted) return;
      const [current, history, view] = values;
      if (current.id !== runID) { stopForScope(); return; }
      checked = true;
      run = current; renderHistory(history); quietJoinControls();
      $("review-technical").hidden = account !== "owner";
      $("review-technical-read").disabled = account !== "owner";
      $("review-run-hold").hidden = run.state !== "hold";
      $("review-run-hold").textContent = run.state === "hold"
        ? (speechHoldCopy(run) || renderResourceHoldCopy(run) || `Video on hold: ${run.public_error || "No run-level reason was recorded. Check the saved steps below."}`) : "";
      $("review-scenes").replaceChildren(...(run.storyboard || []).map(item =>
        el("li", `${item.scene_id} · ${item.id}: ${item.purpose}`)));
      renderSavedSteps(run.nodes);
      $("review-audio").replaceChildren(...(run.timeline?.audio || []).map(item =>
        el("li", `${item.audio_id} · ${item.id}: starts at frame ${item.start_frame}, lasts ${item.duration_frames} frames`)));
      if (view) {
        checkSession(view, id);
        // Reads may show a recorded result, but only exact server-checked replay
        // resolves an ambiguous write. A matching client ID alone is insufficient.
        renderSession(view);
      } else {
        pairs($("review-state"), [["Video", run.state === "review" ? "Ready for review" : "Not ready"], ["Review", "Not started"], ["Production release", "Unavailable here"]]);
        media();
      }
      void syncRunRecovery(current, token, epoch, recoveryToken);
      costScopeChecked = true; void syncRepair();
      status(saved.pending ? "Saved state checked. The unfinished save still needs an explicit retry." : "Saved state checked. Your unfinished notes are retained.");
      outcomeToPublish = savedOutcomeFor(current);
    } catch (failure) {
      if (token !== generation || epoch !== scopeEpoch || halted || failure.name === "AbortError") return;
      if (failure.scopeFailure === true) { stopForScope(); return; }
      unloadMedia(); error(failure.message); status("Saved state could not be checked. Your notes are retained.");
    } finally {
      if (token === generation) {
        busy = false; updateControls(); showScopedReview();
        if (outcomeToPublish !== undefined && outcomeEpoch === savedOutcomeEpoch &&
            checked && !halted && !scopeCheck && !document.hidden && epoch === scopeEpoch &&
            !$("review-scoped-content").hidden) paintSavedOutcome(outcomeToPublish);
      }
    }
  }
  async function sendPending() {
    if (!saved.pending || !checked || scopeCheck || busy || halted || !storageOK) return;
    const epoch = scopeEpoch;
    clearRunRecovery();
    resetCosts();
    cancelEvidenceSeek();
    $("review-evidence-playback-status").textContent = "";
    factualRead?.abort(); factualRead = null;
    factualAction?.abort(); factualAction = null;
    const operation = saved.pending; busy = true; const token = ++generation; controller?.abort(); controller = new AbortController(); updateControls();
    error(""); status("Saving your review record…");
    try {
      const response = await request(operation.path, operation.body, controller.signal, true);
      if (token !== generation || epoch !== scopeEpoch || halted || scopeCheck) return;
      const value = checkSession(response, operation.kind === "start" ? null : operation.session);
      const known = knownFactualRead(session, value);
      const optionalClaimRead = account === "owner" && ((operation.kind === "start" && value.factual_observations_readback === true) ||
        (["evidence", "submit"].includes(operation.kind)
          && (factualReadSession === value.session_id || session?.factual_observations)));
      checked = true;
      saved.pending = null;
      if (operation.kind === "evidence") {
        const d = saved.drafts[value.session_id]; if (d) d.evidence = {};
        $("review-evidence-note").value = ""; $("review-evidence-attest").checked = false;
      }
      persist(); renderSession(value); void syncRepair();
      // Replace only this page's selection after an explicitly requested new session.
      if (operation.kind === "start") { selectedSession = value.session_id; history.replaceState(null, "", reviewLink(value.session_id)); }
      status(operation.kind === "submit" ? "Review saved permanently. Production and factual holds still apply." : "Saved. No viewing or ratings were inferred.");
      if (operation.kind === "submit") $("result-title").focus();
      else if (operation.kind === "start") $("review-evidence-kind").focus();
      else $("review-evidence-kind").focus();
      if (optionalClaimRead) void Promise.resolve().then(() => loadFactualReadback(value, known));
    } catch (failure) {
      if (token !== generation || epoch !== scopeEpoch || halted || scopeCheck || failure.name === "AbortError") return;
      if (failure.scopeFailure === true) { stopForScope(); return; }
      error(failure.message); status("Save not confirmed. The exact request and your notes are retained."); $("pending-title").focus();
    } finally { if (token === generation) { busy = false; updateControls(); } }
  }
  function startMutation(kind, payload) {
    if (!checked || scopeCheck || halted || busy || !storageOK || saved.pending) return;
    captureDraft();
    const body = JSON.stringify({api_version: version, request_id: crypto.randomUUID(), ...payload});
    if (new TextEncoder().encode(body).length > 32768) {
      error("This review has too many linked observations. Keep the most relevant supporting observations for each rating and try again. Your notes are retained."); return;
    }
    saved.pending = {kind, session: session?.session_id || "", path: kind === "start" ? `${api}/review-sessions` : `${api}/review-sessions/${session.session_id}/${kind}`, body};
    if (!persist()) return;
    updateControls(); void sendPending();
  }
  function validateRatings() {
    const rows = [];
    for (const [name, label] of dimensions) {
      if (!session.applicable_dimensions.includes(name)) {
        rows.push({dimension: name, status: "not_applicable", score: null, critical: false, reason: "Not required by the saved video's review criteria.", evidence: []}); continue;
      }
      const field = fields.get(name), state = field.status.value, score = ["pass", "fail"].includes(state) ? Number(field.score.value) : null;
      const critical = state === "fail" && field.critical.checked;
      const evidence = [...field.choices.querySelectorAll("input")].filter(n => n.checked).map(n => n.value);
      function invalid(message, input) { input.focus(); throw new Error(`${label}: ${message}`); }
      if (!["pass", "fail", "inconclusive"].includes(state)) invalid("choose a result.", field.status);
      if (!validText(field.reason.value)) invalid("write a reason of 1–600 visible characters on one line.", field.reason);
      if (state !== "inconclusive" && (!Number.isInteger(score) || score < 1 || score > 5 || !evidence.length)) invalid("choose a score and supporting observations.", field.score);
      if (state === "pass" && score < 4) invalid("a pass requires a score of 4 or 5.", field.score);
      if (state === "fail" && score >= 4 && !critical) invalid("a high score can fail only for an explicit critical defect.", field.critical);
      if (state === "pass") {
        const complete = kind => session.evidence.some(item => evidence.includes(item.id) && item.kind === kind && item.start_frame === 0 && item.end_frame === session.binding.context.frames);
        if ((name === "factual_support" && !session.binding.context.source_map_complete)
            || (name === "caption_accuracy" && !session.binding.caption_evidence_available)) invalid("the required evidence is unavailable. Choose Inconclusive or record a failure.", field.status);
        if (!complete("full_playback")) invalid("select your saved whole-video observation, or choose Inconclusive.", field.status);
        if (["sound_intent", "speech_intelligibility", "audio_visual_fit"].includes(name) && !complete("audio_playback")) invalid("select your saved full sound observation, or choose Inconclusive.", field.status);
        if (name === "caption_accuracy" && !complete("caption_comparison")) invalid("select your saved full caption comparison, or choose Inconclusive.", field.status);
      }
      rows.push({dimension: name, status: state, score, critical, reason: field.reason.value, evidence});
    }
    return rows;
  }
  function closeConfirmation() {
    const wasOpen = $("review-confirm").open;
    if (wasOpen) $("review-confirm").close(); confirmation = null;
    $("review-ratings-attest").checked = false; $("review-confirm-save").disabled = true;
    if (wasOpen && !halted && !scopeCheck) $("review-submit-open").focus();
  }
  $("review-cost-read").addEventListener("click", () => { void readCosts(); });
  $("review-refresh").addEventListener("click", () => { void refresh(); });
  $("review-retry").addEventListener("click", () => { void sendPending(); });
  $("review-start").addEventListener("click", () => { if (!$("review-start").disabled) startMutation("start", {}); });
  $("review-evidence-kind").addEventListener("change", () => { $("review-range").hidden = $("review-evidence-kind").value !== "temporal_segment"; $("review-evidence-attest").checked = false; captureDraft(); });
  $("review-use-time").addEventListener("click", () => {
    if (canEdit()) { $("review-start-time").value = Math.max(0, $("review-video").currentTime || 0).toFixed(1); $("review-evidence-attest").checked = false; captureDraft(); }
  });
  for (const id of ["review-evidence-form", "review-ratings-form"]) {
    $(id).addEventListener("input", () => { if (id === "review-evidence-form") $("review-evidence-attest").checked = false; captureDraft(); });
    $(id).addEventListener("change", captureDraft);
  }
  // The declaration itself must remain checked when the reviewer checks it.
  $("review-evidence-attest").addEventListener("input", event => event.stopPropagation());
  $("review-evidence-form").addEventListener("submit", event => {
    event.preventDefault(); if (!canEdit()) return; error("");
    const kind = $("review-evidence-kind").value, note = $("review-evidence-note").value;
    let start = 0, end = session.binding.context.frames;
    if (kind === "temporal_segment") { start = Math.round(Number($("review-start-time").value) * 30); end = Math.round(Number($("review-end-time").value) * 30); }
    if (!kindLabels[kind] || !validText(note) || !$("review-evidence-attest").checked
        || !Number.isInteger(start) || !Number.isInteger(end) || start < 0 || start >= end || end > session.binding.context.frames
        || (kind === "caption_comparison" && (!session.binding.context.captions || !session.binding.caption_evidence_available))) {
      error("Choose what you checked, a valid time range, a note of 1–600 visible characters on one line, and your personal viewing declaration."); return;
    }
    startMutation("evidence", {kind, start_frame: start, end_frame: end, note, attestation: playbackAttestation});
  });
  $("review-ratings-form").addEventListener("submit", event => {
    event.preventDefault(); if (!canEdit()) return; error("");
    if (claimSavePending()) { error("Check the pending claim link before submitting this review."); return; }
    try {
      confirmation = validateRatings(); captureDraft();
      const counts = {}; for (const row of confirmation) counts[row.status] = (counts[row.status] || 0) + 1;
      $("review-confirm-summary").textContent = `Your results: ${counts.pass || 0} pass, ${counts.fail || 0} fail, ${counts.inconclusive || 0} inconclusive, ${counts.not_applicable || 0} not required. Factual and production holds remain.`;
      $("review-ratings-attest").checked = false; $("review-confirm-save").disabled = true; $("review-confirm").showModal(); $("review-ratings-attest").focus();
    } catch (failure) { error(failure.message); }
  });
  $("review-ratings-attest").addEventListener("change", () => { $("review-confirm-save").disabled = !$("review-ratings-attest").checked; });
  $("review-confirm-cancel").addEventListener("click", closeConfirmation);
  $("review-confirm").addEventListener("cancel", event => { event.preventDefault(); closeConfirmation(); });
  $("review-confirm-save").addEventListener("click", () => {
    if (!canEdit() || claimSavePending() || !confirmation || !$("review-ratings-attest").checked) return;
    const rows = confirmation; closeConfirmation(); startMutation("submit", {dimensions: rows, attestation: ratingAttestation});
  });
  function showScopedReview() {
    const available = checked && !halted && !scopeCheck;
    $("review-scoped-content").hidden = !available;
    $("review-index").hidden = !available || !!runID;
    $("review-detail").hidden = !available || !runID;
    measuredStoryboard?.update();
  }
  function suspendEvidencePlayback() {
    measuredStoryboard?.clear();
    clearRunRecovery();
    cancelEvidenceSeek();
    for (const player of $("review-scoped-content").querySelectorAll("video")) {
      if (!player.paused) player.pause();
    }
    $("review-evidence-playback-status").textContent = "";
    updateEvidenceJumps();
  }
  async function checkActiveScope() {
    if (halted) return;
    scopeCheck?.abort();
    const active = new AbortController();
    scopeCheck = active;
    savedOutcomeEpoch++;
    // The old session GET can still finish before this scope read. Fence it
    // synchronously, including the case where abort is not honored by fetch.
    suspendEvidencePlayback(); closeConfirmation();
    showScopedReview(); updateControls(); narrationControls(); repairButtons();
    try {
      await request("/api/v3/capabilities", undefined, active.signal, true);
    } catch (failure) {
      if (scopeCheck !== active || halted) return;
      if (failure.scopeFailure === true) { stopForScope(); return; }
      // An old canonical response, a pending save or a later successful
      // capability read cannot restore costs. Only a fresh scoped load can.
      scopeEpoch++; costScopeChecked = false; checked = false;
      repair.controller?.abort(); repair.controller = null; repairCapability = null;
      repair.selection = null; repair.proposal = null;
      $("repair-workbench").hidden = true;
      longCapability = null; $("long-silent-workbench").hidden = true;
      clearRepairRehearsal(true); repairButtons();
      clearPrivateNative(); clearNormalization(); clearQuietJoin();
      resetCosts(); resetTechnical(); unloadMedia();
      status("Saved state could not be checked. Your notes are retained.");
      error("The active account and workspace could not be checked. Refresh saved state before continuing.");
    } finally {
      if (scopeCheck === active) {
        scopeCheck = null; showScopedReview(); updateControls(); narrationControls(); repairButtons();
        if (checked && !busy && repair.controller && repair.selection?.status === "selected"
            && !repairRehearsalCapability && !repairRehearsalGate) void verifyRepairRehearsalScope(repair.controller);
        if (checked && !busy && saved.pending) status("Saved state checked. The unfinished save still needs an explicit retry.");
      }
    }
  }
  $("review-video").addEventListener("loadedmetadata", seekWhenReady);
  $("review-video").addEventListener("error", () => {
    if (evidenceSeek && seekIsCurrent(evidenceSeek)) {
      evidenceUnavailable("The saved video could not be loaded. Refresh the review before trying again.");
    }
  });
  window.addEventListener("focus", () => { void checkActiveScope(); });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") void checkActiveScope();
    else { savedOutcomeEpoch++; suspendEvidencePlayback(); }
  });
  window.addEventListener("pagehide", () => { scopeCheck?.abort(); scopeCheck = null; clearRunRecovery(); clearRepairRehearsal(true); clearPrivateNative(); clearNormalization(); clearQuietJoin(); captureDraft(); halted = true; generation++; controller?.abort(); resetCosts(); resetTechnical(); unloadMedia(); showScopedReview(); clearSavedOutcome(); });
  window.addEventListener("pageshow", event => { if (event.persisted) { halted = false; busy = false; void refresh(); } });
  $("review-list-link").href = "/reviews";
  $("review-separate-tab").href = pin(`/reviews/${runID}`);
  $("review-index").hidden = !!runID; $("review-detail").hidden = !runID;
  if (runID) $("review-title").textContent = `Review video ${runID.slice(0, 8)}`;
  void refresh();
})();
