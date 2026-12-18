"""Opt-in owner/synthetic local Render and Verify with no public result."""
from fractions import Fraction
import json

from ..db import Conflict
from .assets import AssetStore
from .caption_alignment import (caption_delivery, compile_pinned_caption_timeline, pinned_webvtt,
                                verify_pinned_caption_report)
from .execution import canonical, digest_json
from .hard_cut_commands import plan_hard_cuts
from .hard_cut_native_mux import _rehearse_native_hard_cut_to_claimed_spool
from .measured_edit import (MAX_DOCUMENT_BYTES, REQUEST_SCHEMA, SCHEMA as EDIT_SCHEMA, MeasuredEdit, _read_verified,
                            legacy_cut_projection, persist_measured_edit, reopen_measured_edit)
from .media_probe import MediaError, ToolRunner
from .private_verify_hold import _attempt, _document, _key, _text
from .private_claimed_revision import CLAIMED_EXPORT_COMPILER, PrivateClaimedRevision
from .private_dissolve_revision import DISSOLVE_COMPILER, PrivateDissolveRevision
from .private_narrated_revision import NARRATED_EXPORT_COMPILER, PrivateNarratedRevision
from .render import _write, offline_handlers
from .timeline import validate_timeline
from .worker import NodeContext

SCHEMA = "cutline.private-claimed-native.v1"
_TABLE = "v3_private_native_claims"
_MAX = 32_768
_DDL = {
    _TABLE: ("table", f"""CREATE TABLE {_TABLE} (
        attempt_id TEXT NOT NULL PRIMARY KEY REFERENCES v3_attempts(id),
        document TEXT NOT NULL CHECK(length(CAST(document AS BLOB)) BETWEEN 1 AND {_MAX}),
        sha256 TEXT NOT NULL CHECK(length(sha256)=64))"""),
}
for _suffix, _verb in (("update", "UPDATE"), ("delete", "DELETE"), ("replace", "INSERT")):
    _name = f"{_TABLE}_no_{_suffix}"
    _guard = f" WHEN EXISTS (SELECT 1 FROM {_TABLE} WHERE attempt_id=NEW.attempt_id OR rowid=NEW.rowid)" if _verb == "INSERT" else ""
    _DDL[_name] = ("trigger", f"CREATE TRIGGER {_name} BEFORE {_verb} ON {_TABLE}{_guard} "
                             "BEGIN SELECT RAISE(ABORT,'Private native evidence is immutable'); END")


def _require(ok):
    if not ok:
        raise Conflict("The private native export does not match its real scoped claim and retained bytes.")


def _layout(cx, *, create=False):
    rows = cx.execute(f"SELECT name,type,tbl_name,{_text('sql', 4096)} AS body FROM main.sqlite_schema "
                      "WHERE name GLOB 'v3_private_native_*' OR tbl_name GLOB 'v3_private_native_*' LIMIT ?",
                      (len(_DDL) + 2,)).fetchall()
    if not rows:
        if not create:
            return False
        for _, sql in _DDL.values():
            cx.execute(sql)
        return True
    expected = {name: (kind, _TABLE, " ".join(sql.split())) for name, (kind, sql) in _DDL.items()}
    expected["sqlite_autoindex_" + _TABLE + "_1"] = ("index", _TABLE, None)
    observed = {row["name"]: (row["type"], row["tbl_name"],
                " ".join(row["body"].split()) if row["body"] is not None else None) for row in rows}
    _require(len(rows) == len(expected) and observed == expected)
    return True


def _load(cx, attempt_id):
    if not _layout(cx):
        return None
    row = cx.execute(f"SELECT {_text('document', _MAX)} AS document, {_text('sha256', 64)} AS sha256 "
                     f"FROM {_TABLE} WHERE attempt_id=?", (attempt_id,)).fetchone()
    if row is None:
        return None
    _require(type(row["document"]) is str)
    try:
        result = json.loads(row["document"])
        _require(type(result) is dict and result["schema_version"] == SCHEMA
                 and result["attempt_id"] == attempt_id and canonical(result) == row["document"]
                 and digest_json(result) == row["sha256"])
        return result
    except (KeyError, ValueError, TypeError, RecursionError):
        raise Conflict("The private native receipt is unavailable.") from None


def _save(cx, document):
    _layout(cx, create=True)
    previous = _load(cx, document["attempt_id"])
    if previous is not None:
        _require(previous == document)
    else:
        raw = canonical(document)
        _require(len(raw.encode("utf-8")) <= _MAX)
        cx.execute(f"INSERT INTO {_TABLE} VALUES(?,?,?)",
                   (document["attempt_id"], raw, digest_json(document)))


def _context(context):
    _require(type(context) is NodeContext and context.run_id == context.claim.run_id
             and context.assets.store is context.store
             and context.store._private_compiler == context.revision.compiler_version
             and type(context.revision) in (PrivateClaimedRevision, PrivateNarratedRevision, PrivateDissolveRevision))
    _key(context.store, context.run_id, context.claim.attempt_id)


def _render_pin(cx, context):
    store, claim = context.store, context.claim
    running = store._current(cx, claim, ("running",))
    run = cx.execute("SELECT id,revision_id,cancel_requested FROM v3_runs WHERE id=?",
                     (claim.run_id,)).fetchone()
    _require(run is not None and not run["cancel_requested"] and not running["cancel_requested"]
             and not cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND kind='plan_reserved' LIMIT 1",
                                (claim.run_id,)).fetchone())
    revision = store._read_revision(cx, claim.run_id)
    rows = store._verified_graph_rows(cx, claim.run_id)
    by_id = {row["node_id"]: row for row in rows}
    graph = {n.asset_id: n for n in revision.nodes}
    node, timeline = graph["_render"], graph["_timeline"]
    asset = context.inputs["_timeline"]
    attempt = _attempt(cx, claim.attempt_id, claim.run_id)
    exact = store._materialize(cx, run, by_id[node.node_id], rows)
    _require(context.revision == revision and
             revision.compiler_version in (CLAIMED_EXPORT_COMPILER, NARRATED_EXPORT_COMPILER, DISSOLVE_COMPILER)
             and context.node == node and node.kind == "render" and claim.state == "running"
             and claim.node_id == node.node_id and attempt is not None and attempt["transport"] == "local"
             and attempt["node_id"] == node.node_id and attempt["state"] == "running"
             and attempt["revision_id"] == revision.revision_id and attempt["request_json"] == canonical(exact)
             and attempt["request_digest"] == digest_json(exact)
             and by_id[timeline.node_id]["state"] == "done"
             and by_id[timeline.node_id]["asset_revision_id"] == asset.revision_id
             and context.assets.get(asset.revision_id) == asset and asset.provenance == "synthetic_offline")
    return {"scope": store.scope.to_dict(), "run_id": claim.run_id, "execution_revision_id": revision.revision_id,
            "execution_sha256": revision.digest, "node_id": node.node_id, "attempt_id": claim.attempt_id,
            "request_sha256": digest_json(exact), "timeline_revision_id": asset.revision_id,
            "timeline_sha256": asset.sha256}


def _project_claimed_edit(edit, *, narrated):
    if not narrated:
        return legacy_cut_projection(edit)
    from .private_narrated_handoff import project_claimed_narrated_edit

    return project_claimed_narrated_edit(edit)


def _edit(context):
    asset = context.inputs["_timeline"]
    timeline = validate_timeline(json.loads(_read_verified(context.assets, asset, limit=262_144)))
    narrated = type(context.revision) is PrivateNarratedRevision
    _require(digest_json(timeline) == asset.sha256)
    if narrated:
        _require(timeline["audio_policy"] == "external_narration"
                 and timeline["caption_status"] == "measured_utterance_windows" and bool(timeline["captions"]))
    else:
        _require(timeline["audio_policy"] == "fully_silent"
                 and timeline["caption_status"] == "not_applicable" and not timeline["captions"])
    tracks = {}
    for kind in ("video", "audio"):
        tracks[kind] = []
        for entry in timeline[kind]:
            placement = {"id": entry["id"], "start_frame": entry["start_frame"],
                         "end_frame": entry["start_frame"] + entry["duration_frames"], "source_id": entry["asset_id"],
                         "repeat_of": None, "purpose": "Exact local worker timeline placement"}
            if kind == "video":
                placement.update(source_in_frame=entry["source_in_frame"], transition={"kind": "cut", "frames": 0})
            else:
                placement["kind"] = entry["kind"]
            tracks[kind].append(placement)
    request = {"schema_version": REQUEST_SCHEMA,
               "duration": dict(context.revision.manifest["duration_policy"]),
               **tracks, "caption_run_id": context.run_id if narrated else None,
               "sources": {key: {"revision_id": value, "sha256": timeline["source_hashes"][key]}
                           for key, value in timeline["source_revisions"].items()}}
    saved, edit = persist_measured_edit(request, asset_store=context.assets)
    edit = reopen_measured_edit(saved.revision_id, edit.digest, asset_store=context.assets)
    _require(_project_claimed_edit(edit, narrated=narrated) == timeline)
    return saved.revision_id, edit, plan_hard_cuts(edit, revision_sizes={p["revision_id"]: context.assets.get(p["revision_id"]).size_bytes
                                                    for p in request["sources"].values()})


def private_claimed_render(context, destination, *, visual_intervals=False):
    _context(context)
    with context.store.tx(False, share_reads=True, timeout=.25) as cx:
        pin = _render_pin(cx, context)
    edit_id, edit, recipe = _edit(context)
    current_narration = None
    if type(context.revision) is PrivateNarratedRevision:
        from .private_narrated_handoff import CurrentNarratedRender, observe_current_narrated_handoff

        current_narration = CurrentNarratedRender(context, observe_current_narrated_handoff(context))
    witnessed = _rehearse_native_hard_cut_to_claimed_spool(edit, asset_store=context.assets,
        expected_recipe_sha256=recipe.sha256, destination=destination, cancelled=context.cancelled,
        current_narration=current_narration, observe_intervals=visual_intervals)
    av, vtt, wave = witnessed.av, witnessed.captions, witnessed.waveform
    media = av.rehearsal
    # Only the actual installed native Render handler, after real verification
    # and copying to this claim's spool, can stage this internal receipt.
    _require(av.markers.status == "classified" and not av.markers.missing_ticks
             and not av.markers.unknown_ticks and not av.markers.wrong_ticks
             and vtt.projected_timeline_sha256 == pin["timeline_sha256"])
    if current_narration is None:
        _require(wave.outcome == "declared_silence_verified" and vtt.coverage == "not_applicable" and vtt.cue_count == 0)
    else:
        expected = current_narration.expected
        source = expected.pin
        _require(wave.outcome == "pinned_waveform_verified" and vtt.coverage == "complete"
                 and (vtt.cue_count, vtt.last_cue_end_ms) == (expected.cue_count, expected.last_cue_end_ms)
                 and (vtt.sha256, vtt.size_bytes) == (source.captions.asset.sha256, source.captions.asset.size_bytes)
                 and (vtt.source_timeline_revision_id, vtt.source_timeline_sha256,
                      vtt.source_caption_report_sha256, vtt.source_execution_sha256) ==
                     (source.timeline.asset.revision_id, source.timeline.asset.sha256,
                      expected.caption_report_sha256, source.execution_sha256)
                 and media.speech_source_sha256 == source.narration.asset.sha256
                 and media.mix_plan_sha256 == expected.mix_plan_sha256)
    proof = {"schema_version": SCHEMA, "stage": "render_pair", **pin,
             "edit_revision_id": edit_id, "edit_sha256": edit.digest,
             "recipe_sha256": recipe.sha256, "render_profile": recipe.profile,
             "mix_plan_sha256": media.mix_plan_sha256,
             "source_assets": [{"revision_id": slot.revision_id, "sha256": slot.sha256,
                                "size_bytes": slot.size_bytes} for slot in recipe.inputs],
             "candidate_sha256": media.candidate.sha256,
             "candidate_bytes": media.candidate.size_bytes, "vtt_sha256": vtt.sha256, "vtt_bytes": vtt.size_bytes,
             "waveform": wave.outcome, "reference_pcm_sha256": wave.reference_pcm_sha256,
             "decoded_pcm_sha256": wave.decoded_pcm_sha256, "decoded_samples": wave.decoded_samples_per_channel,
             "audio_clock": {"codec": av.audio.audio_codec, "rate": av.audio.audio_rate,
                             "channels": av.audio.audio_channels, "first_sample": av.audio.audio_first_sample,
                             "clock": av.audio.audio_clock, "peak": av.audio.decoded_peak},
             "caption_clock": {"coverage": vtt.coverage, "cue_count": vtt.cue_count,
                               "last_cue_end_ms": vtt.last_cue_end_ms},
             "video_frames": media.video_frames, "video_end_ticks": media.exclusive_video_end_ticks,
             "cut_markers": [[m.presentation_tick, m.slot_ordinal] for m in av.markers.samples]}
    if visual_intervals:
        from .hard_cut_native_intervals import valid_private_visual_interval_record

        _require(witnessed.visual_intervals is not None)
        interval_data = witnessed.visual_intervals.to_dict()
        _require(valid_private_visual_interval_record(interval_data, media.video_frames))
        proof["visual_intervals"] = interval_data
    if current_narration is not None:
        current_narration.read()
        proof["narration_handoff"] = current_narration.expected.receipt_pins()
    with context.store.tx(share_reads=True, timeout=.25) as cx:
        _require(_render_pin(cx, context) == pin)
        if current_narration is not None:
            from .private_narrated_handoff import _snapshot

            # Constrain the final staging write to the same active graph and
            # predecessor set. Byte hashing was done just before this writer.
            _require(_snapshot(context, cx=cx) == current_narration.expected.pin)
        _save(cx, proof)
    # Normal Worker.ingest and complete establish the actual immutable MP4
    # asset revision for this producer after this hook returns.
    duration = Fraction(media.video_frames, 30)
    return {"width": 720, "height": 1280, "fps_num": 30, "fps_den": 1, "frame_count": media.video_frames,
            "duration_num": duration.numerator, "duration_den": duration.denominator,
            "native_pair_receipt_sha256": digest_json(proof)}


def _paired_document(store, cx, run_id, verify_attempt_id, *, claim=None, context=None, assets=None):
    if store._private_compiler == DISSOLVE_COMPILER:
        from .private_dissolve_export import dissolve_paired_document

        return dissolve_paired_document(store, cx, run_id, verify_attempt_id, claim=claim, context=context, assets=assets)
    # This existing inspection loads the real graph and local producer rows
    # and rechecks the actual retained MP4, timeline and canonical VTT bytes.
    revision = store._read_revision(cx, run_id)
    _require(store._private_compiler == revision.compiler_version
             and type(revision) in (PrivateClaimedRevision, PrivateNarratedRevision))
    narrated = type(revision) is PrivateNarratedRevision
    assets = AssetStore(store) if assets is None else assets
    _require(isinstance(assets, AssetStore) and assets.store is store)
    prior = _document(store, cx, run_id, verify_attempt_id, claim=claim, context=context, assets=assets)
    render, timeline, captions = (prior["assets"][name] for name in ("_render", "_timeline", "_captions"))
    original = _load(cx, render["producer_attempt_id"])
    if original is None:
        raise MediaError("NATIVE_ATTEMPT_EVIDENCE_UNAVAILABLE", "The retained Render has no matching private native pair.")
    asset = assets.get(render["asset_revision_id"])
    expected = {"stage": "render_pair", "scope": prior["scope"], "run_id": run_id,
                "execution_revision_id": prior["execution_revision_id"], "execution_sha256": prior["execution_sha256"],
                "node_id": asset.producer_node_id, "attempt_id": render["producer_attempt_id"],
                "request_sha256": render["producer_request_sha256"], "timeline_revision_id": timeline["asset_revision_id"],
                "timeline_sha256": timeline["sha256"], "candidate_sha256": render["sha256"],
                "candidate_bytes": render["size_bytes"], "vtt_sha256": captions["sha256"], "vtt_bytes": captions["size_bytes"]}
    _require(all(original.get(name) == value for name, value in expected.items())
             and asset.metadata.get("native_pair_receipt_sha256") == digest_json(original)
             and original.get("waveform") == ("pinned_waveform_verified" if narrated else "declared_silence_verified"))
    if narrated:
        from .private_narrated_handoff import completed_narrated_handoff

        actual = completed_narrated_handoff(cx, store, run_id, render["producer_attempt_id"], assets=assets)
        _require(actual.receipt_pins() == original.get("narration_handoff"))
    # Render already rebuilt/re-probed this exact edit. Reopen sealed edit
    # and sources by bytes here, avoiding child work under Verify's DB lock.
    try:
        saved_edit = assets.get(original["edit_revision_id"])
        digest = original["edit_sha256"]
        _require(saved_edit.sha256 == digest and saved_edit.kind == "json"
                 and saved_edit.asset_id == "_measured_edit" and saved_edit.provenance == "derived_offline"
                 and saved_edit.metadata == {"schema_version": EDIT_SCHEMA, "timeline_digest": digest})
        raw = _read_verified(assets, saved_edit, limit=MAX_DOCUMENT_BYTES)
        data = json.loads(raw)
        _require(data["schema_version"] == EDIT_SCHEMA and canonical(data).encode("utf-8") == raw)
        edit = MeasuredEdit(raw.decode("utf-8"), digest)
        projected = _project_claimed_edit(edit, narrated=narrated)
        expected_timeline = validate_timeline(json.loads(
            _read_verified(assets, assets.get(timeline["asset_revision_id"]), limit=262_144)))
        _require(projected == expected_timeline)
        sizes = {}
        for logical, rev in projected["source_revisions"].items():
            source = assets.get(rev)
            _require(source.sha256 == projected["source_hashes"][logical])
            assets.path(source, verify=True)
            sizes[rev] = source.size_bytes
        recipe = plan_hard_cuts(edit, revision_sizes=sizes)
        _require(recipe.sha256 == original["recipe_sha256"] and recipe.profile == original["render_profile"]
                 and original["source_assets"] == [{"revision_id": slot.revision_id, "sha256": slot.sha256,
                    "size_bytes": slot.size_bytes} for slot in recipe.inputs])
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        raise Conflict("The private measured edit, render recipe or retained input changed.") from None
    prior.pop("reason")
    success = {**prior, "schema_version": SCHEMA, "stage": "verified_pair", "attempt_id": verify_attempt_id,
            "status": "private_verified", "native_same_attempt_verified": True, "publication_authorized": False,
            "technical_verdict": "pass", "technical_scope": ("fixed_synthetic_narrated_native_profile" if narrated
                                                            else "fixed_synthetic_silent_native_profile"),
            "creative_verdict": "not_assessed",
            "measurements": {key: original[key] for key in ("source_assets", "render_profile", "mix_plan_sha256",
                "reference_pcm_sha256", "decoded_pcm_sha256", "decoded_samples", "audio_clock", "caption_clock",
                "waveform", "video_frames", "video_end_ticks", "cut_markers")},
            "edit_revision_id": original["edit_revision_id"], "edit_sha256": original["edit_sha256"],
            "render_receipt_sha256": digest_json(original), "render_recipe_sha256": original["recipe_sha256"]}
    if "visual_intervals" in original:
        from .hard_cut_native_intervals import valid_private_visual_interval_record

        intervals = original["visual_intervals"]
        _require(valid_private_visual_interval_record(intervals, original["video_frames"]))
        success["measurements"]["visual_intervals"] = intervals
    if narrated:
        success["narration_handoff"] = original["narration_handoff"]
    return success


def private_claimed_verify(context, destination):
    _context(context)
    claim, store = context.claim, context.store
    with store.tx(False, share_reads=True, timeout=.25) as cx:
        document = _paired_document(store, cx, claim.run_id, claim.attempt_id, claim=claim, context=context)
    _write(destination, canonical(document).encode("utf-8"))
    with store.tx(share_reads=True, timeout=.25) as cx:
        _require(document == _paired_document(store, cx, claim.run_id, claim.attempt_id,
                                              claim=claim, context=context))
        _save(cx, document)
    # The real Worker completes Verify under the same claim only after the
    # exact evidence bytes are ingested. A staged proof alone is never success.
    return {"schema_version": SCHEMA, "private_native_receipt_sha256": digest_json(document)}


def _check_retained_verification(cx, assets, asset, attempt_id, node_id, document):
    owner = cx.execute("SELECT producer_attempt_id FROM v3_assets WHERE revision_id=?",
                       (asset.revision_id,)).fetchone()
    digest = digest_json(document)
    try:
        _require(owner is not None and owner[0] == attempt_id
                 and asset.producer_node_id == node_id and asset.asset_id == "_verification"
                 and asset.kind == "json" and asset.provenance == "synthetic_offline"
                 and asset.metadata == {"schema_version": SCHEMA, "private_native_receipt_sha256": digest}
                 and asset.sha256 == digest
                 and _read_verified(assets, asset, limit=_MAX) == canonical(document).encode("utf-8"))
    except OSError:
        raise Conflict("The retained private Verify output changed.") from None


def _require_narrated_render_output(cx, claim, asset):
    evidence = _load(cx, claim.attempt_id)
    recorded = cx.execute(
        "SELECT a.producer_attempt_id,t.state,t.transport,t.claim_token,r.cancel_requested "
        "FROM v3_assets a JOIN v3_attempts t ON t.id=a.producer_attempt_id "
        "JOIN v3_runs r ON r.id=t.run_id "
        "WHERE a.revision_id=? AND t.run_id=? AND t.node_id=? AND t.revision_id=? AND t.request_digest=?",
        (asset.revision_id, claim.run_id, claim.node_id, claim.revision_id, claim.request_digest)).fetchone()
    _require(claim.state == "running" and recorded is not None
             and tuple(recorded) == (claim.attempt_id, "running", "local", claim.token, 0)
             and evidence is not None and evidence.get("stage") == "render_pair"
             and evidence.get("run_id") == claim.run_id and evidence.get("node_id") == claim.node_id
             and evidence.get("attempt_id") == claim.attempt_id and evidence.get("request_sha256") == claim.request_digest
             and evidence.get("execution_revision_id") == claim.revision_id
             and evidence.get("narration_handoff", {}).get("render_attempt_id") == claim.attempt_id
             and evidence.get("waveform") == "pinned_waveform_verified" and asset.asset_id == "_render"
             and asset.metadata.get("native_pair_receipt_sha256") == digest_json(evidence)
             and (asset.sha256, asset.size_bytes) == (evidence.get("candidate_sha256"), evidence.get("candidate_bytes")))


def _require_verified_output(store, cx, claim, assets, asset):
    staged = _load(cx, claim.attempt_id)
    _require(claim.state == "running" and staged is not None and
             staged == _paired_document(store, cx, claim.run_id, claim.attempt_id))
    _check_retained_verification(cx, assets, asset, claim.attempt_id, claim.node_id, staged)


def reopen_completed_private_export_snapshot(store, cx, run_id, attempt_id, *, assets=None):
    """Reopen under the caller's exact shared scoped transaction, not a later DB snapshot."""
    _key(store, run_id, attempt_id)
    snapshot = store._shared_read_snapshot.get()
    _require(snapshot is not None and snapshot[0] is cx
             and store._private_compiler in (CLAIMED_EXPORT_COMPILER, NARRATED_EXPORT_COMPILER, DISSOLVE_COMPILER))
    saved = _load(cx, attempt_id)
    if saved is None or saved.get("stage") != "verified_pair":
        return None
    # The exact original Verify and its same-attempt evidence must really
    # have completed. A crash/exception after staging cannot reopen success.
    attempt = _attempt(cx, attempt_id, run_id)
    _require(attempt is not None and saved["run_id"] == run_id)
    if attempt["state"] != "completed":
        return None
    node = cx.execute("SELECT state,asset_revision_id FROM v3_nodes WHERE run_id=? AND node_id=?",
                      (run_id, attempt["node_id"])).fetchone()
    run = cx.execute("SELECT state,cancel_requested FROM v3_runs WHERE id=?", (run_id,)).fetchone()
    assets = AssetStore(store) if assets is None else assets
    _require(isinstance(assets, AssetStore) and assets.store is store)
    _require(node is not None and node["state"] == "done" and node["asset_revision_id"]
             and attempt["asset_revision_id"] == node["asset_revision_id"]
             and run is not None and run["state"] == "review" and not run["cancel_requested"]
             and saved == _paired_document(store, cx, run_id, attempt_id, assets=assets))
    _check_retained_verification(cx, assets, assets.get(node["asset_revision_id"]),
                                 attempt_id, attempt["node_id"], saved)
    return saved



def reopen_private_claimed_export(store, run_id, attempt_id):
    _key(store, run_id, attempt_id)
    with store.tx(False, share_reads=True, timeout=.25) as cx:
        return reopen_completed_private_export_snapshot(store, cx, run_id, attempt_id)

def _timeline(context, destination):
    _context(context)
    compiled, evidence = compile_pinned_caption_timeline(context.revision, assets=context.inputs,
        asset_store=context.assets, runner=ToolRunner(cancelled=context.cancelled))
    _write(destination, canonical(compiled.to_dict()).encode("utf-8"))
    return {"schema_version": "cutline.timeline.v1", "timeline_digest": compiled.digest,
            "pinned_caption_evidence": evidence}


def _captions(context, destination):
    _context(context)
    source = context.inputs["_timeline"]
    timeline = validate_timeline(json.loads(_read_verified(context.assets, source, limit=262_144)))
    evidence = verify_pinned_caption_report(timeline, source.metadata.get("pinned_caption_evidence"), context.revision)
    sidecar = pinned_webvtt(timeline).encode("utf-8")
    _write(destination, sidecar)
    return {"schema_version": "cutline.captions.v1", "format": "webvtt",
            "status": timeline["caption_status"], "precision": "utterance_window",
            "caption_delivery": caption_delivery(timeline, evidence, sidecar)}


def _private_interval_render(enabled):
    if type(enabled) is not bool:
        raise ValueError("The private visual interval mode requires an explicit Boolean.")
    if not enabled:
        return private_claimed_render

    def render(context, destination):
        return private_claimed_render(context, destination, visual_intervals=True)
    return render


def private_claimed_export_handlers(*, visual_intervals=False):
    """Explicit trusted fixture registry. No server or default caller installs it."""
    handlers = offline_handlers()
    handlers.update(timeline=_timeline, render=_private_interval_render(visual_intervals), captions=_captions,
                    verify=private_claimed_verify)
    return handlers


def private_narrated_native_handlers(*, visual_intervals=False):
    """Exact owner-only native profile; no normal caller enables this registry."""
    from .private_narrated_handoff import private_narrated_handoff_handlers

    handlers = private_narrated_handoff_handlers()
    handlers.update(render=_private_interval_render(visual_intervals), verify=private_claimed_verify)
    return handlers
