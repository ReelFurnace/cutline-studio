"""Actual local gain Render and independent Verify under two private claims."""
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import json

from ..db import Conflict
from .execution import canonical, digest_json
from .hard_cut_final_audio_clock import observe_private_decoded_audio_clock
from .hard_cut_native_audio_observer import _audio_probe_args, _read_pcm
from .hard_cut_native_gain_evidence import observe_private_narration_gain
from .hard_cut_native_normalize import _check, _live, _sealed_bytes
from .media_probe import DEFAULT_LIMITS, ToolRunner, disk_preflight
from .measured_edit import _read_verified
from .private_gain_execution_revision import (GAIN_EXEC_COMPILER, NORMALIZATION_COMPILER,
    PrivateGainExecutionRevision, PrivateNormalizationRevision, compile_private_gain_render_revision,
    compile_private_normalization_revision, parked_asset_reader, require_parked_gain_bytes,
    require_parked_gain_predecessor)
from .private_gain_vault import existing_private_gain_assets, existing_private_gain_directory
from .private_gain_media import (_CANDIDATE, _MOV, _MP4_LIMIT, _PARENT, _PCM, _native_video_frames,
    _prepare_pcm, _read_bound, _same_native_stream_profile, open_verified_private_gain_media)
from .worker import NodeContext


_RENDER = "gain_render_staged"
_VERIFY = "gain_verify_staged"
_SUCCESS = "gain_technical_completed"
_SCHEMA = "cutline.private-gain-verification.v1"
_NORMALIZATION_SCHEMA = "cutline.private-normalization-verification.v1"


def _normalization(revision):
    return type(revision) is PrivateNormalizationRevision and revision.compiler_version == NORMALIZATION_COMPILER


def _schema(revision):
    return _NORMALIZATION_SCHEMA if _normalization(revision) else _SCHEMA


def _compiled_child(revision, store):
    compile_child = compile_private_normalization_revision if _normalization(revision) else compile_private_gain_render_revision
    return compile_child(revision.manifest["parked_run_id"], execution_store=store)


def _verified_measurements(doc, revision):
    m = doc["measurements"]
    if _normalization(revision):
        return m["outcome"] == "normalization_verified" and m["waveform"]["outcome"] in (
            "gain_verified", "pinned_waveform_verified")
    return m["gain"]["outcome"] == "gain_verified"
_MAX = 16_384


def _require(value):
    if not value:
        raise Conflict("The exact private gain worker claim or evidence changed.")


def _active(store, cx, claim, revision):
    _require((type(revision) is PrivateGainExecutionRevision or _normalization(revision))
             and store._owns_private_gain_tick(revision.compiler_version)
             and store._read_revision(cx, claim.run_id) == revision)
    active = store._current(cx, claim, ("running",))
    run = cx.execute("SELECT id,revision_id,state,cancel_requested FROM v3_runs WHERE id=?", (claim.run_id,)).fetchone()
    attempt = cx.execute("SELECT transport,receipt,request_json FROM v3_attempts WHERE id=?", (claim.attempt_id,)).fetchone()
    rows = store._verified_graph_rows(cx, claim.run_id)
    row = next((r for r in rows if r["node_id"] == claim.node_id), None)
    _require(claim.state == "running" and active["cancel_requested"] == 0 and run["state"] == "running"
             and row is not None and attempt is not None and attempt["transport"] == "local" and attempt["receipt"] is None
             and not cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND kind IN "
                                "('plan_reserved','fixture_dispatch','accepted') LIMIT 1", (claim.run_id,)).fetchone())
    material = store._materialize(cx, run, row, rows)
    _require(attempt["request_json"] == canonical(material) and claim.request_digest == digest_json(material))
    return require_parked_gain_predecessor(cx, store.root, revision)


def _context(context, destination, kind):
    from .private_gain_worker import _PrivateGainWorkerAssets

    _require(type(context) is NodeContext and context.run_id == context.claim.run_id
             and type(context.assets) is _PrivateGainWorkerAssets
             and context.assets.store is context.store and context.node.kind == kind
             and any(node == context.node and node.node_id == context.claim.node_id for node in context.revision.nodes)
             and isinstance(destination, Path) and destination.name == "output" + context.node.extension
             and destination.parent.name.startswith("node-") and destination.parent.resolve() == destination.parent
             and destination.parent.parent == existing_private_gain_directory(context.store.root, "work"))
    with context.store.tx(False) as cx:
        return _active(context.store, cx, context.claim, context.revision)


def _stage(store, cx, claim, revision, kind, details):
    parked = _active(store, cx, claim, revision)
    _require(details["parked_sha256"] == parked.digest)
    doc = {"schema_version": _schema(revision), "scope": store.scope.to_dict(),
           "run_id": claim.run_id, "execution_sha256": revision.digest,
           "attempt_id": claim.attempt_id, "request_sha256": claim.request_digest, **details}
    raw = canonical(doc)
    _require(len(raw.encode("utf-8")) < _MAX and not cx.execute(
        "SELECT 1 FROM v3_events WHERE run_id=? AND node_id=? AND kind=? LIMIT 1",
        (claim.run_id, claim.node_id, kind)).fetchone())
    store._event(cx, claim.run_id, kind, raw, claim.node_id)
    return doc


def _event_doc(cx, run_id, node_id, kind):
    rows = cx.execute("SELECT detail FROM v3_events WHERE run_id=? AND node_id=? AND kind=? LIMIT 2",
                      (run_id, node_id, kind)).fetchall()
    _require(len(rows) == 1 and type(rows[0][0]) is str and 0 < len(rows[0][0].encode("utf-8")) < _MAX)
    raw = rows[0][0]
    try:
        doc = json.loads(raw)
        _require(type(doc) is dict and canonical(doc) == raw)
        return doc
    except (TypeError, ValueError, RecursionError):
        raise Conflict("The exact immutable private gain evidence is unavailable.") from None


def _asset_pin(asset):
    return {"asset_revision_id": asset.revision_id, "sha256": asset.sha256, "size_bytes": asset.size_bytes}


def _producer(cx, run_id, node_id):
    rows = cx.execute("SELECT t.id AS attempt_id,t.request_digest,t.asset_revision_id,a.sha256,a.size_bytes "
        "FROM v3_attempts t JOIN v3_nodes n ON n.run_id=t.run_id AND n.node_id=t.node_id "
        "JOIN v3_assets a ON a.revision_id=t.asset_revision_id "
        "JOIN v3_runs r ON r.id=t.run_id WHERE t.run_id=? AND t.node_id=? AND t.state='completed' "
        "AND t.transport='local' AND t.receipt IS NULL AND t.revision_id=r.revision_id AND n.state='done' "
        "AND n.asset_revision_id=t.asset_revision_id AND a.producer_attempt_id=t.id AND a.producer_node_id=n.node_id LIMIT 2",
        (run_id, node_id)).fetchall()
    _require(len(rows) == 1)
    return dict(rows[0])


def _render_evidence(cx, store, rid, revision, render_asset=None):
    render = revision.nodes[0]
    producer = _producer(cx, rid, render.node_id)
    staged = _event_doc(cx, rid, render.node_id, _RENDER)
    _require(staged["schema_version"] == _schema(revision)
             and (staged["scope"], staged["run_id"], staged["execution_sha256"], staged["attempt_id"],
              staged["request_sha256"], staged["candidate_sha256"], staged["candidate_bytes"]) ==
             (store.scope.to_dict(), rid, revision.digest, producer["attempt_id"], producer["request_digest"],
              producer["sha256"], producer["size_bytes"]))
    if render_asset is not None:
        _require(all(producer[key] == value for key, value in _asset_pin(render_asset).items()))
    return producer, staged


def _fresh_verification(assets, parked, parent, child_assets, render_asset, cancelled):
    """Rebuild references and independently decode the COMMITTED Render MP4."""
    m = parked.manifest
    frames = m["duration_frames"]
    samples, cap = frames * 1600, (frames * 1600 + 1024) * 4
    runner = ToolRunner(cancelled=cancelled)
    root = existing_private_gain_directory(assets.store.root, "work")
    disk_preflight(root, required_bytes=render_asset.size_bytes + parent.size_bytes + cap + 36 * 1024 ** 2,
                   limits=DEFAULT_LIMITS)
    with TemporaryDirectory(prefix="gain-independent-verify-", dir=root) as name:
        cwd = Path(name)
        for asset, reader, alias in ((parent, assets, _PARENT), (render_asset, child_assets, _CANDIDATE)):
            actual = _sealed_bytes(reader.path(asset, verify=True), _MP4_LIMIT, runner, copy_to=cwd / alias)
            _check((actual.sha256, actual.size_bytes) == (asset.sha256, asset.size_bytes),
                   "FINAL_GAIN_BINDING", "The committed native media bytes changed.")
            _same_native_stream_profile(runner, cwd, alias, frames, samples)
        frame_sha = _native_video_frames(runner, cwd, _PARENT, frames)
        _check(frame_sha == _native_video_frames(runner, cwd, _CANDIDATE, frames),
               "FINAL_GAIN_VIDEO", "Committed gain changed the exact previous decoded visual sequence.")
        original, adjusted = _prepare_pcm(cwd, assets, parked, runner)
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-xerror", "-err_detect", "explode",
            "-threads", "1", *_MOV, "-i", _CANDIDATE, "-map", "0:a:0", "-vn",
            "-c:a", "pcm_s16le", "-f", "s16le", _PCM], cwd=cwd, timeout=45, file_limit=cap)
        raw = _sealed_bytes(cwd / _PCM, cap, runner, seal_private_source=True)
        pcm = _read_pcm(cwd / _PCM, raw.size_bytes, runner)
        probe = runner.run("ffprobe", _audio_probe_args(_CANDIDATE, 1), cwd=cwd, timeout=45)
        clock = observe_private_decoded_audio_clock(probe, pcm, sealed_pcm=raw,
            probe_limit_bytes=DEFAULT_LIMITS.max_tool_output_bytes, pcm_limit_bytes=cap)
        facts = observe_private_narration_gain(original, adjusted, pcm, audio_clock=clock,
            expected_original_pcm_sha256=m["original_pcm_sha256"], live=lambda: _live(runner))
        _check(facts.outcome == "gain_verified", "FINAL_GAIN_UNVERIFIED",
               "The committed candidate does not contain the exact verified gain.")
        for asset, alias in ((parent, _PARENT), (render_asset, _CANDIDATE)):
            seal = _sealed_bytes(cwd / alias, _MP4_LIMIT, runner)
            _check((seal.sha256, seal.size_bytes) == (asset.sha256, asset.size_bytes),
                   "FINAL_GAIN_BINDING", "The same committed native observation bytes changed.")
        _check(_sealed_bytes(cwd / _PCM, cap, runner) == raw, "FINAL_GAIN_BINDING",
               "The same decoded native observation bytes changed.")
        return {"video_frame_sequence_sha256": frame_sha, "video_frames": frames, "program_samples": samples,
                "decoded_samples": clock.audio_samples, "gain": asdict(facts)}


def _render(context, destination):
    parked = _context(context, destination, "render")
    r = context.revision
    assets = parked_asset_reader(context.store, r.compiler_version)
    if _normalization(r):
        from .private_normalization_media import render_private_normalization

        if _compiled_child(r, context.store) != r:
            raise Conflict("The exact normalization execution source changed.")
        m = parked.manifest
        captions = _read_bound(assets, m, "_captions")
        assets.path(captions, verify=True)
        stat, measured = render_private_normalization(assets, parked, _read_bound(assets, m, "_parent_render"),
                                                       destination, context.cancelled)
        assets.path(captions, verify=True)
        if _compiled_child(r, context.store) != r:
            raise Conflict("The exact normalization execution source changed.")
        details = {"parked_sha256": parked.digest, "parent_receipt_sha256": m["parent"]["receipt_sha256"],
                   "candidate_sha256": stat.sha256, "candidate_bytes": stat.size_bytes,
                   "caption_revision_id": captions.revision_id, "caption_sha256": captions.sha256,
                   "normalization": measured}
        frames = m["duration_frames"]
    else:
        with open_verified_private_gain_media(asset_store=assets, run_id=r.manifest["parked_run_id"],
                                              cancelled=context.cancelled) as observation:
            _require(observation.execution_sha256 == parked.digest)
            runner = ToolRunner(cancelled=context.cancelled)
            stat = _sealed_bytes(observation.candidate, _MP4_LIMIT, runner, copy_to=destination)
            _require(stat == observation.candidate_seal)
            details = {"parked_sha256": parked.digest, "parent_receipt_sha256": observation.parent_receipt_sha256,
                       "candidate_sha256": stat.sha256, "candidate_bytes": stat.size_bytes,
                       "video_frame_sequence_sha256": observation.video_frame_sequence_sha256,
                       "caption_revision_id": observation.caption_revision_id, "caption_sha256": observation.caption_sha256,
                       "adjusted_pcm_sha256": observation.facts.adjusted_pcm_sha256}
            frames = observation.video_frames
    with context.store.tx() as cx:
        stage = _stage(context.store, cx, context.claim, r, _RENDER, details)
    duration = Fraction(frames, 30)
    return {"width": 720, "height": 1280, "fps_num": 30, "fps_den": 1, "frame_count": frames,
            "duration_num": duration.numerator, "duration_den": duration.denominator,
            "gain_render_stage_sha256": digest_json(stage)}


def _verify(context, destination):
    parked = _context(context, destination, "verify")
    r, store = context.revision, context.store
    actual = context.inputs["_render"]
    with store.tx(False) as cx:
        _active(store, cx, context.claim, r)
        producer, stage = _render_evidence(cx, store, context.run_id, r, actual)
    assets = parked_asset_reader(store, r.compiler_version)
    if _compiled_child(r, store) != r:
        raise Conflict("The exact gain execution source changed.")
    manifest = parked.manifest
    if _normalization(r):
        from .private_normalization_media import verify_private_normalization
        fresh_verification = verify_private_normalization
    else:
        fresh_verification = _fresh_verification
    measured = fresh_verification(assets, parked, _read_bound(assets, manifest, "_parent_render"),
                                  context.assets, actual, context.cancelled)
    captions = _read_bound(assets, manifest, "_captions")
    assets.path(captions, verify=True)
    if _compiled_child(r, store) != r:
        raise Conflict("The exact gain execution source changed.")
    if _normalization(r):
        _require(canonical(stage["normalization"]) == canonical(measured["normalization"]))
    else:
        _require((stage["video_frame_sequence_sha256"], stage["adjusted_pcm_sha256"]) ==
                 (measured["video_frame_sequence_sha256"], measured["gain"]["adjusted_pcm_sha256"]))
    _require((stage["caption_revision_id"], stage["caption_sha256"]) ==
             (captions.revision_id, captions.sha256))
    details = {"parked_sha256": parked.digest, "parent_receipt_sha256": manifest["parent"]["receipt_sha256"],
               "render": producer, "render_stage_sha256": digest_json(stage), "caption": _asset_pin(captions),
               "measurements": measured, "creative_verdict": "not_assessed", "publication_authorized": False}
    with store.tx() as cx:
        _require(_render_evidence(cx, store, context.run_id, r, actual) == (producer, stage))
        staged = _stage(store, cx, context.claim, r, _VERIFY, details)
    with destination.open("xb") as artifact:
        artifact.write(canonical(staged).encode("utf-8"))
    return {"schema_version": _schema(r), "gain_verify_stage_sha256": digest_json(staged)}


def private_gain_execution_handlers():
    return {"render": _render, "verify": _verify}


def gain_completion_preflight(store, claim, revision, assets):
    """Recheck retained bytes before entering the short terminal writer."""
    if _compiled_child(revision, store) != revision:
        raise Conflict("The exact gain execution source changed.")
    with store.tx(False) as cx:
        _active(store, cx, claim, revision)
        if claim.node_id == revision.nodes[0].node_id:
            return
        render, _ = _render_evidence(cx, store, claim.run_id, revision)
    assets.path(assets.get(render["asset_revision_id"]), verify=True)


def _require_terminal_candidate_bytes(assets, media):
    # The terminal writer must check bytes, not just an earlier preflight
    # or the asset row. AssetStore streams a bounded O_NOFOLLOW read of the
    # canonical retained path; no decoder or subprocess runs in this writer.
    _require(media.asset_id == "_render" and media.kind == "video" and media.provenance == "synthetic_offline"
             and type(media.size_bytes) is int and 0 < media.size_bytes <= _MP4_LIMIT)
    assets.path(media, verify=True)


def require_gain_completion(store, cx, claim, revision, assets, asset):
    """Final current-claim/producer/unchanged-predecessor checks in Store.complete."""
    parked = _active(store, cx, claim, revision)
    require_parked_gain_bytes(assets, parked)
    actual_producer = cx.execute("SELECT producer_attempt_id FROM v3_assets WHERE revision_id=?",
                                 (asset.revision_id,)).fetchone()
    _require(actual_producer is not None and actual_producer[0] == claim.attempt_id)
    render_done = claim.node_id == revision.nodes[0].node_id
    staged = _event_doc(cx, claim.run_id, claim.node_id, _RENDER if render_done else _VERIFY)
    _require(staged["schema_version"] == _schema(revision)
             and (staged["scope"], staged["run_id"], staged["execution_sha256"], staged["attempt_id"],
              staged["request_sha256"], staged["parked_sha256"], staged["parent_receipt_sha256"]) ==
             (store.scope.to_dict(), claim.run_id, revision.digest, claim.attempt_id, claim.request_digest,
              parked.digest, parked.manifest["parent"]["receipt_sha256"]))
    if render_done:
        _require((staged["candidate_sha256"], staged["candidate_bytes"], digest_json(staged)) ==
                 (asset.sha256, asset.size_bytes, asset.metadata["gain_render_stage_sha256"]))
        _require_terminal_candidate_bytes(assets, asset)
        return
    producer, render = _render_evidence(cx, store, claim.run_id, revision)
    media = assets.get(producer["asset_revision_id"])
    _require(staged["render"] == producer and staged["render_stage_sha256"] == digest_json(render)
             and _verified_measurements(staged, revision)
             and staged["publication_authorized"] is False and staged["creative_verdict"] == "not_assessed"
             and staged["caption"] == {"asset_revision_id": parked.manifest["inputs"]["_captions"]["revision_id"],
                                      "sha256": parked.manifest["inputs"]["_captions"]["sha256"],
                                      "size_bytes": parked.manifest["inputs"]["_captions"]["size_bytes"]}
             and asset.metadata["gain_verify_stage_sha256"] == digest_json(staged)
             and _read_verified(assets, asset, limit=_MAX) == canonical(staged).encode("utf-8"))
    _require(all(producer[key] == value for key, value in _asset_pin(media).items()))
    _require_terminal_candidate_bytes(assets, media)
    # This append and normal Verify attempt/node completion either commit
    # together or all roll back. No pre-ingest/staged event counts as success.
    store._event(cx, claim.run_id, _SUCCESS, canonical({"verification": _asset_pin(asset),
                 "verify_attempt_id": claim.attempt_id, "basis_sha256": digest_json(staged)}), claim.node_id)


def reopen_private_gain_execution(store, run_id):
    """Read-only historical fixed gain evidence."""
    return _reopen_private_execution(store, run_id, GAIN_EXEC_COMPILER)


def reopen_private_normalization_execution(store, run_id):
    """Read-only separate measured normalization evidence."""
    return _reopen_private_execution(store, run_id, NORMALIZATION_COMPILER)


def _reopen_private_execution(store, run_id, expected_compiler):
    """Read-only exact completed evidence, never a normal Review/export route."""
    from .store import V3Store

    _require(type(store) is V3Store and store._private_compiler == expected_compiler)
    compiled = store.load_revision(run_id)
    _require(compiled.compiler_version == expected_compiler and _compiled_child(compiled, store) == compiled)
    assets = existing_private_gain_assets(store)
    with store.tx(False, share_reads=True) as cx:
        active = store._read_revision(cx, run_id)
        _require(active == compiled)
        parked = require_parked_gain_predecessor(cx, store.root, active)
        require_parked_gain_bytes(assets, parked)
        state = cx.execute("SELECT state,cancel_requested FROM v3_runs WHERE id=?", (run_id,)).fetchone()
        _require(tuple(state) == ("review", 0))
        store._verified_graph_rows(cx, run_id)
        node = active.nodes[1]
        verify = _producer(cx, run_id, node.node_id)
        staged = _event_doc(cx, run_id, node.node_id, _VERIFY)
        committed = _event_doc(cx, run_id, node.node_id, _SUCCESS)
        render, render_stage = _render_evidence(cx, store, run_id, active)
        artifact = assets.get(verify["asset_revision_id"])
        _require((staged["scope"], staged["run_id"], staged["execution_sha256"], staged["attempt_id"],
                  staged["request_sha256"], staged["render"], staged["render_stage_sha256"],
                  staged["parked_sha256"], staged["parent_receipt_sha256"]) ==
                 (store.scope.to_dict(), run_id, active.digest, verify["attempt_id"], verify["request_digest"],
                  render, digest_json(render_stage), parked.digest, parked.manifest["parent"]["receipt_sha256"]) and staged["schema_version"] == _schema(active)
                 and _verified_measurements(staged, active)
                 and staged["publication_authorized"] is False and staged["creative_verdict"] == "not_assessed"
                 and committed == {"verification": _asset_pin(artifact), "verify_attempt_id": verify["attempt_id"],
                                   "basis_sha256": digest_json(staged)}
                 and _read_verified(assets, artifact, limit=_MAX) == canonical(staged).encode("utf-8"))
        assets.path(assets.get(render["asset_revision_id"]), verify=True)
        return staged
