"""New claimed Render and independent Verify for an exact narrated dissolve."""
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from ..db import Conflict
from .execution import canonical, digest_json
from .hard_cut_native_normalize import _check, _sealed_bytes
from .measured_edit import _read_verified
from .media_probe import DEFAULT_LIMITS, ToolRunner, disk_preflight
from .private_claimed_export import SCHEMA as RECEIPT_SCHEMA, _load, _save
from .private_gain_vault import existing_private_gain_assets, existing_private_gain_directory
from .private_narrated_dissolve_rehearsal import (
    _AUDIO, _OUTPUT, _PCM_CAP, _VIDEO, _copied, _inspect_combined, open_verified_private_narrated_dissolve,
)
from .private_narrated_dissolve_revision import (
    NARRATED_DISSOLVE_COMPILER, PrivateNarratedDissolveRevision, _HEX, _MAX_MP4, _MAX_VTT, _identities,
    _make_descriptor, _matches, _pin, _require, read_parent_pair, require_complete_parent_rows,
)
from .store import V3Store
from .worker import NodeContext


_STAGE = "narrated_dissolve_measurement"
_RENDERED = "narrated_dissolve_render_committed"
_VERIFIED = "narrated_dissolve_verified_committed"
_TECH = "fixed_synthetic_narrated_dissolve"
_MAX_JSON = 32_768


def _active(store, cx, claim, revision):
    _require(store._owns_private_gain_tick(NARRATED_DISSOLVE_COMPILER)
             and type(revision) is PrivateNarratedDissolveRevision and store._read_revision(cx, claim.run_id) == revision)
    active = store._current(cx, claim, ("running",))
    run = cx.execute("SELECT id,revision_id,state,cancel_requested FROM v3_runs WHERE id=?", (claim.run_id,)).fetchone()
    attempt = cx.execute("SELECT transport,receipt,request_json FROM v3_attempts WHERE id=?", (claim.attempt_id,)).fetchone()
    rows = store._verified_graph_rows(cx, claim.run_id)
    matches = [row for row in rows if row["node_id"] == claim.node_id]
    _require(claim.state == "running" and active["cancel_requested"] == 0 and run["state"] == "running"
             and attempt is not None and tuple(attempt)[:2] == ("local", None) and len(matches) == 1
             and not cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND kind IN "
                                "('plan_reserved','fixture_dispatch','accepted') LIMIT 1", (claim.run_id,)).fetchone())
    request = store._materialize(cx, run, matches[0], rows)
    _require(attempt["request_json"] == canonical(request) and claim.request_digest == digest_json(request))
    require_complete_parent_rows(store, cx, revision)


def _context(context, destination, kind):
    from .private_narrated_dissolve_worker import _TransitionAssets

    _require(type(context) is NodeContext and type(context.assets) is _TransitionAssets
             and context.assets.store is context.store and context.node.kind == kind
             and kind == context.claim.node_id.split(":")[0] and context.run_id == context.claim.run_id
             and isinstance(destination, Path) and destination.name == "output" + context.node.extension
             and destination.parent.name.startswith("node-") and destination.parent.resolve() == destination.parent
             and destination.parent.parent == existing_private_gain_directory(context.store.root, "work"))
    with context.store.tx(False) as cx:
        _active(context.store, cx, context.claim, context.revision)


def _basis(revision, claim):
    return {"scope": revision.scope.to_dict(), "execution_revision_id": revision.revision_id,
            "parents_sha256": digest_json(revision.manifest["parents"]),
            "run_id": claim.run_id, "attempt_id": claim.attempt_id, "node_id": claim.node_id,
            "request_sha256": claim.request_digest}


def _staging(cx, claim):
    rows = cx.execute("SELECT CASE WHEN length(CAST(detail AS BLOB)) BETWEEN 1 AND ? THEN detail END "
                      "FROM v3_events WHERE run_id=? AND node_id=? AND kind=? ORDER BY id LIMIT 2",
                      (_MAX_JSON, claim.run_id, claim.node_id, _STAGE)).fetchall()
    _require(len(rows) == 1 and type(rows[0][0]) is str)
    raw = rows[0][0]
    try:
        payload = json.loads(raw)
        _require(type(payload) is dict and canonical(payload) == raw)
        return payload
    except (ValueError, TypeError, RecursionError):
        raise Conflict("The private narrated dissolve staging changed.") from None


def _stage(context, details):
    store, claim, revision = context.store, context.claim, context.revision
    payload = {**_basis(revision, claim), **details}
    with store.tx() as cx:
        _active(store, cx, claim, revision)
        _require(not cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND node_id=? AND kind=?",
                                (claim.run_id, claim.node_id, _STAGE)).fetchone())
        store._event(cx, claim.run_id, _STAGE, canonical(payload), claim.node_id)
    return payload


def _proofs(store, cx, revision):
    bound, assets, parents, wire, crossing = read_parent_pair(store, cx, **_identities(revision))
    _require(_make_descriptor(bound, parents) == revision.manifest)
    return bound, assets, parents, wire, crossing


def _captions(context, destination):
    _context(context, destination, "captions")
    with context.store.tx(False, share_reads=True) as cx:
        _, _, _, wire, _ = _proofs(context.store, cx, context.revision)
    with destination.open("xb") as file:
        file.write(wire)
    return {"schema_version": "cutline.private-narrated-dissolve-captions.v1", "format": "webvtt"}


def _producer(cx, run, node):
    rows = cx.execute("SELECT a.id,a.request_digest,a.asset_revision_id FROM v3_nodes n "
                      "JOIN v3_attempts a ON a.run_id=n.run_id AND a.node_id=n.node_id AND a.asset_revision_id=n.asset_revision_id "
                      "JOIN v3_assets v ON v.revision_id=a.asset_revision_id AND v.producer_attempt_id=a.id "
                      "AND v.producer_node_id=n.node_id JOIN v3_runs r ON r.id=n.run_id "
                      "WHERE n.run_id=? AND n.node_id=? AND n.state='done' "
                      "AND a.state='completed' AND a.revision_id=r.revision_id AND a.transport='local' AND a.receipt IS NULL "
                      "LIMIT 2", (run, node)).fetchall()
    _require(len(rows) == 1)
    return dict(rows[0])


def _child_vtt(cx, assets, run, revision):
    producer = _producer(cx, run, revision.nodes[0].node_id)
    child = assets.get(producer["asset_revision_id"])
    source = revision.manifest["caption"]
    _require(child.kind == "captions" and child.provenance == "synthetic_offline"
             and child.revision_id != source["revision_id"] and child.asset_id == "_captions"
             and (child.sha256, child.size_bytes) == (source["sha256"], source["size_bytes"]))
    wire = _read_verified(assets, child, limit=_MAX_VTT)
    return {"attempt_id": producer["id"], "request_sha256": producer["request_digest"], "asset": _pin(child)}, wire


def _facts(decoded_pcm_sha256, decoded_samples, video_digest, crossing):
    return {"video_frames": 450, "video_end_ticks": 450 * 512, "audio_program_samples": 720_000,
            "decoded_samples": decoded_samples, "decoded_pcm_sha256": decoded_pcm_sha256,
            "video_frame_sequence_sha256": video_digest, "crossing_cue_ms": list(crossing)}


def _check_facts(facts, source):
    cue = facts["crossing_cue_ms"]
    _require(type(facts["decoded_samples"]) is int and 720_000 <= facts["decoded_samples"] <= 721_024
             and type(cue) is list and len(cue) == 2 and all(type(ms) is int for ms in cue)
             and 0 <= cue[0] < Fraction(22_000, 3) and Fraction(23_000, 3) < cue[1] <= 15_000
             and _matches(facts["decoded_pcm_sha256"], _HEX)
             and _matches(facts["video_frame_sequence_sha256"], _HEX)
             and facts == _facts(facts["decoded_pcm_sha256"], facts["decoded_samples"],
                                 facts["video_frame_sequence_sha256"], cue)
             and (facts["decoded_pcm_sha256"], facts["decoded_samples"]) ==
                 (source["measurements"]["decoded_pcm_sha256"], source["measurements"]["decoded_samples"]))


def _render(context, destination):
    _context(context, destination, "render")
    store, revision = context.store, context.revision
    with store.tx(False, share_reads=True) as cx:
        _, _, _, raw_vtt, _ = _proofs(store, cx, revision)
        caption, wire = _child_vtt(cx, context.assets, context.run_id, revision)
        _require(wire == raw_vtt and context.inputs["_captions"].revision_id == caption["asset"]["revision_id"])
    visual, narrated = store._narrated_dissolve_parents
    with open_verified_private_narrated_dissolve(visual_store=visual, narrated_store=narrated,
                **_identities(revision), cancelled=context.cancelled) as media:
        parent = revision.manifest["parents"]
        _require((media.visual_receipt_sha256, media.narration_receipt_sha256) ==
                 (parent["visual"]["receipt_sha256"], parent["narration"]["receipt_sha256"])
                 and media.sidecar_seal.sha256 == caption["asset"]["sha256"])
        runner = ToolRunner(cancelled=context.cancelled)
        disk_preflight(destination.parent, required_bytes=media.candidate_seal.size_bytes, limits=DEFAULT_LIMITS)
        seal = _sealed_bytes(media.candidate, _MAX_MP4, runner, copy_to=destination)
        _require(seal == media.candidate_seal)
        measurements = _facts(media.decoded_pcm_sha256, media.decoded_samples,
                              media.video_frame_sequence_sha256, media.crossing_cue_ms)
    payload = _stage(context, {"caption": caption, "media_sha256": seal.sha256, "media_bytes": seal.size_bytes,
                               "measurements": measurements})
    duration = Fraction(450, 30)
    return {"width": 720, "height": 1280, "fps_num": 30, "fps_den": 1, "frame_count": 450,
            "duration_num": duration.numerator, "duration_den": duration.denominator,
            "private_stage_sha256": digest_json(payload)}


def _render_receipt(cx, assets, run, revision):
    producer = _producer(cx, run, revision.nodes[1].node_id)
    rendered = _load(cx, producer["id"])
    artifact = assets.get(producer["asset_revision_id"])
    _require(rendered is not None and rendered["stage"] == _RENDERED and rendered["media"] == _pin(artifact)
             and rendered["attempt_id"] == producer["id"] and rendered["request_sha256"] == producer["request_digest"]
             and rendered["execution_revision_id"] == revision.revision_id and rendered["run_id"] == run
             and artifact.kind == "video" and artifact.asset_id == "_render" and 0 < artifact.size_bytes <= _MAX_MP4)
    assets.path(artifact, verify=True)
    return rendered, artifact


def _verify(context, destination):
    _context(context, destination, "verify")
    store, revision = context.store, context.revision
    with store.tx(False, share_reads=True) as cx:
        bound, parents, parent_media, parent_vtt, crossing = _proofs(store, cx, revision)
        render, media = _render_receipt(cx, context.assets, context.run_id, revision)
        caption, wire = _child_vtt(cx, context.assets, context.run_id, revision)
        _require(media == context.inputs["_render"] and caption == render["caption"] and wire == parent_vtt)
    runner = ToolRunner(cancelled=context.cancelled)
    with TemporaryDirectory(prefix="narrated-dissolve-independent-verify-", dir=context.store.root / "v3" / "work") as name:
        cwd = Path(name)
        disk_preflight(cwd, required_bytes=sum(x.size_bytes for x in (*parent_media[:2], media)) + _PCM_CAP,
                       limits=DEFAULT_LIMITS)
        snapshots = [_copied(artifact, reader, cwd / alias, runner) for artifact, reader, alias in (
            (parent_media[0], parents[0], _VIDEO), (parent_media[1], parents[1], _AUDIO),
            (media, context.assets, _OUTPUT))]
        clock, sequence = _inspect_combined(runner, cwd, bound[1][1])
        _check(all(_sealed_bytes(cwd / snapshot.alias, _MAX_MP4, runner) == snapshot for snapshot in snapshots),
               "NARRATED_DISSOLVE_VERIFY_BYTES", "The committed candidate or its retained parents changed.")
        measurements = _facts(clock.decoded_pcm_sha256, clock.audio_samples, sequence, crossing)
        _require(measurements == render["measurements"])
    payload = _stage(context, {"render_receipt_sha256": digest_json(render), "media": _pin(media),
                               "caption": caption, "measurements": measurements})
    with destination.open("xb") as result:
        result.write(canonical(payload).encode("utf-8"))
    return {"schema_version": "cutline.private-narrated-dissolve-verification.v1",
            "private_stage_sha256": digest_json(payload)}


def private_narrated_dissolve_handlers():
    return {"captions": _captions, "render": _render, "verify": _verify}


def require_narrated_dissolve_completion(store, cx, claim, revision, assets, asset):
    _active(store, cx, claim, revision)
    parents = require_complete_parent_rows(store, cx, revision, assets=assets)
    producer = cx.execute("SELECT producer_attempt_id FROM v3_assets WHERE revision_id=?", (asset.revision_id,)).fetchone()
    _require(producer is not None and producer[0] == claim.attempt_id)
    if claim.node_id == revision.nodes[0].node_id:
        pin = revision.manifest["caption"]
        _require(asset.kind == "captions" and (asset.sha256, asset.size_bytes) == (pin["sha256"], pin["size_bytes"]))
        assets.path(asset, verify=True)
        return
    staged = _staging(cx, claim)
    _require(all(staged[key] == value for key, value in _basis(revision, claim).items())
             and asset.metadata["private_stage_sha256"] == digest_json(staged))
    caption, _ = _child_vtt(cx, assets, claim.run_id, revision)
    _require(staged["caption"] == caption)
    _check_facts(staged["measurements"], parents["narration"])
    if claim.node_id == revision.nodes[1].node_id:
        _require(asset.kind == "video" and 0 < asset.size_bytes <= _MAX_MP4
                 and (asset.sha256, asset.size_bytes) == (staged["media_sha256"], staged["media_bytes"]))
        assets.path(asset, verify=True)
        _save(cx, {**staged, "schema_version": RECEIPT_SCHEMA, "stage": _RENDERED, "media": _pin(asset)})
        return
    render, media = _render_receipt(cx, assets, claim.run_id, revision)
    _require(staged["render_receipt_sha256"] == digest_json(render) and staged["media"] == _pin(media)
             and staged["measurements"] == render["measurements"] and asset.kind == "json"
             and _read_verified(assets, asset, limit=_MAX_JSON) == canonical(staged).encode("utf-8"))
    _save(cx, {**staged, "schema_version": RECEIPT_SCHEMA, "stage": _VERIFIED,
               "verification": _pin(asset), "render_attempt_id": render["attempt_id"],
               "technical_scope": _TECH, "technical_verdict": "pass",
               "publication_authorized": False, "creative_verdict": "not_assessed"})


def reopen_private_narrated_dissolve(store, run):
    """Reopen genuinely completed private output after restart; no normal Review authority."""
    _require(type(store) is V3Store and store._private_compiler == NARRATED_DISSOLVE_COMPILER)
    assets = existing_private_gain_assets(store)
    with store.tx(False, share_reads=True) as cx:
        revision = store._read_revision(cx, run)
        _require(type(revision) is PrivateNarratedDissolveRevision)
        terminal = cx.execute("SELECT state,cancel_requested FROM v3_runs WHERE id=?", (run,)).fetchone()
        _require(terminal is not None and tuple(terminal) == ("review", 0))
        parents = require_complete_parent_rows(store, cx, revision, assets=assets)
        caption, _ = _child_vtt(cx, assets, run, revision)
        render, media = _render_receipt(cx, assets, run, revision)
        verify = _producer(cx, run, revision.nodes[2].node_id)
        report = assets.get(verify["asset_revision_id"])
        saved = _load(cx, verify["id"])
        _require(saved is not None and saved["stage"] == _VERIFIED and saved["run_id"] == run
                 and saved["execution_revision_id"] == revision.revision_id and saved["caption"] == caption
                 and saved["attempt_id"] == verify["id"] and saved["request_sha256"] == verify["request_digest"]
                 and saved["render_attempt_id"] == render["attempt_id"] and saved["render_receipt_sha256"] == digest_json(render)
                 and saved["verification"] == _pin(report) and saved["media"] == _pin(media)
                 and saved["measurements"] == render["measurements"] and saved["publication_authorized"] is False
                 and saved["technical_scope"] == _TECH and saved["technical_verdict"] == "pass"
                 and saved["creative_verdict"] == "not_assessed" and report.kind == "json")
        _check_facts(saved["measurements"], parents["narration"])
        proof = {key: value for key, value in saved.items() if key not in
                 {"schema_version", "stage", "verification", "render_attempt_id", "technical_scope",
                  "technical_verdict", "publication_authorized", "creative_verdict"}}
        _require(_read_verified(assets, report, limit=_MAX_JSON) == canonical(proof).encode("utf-8"))
        return saved
