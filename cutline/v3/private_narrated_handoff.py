"""Current-claim narrated input authority; never renders, dispatches or publishes."""
from dataclasses import dataclass
from fractions import Fraction
from io import BytesIO
import json
import wave

from ..db import Conflict
from .assets import AssetRevision, AssetStore
from .caption_alignment import (caption_delivery, compile_pinned_caption_timeline, pinned_webvtt,
                                verify_pinned_caption_report)
from .execution import canonical, digest_json
from .measured_edit import MAX_DOCUMENT_BYTES, _read_verified, legacy_cut_projection
from .media_probe import MediaError, ToolRunner
from .offline_mix_plan import compile_offline_mix_plan
from .offline_native_speech import _SOURCE_BYTES
from .private_narrated_revision import NARRATED_EXPORT_COMPILER, PrivateNarratedRevision
from .private_verify_hold import _attempt
from .render import _write, offline_handlers
from .speech import matches_raw_speech
from .speech_media import synthesize_pinned_fixture
from .timeline import validate_timeline
from .worker import NodeContext

_VTT_MAX = 64 * 1024
_HANDOFF_ONLY = "PRIVATE_NARRATION_HANDOFF_ONLY"


def _require(valid):
    if not valid:
        raise MediaError("PRIVATE_NARRATION_CUSTODY",
                         "The current private narration, timeline or captions do not match their original producers.")


@dataclass(frozen=True)
class NarratedProducerPin:
    asset: AssetRevision
    producer_attempt_id: str
    materialized_request_sha256: str


@dataclass(frozen=True)
class NarratedRenderPin:
    run_id: str
    execution_revision_id: str
    execution_sha256: str
    render_attempt_id: str
    render_request_sha256: str
    timeline: NarratedProducerPin
    narration: NarratedProducerPin
    captions: NarratedProducerPin


@dataclass(frozen=True)
class NarratedHandoff:
    pin: NarratedRenderPin
    mix_plan_sha256: str
    caption_report_sha256: str
    cue_count: int
    last_cue_end_ms: int
    speech_placement_id: str

    def receipt_pins(self):
        def source(item):
            return {"asset_revision_id": item.asset.revision_id, "sha256": item.asset.sha256,
                    "size_bytes": item.asset.size_bytes, "producer_attempt_id": item.producer_attempt_id,
                    "producer_request_sha256": item.materialized_request_sha256}

        return {"render_attempt_id": self.pin.render_attempt_id, "render_request_sha256": self.pin.render_request_sha256,
                "narration": source(self.pin.narration), "captions": source(self.pin.captions),
                "timeline": source(self.pin.timeline), "mix_plan_sha256": self.mix_plan_sha256,
                "caption_report_sha256": self.caption_report_sha256, "cue_count": self.cue_count,
                "last_cue_end_ms": self.last_cue_end_ms, "speech_placement_id": self.speech_placement_id}


def _context(context, expected):
    _require(type(context) is NodeContext and type(context.revision) is PrivateNarratedRevision
             and context.store._private_compiler == NARRATED_EXPORT_COMPILER
             and type(context.assets) is AssetStore and context.assets.store is context.store
             and context.run_id == context.claim.run_id and context.claim.node_id == context.node.node_id
             and context.node.kind == expected and context.claim.state == "running")


def _producer(cx, store, assets, run, revision, rows, spec, row):
    _require(row["state"] == "done" and row["asset_revision_id"])
    asset = assets.get(row["asset_revision_id"])
    _require(asset.kind == spec.artifact_kind
             and asset.asset_id == spec.asset_id and asset.producer_node_id == spec.node_id
             and asset.provenance == "synthetic_offline" and "source_revision_id" not in spec.request)
    joined = cx.execute("SELECT producer_attempt_id FROM v3_assets WHERE revision_id=?",
                        (asset.revision_id,)).fetchone()
    _require(joined is not None and joined[0] is not None)
    attempt = _attempt(cx, joined[0], run["id"])
    exact = store._materialize(cx, run, row, rows)
    digest = digest_json(exact)
    _require(attempt is not None and attempt["transport"] == "local" and attempt["state"] == "completed"
             and attempt["node_id"] == spec.node_id and attempt["revision_id"] == revision.revision_id
             and attempt["asset_revision_id"] == asset.revision_id and attempt["request_digest"] == digest
             and attempt["request_json"] == canonical(exact))
    return NarratedProducerPin(asset, attempt["id"], digest)


def _snapshot(context, *, cx=None):
    _context(context, "render")
    store, claim = context.store, context.claim
    if cx is None:
        with store.tx(False, share_reads=True, timeout=.25) as owned:
            return _snapshot(context, cx=owned)
    current = store._current(cx, claim, ("running",))
    run = cx.execute("SELECT id,revision_id,state,cancel_requested FROM v3_runs WHERE id=?",
                     (context.run_id,)).fetchone()
    _require(run is not None and run["state"] == "running" and not run["cancel_requested"]
             and not current["cancel_requested"] and not cx.execute(
        "SELECT 1 FROM v3_events WHERE run_id=? AND kind='plan_reserved' LIMIT 1", (context.run_id,)).fetchone())
    revision = store._read_revision(cx, context.run_id)
    rows = store._verified_graph_rows(cx, context.run_id, worker_claim=True)
    graph, by_id = {n.asset_id: n for n in revision.nodes}, {r["node_id"]: r for r in rows}
    _require(revision == context.revision and graph["_render"] == context.node)
    exact = store._materialize(cx, run, by_id[context.node.node_id], rows)
    attempt = _attempt(cx, claim.attempt_id, context.run_id)
    _require(attempt is not None and attempt["transport"] == "local" and attempt["state"] == "running"
             and attempt["node_id"] == context.node.node_id and attempt["revision_id"] == revision.revision_id
             and attempt["request_digest"] == claim.request_digest == digest_json(exact)
             and attempt["request_json"] == canonical(exact))
    speech = [node for node in revision.nodes if node.kind == "audio"]
    _require(len(speech) == 1
             and graph["_captions"].node_id in context.node.dependencies
             and speech[0].node_id in graph["_timeline"].dependencies)
    timeline, narration, captions = (
        _producer(cx, store, context.assets, run, revision, rows, spec, by_id[spec.node_id])
        for spec in (graph["_timeline"], speech[0], graph["_captions"]))
    _require(all(context.inputs.get(item.asset.asset_id) == item.asset
                 for item in (timeline, narration, captions)))
    _require(len({claim.attempt_id, timeline.producer_attempt_id, narration.producer_attempt_id,
                  captions.producer_attempt_id}) == 4
             and matches_raw_speech(narration.asset, speech[0].request["speech"]))
    return NarratedRenderPin(context.run_id, revision.revision_id, revision.digest, claim.attempt_id,
                             claim.request_digest, timeline, narration, captions)


def _validate_pcm(raw, metadata):
    with wave.open(BytesIO(raw), "rb") as reader:
        _require((reader.getframerate(), reader.getnchannels(), reader.getsampwidth(), reader.getnframes()) == (
            metadata["sample_rate"], metadata["channels"], metadata["sample_width"], metadata["sample_count"]))
        frames, width = reader.getnframes(), metadata["channels"] * metadata["sample_width"]
        for at in range(0, frames, 16_384):
            count = min(frames - at, 16_384)
            _require(len(reader.readframes(count)) == count * width)
        _require(not reader.readframes(1))


def project_claimed_narrated_edit(edit):
    """Recreate the pinned timeline's exact derived diagnostics without changing retained bytes."""
    projected = legacy_cut_projection(edit)
    _require(projected["audio_policy"] == "external_narration" and not projected["diagnostics"])
    diagnostics = []
    for video in projected["video"]:
        logical = video["asset_id"]
        measured = projected["source_metadata"][logical]
        if (measured["fps_num"], measured["fps_den"]) != (30, 1):
            diagnostics.append({"code": "NORMALIZE_FRAME_RATE", "asset_id": logical,
                                "policy": "preserve_seconds_then_trim_at_30fps"})
    for audio in projected["audio"]:
        if audio["kind"] == "narration":
            residual = Fraction(audio["duration_frames"], 30) - Fraction(audio["sample_count"], audio["sample_rate"])
            _require(0 <= residual <= Fraction(1, 30))
            if residual:
                diagnostics.append({"code": "AUDIO_FRAME_ROUNDING", "asset_id": audio["asset_id"],
                                    "silence_num": residual.numerator, "silence_den": residual.denominator})
    return validate_timeline({**projected, "diagnostics": diagnostics})


def _read_handoff(assets, revision, pin):
    try:
        timeline_asset, raw_asset, caption_asset = (item.asset for item in (pin.timeline, pin.narration, pin.captions))
        encoded = _read_verified(assets, timeline_asset, limit=MAX_DOCUMENT_BYTES)
        timeline = validate_timeline(json.loads(encoded))
        _require(encoded == canonical(timeline).encode("utf-8")
                 and timeline_asset.metadata.get("timeline_digest") == timeline_asset.sha256)
        report = verify_pinned_caption_report(timeline, timeline_asset.metadata.get("pinned_caption_evidence"),
                                               revision)
        plan = compile_offline_mix_plan(timeline)
        windows = [item for item in plan["windows"] if item["kind"] == "narration"]
        _require(timeline["audio_policy"] == "external_narration" and report["coverage"] == "complete"
                 and report["execution_digest"] == pin.execution_sha256
                 and report["timeline_sha256"] == plan["timeline_sha256"] == timeline_asset.sha256
                 and len(windows) == 1 and bool(timeline["captions"]))
        source = windows[0]["source"]
        metadata = raw_asset.metadata
        _require((source["asset_id"], source["revision_id"], source["sha256"], source["sample_rate"],
                  source["channels"], source["sample_width_bytes"], source["samples"]) ==
                 (raw_asset.asset_id, raw_asset.revision_id, raw_asset.sha256, metadata["sample_rate"],
                  metadata["channels"], metadata["sample_width"], [0, metadata["sample_count"]]))
        raw = _read_verified(assets, raw_asset, limit=_SOURCE_BYTES)
        _validate_pcm(raw, metadata)
        vtt = _read_verified(assets, caption_asset, limit=_VTT_MAX)
        _require(vtt == pinned_webvtt(timeline).encode("utf-8")
                 and caption_asset.metadata.get("caption_delivery") == caption_delivery(timeline, report, vtt))
        # Stream-check each byte pin again after interpretation and before
        # reacquiring the live claim; a stale DB row alone proves no custody.
        for asset in (timeline_asset, raw_asset, caption_asset):
            assets.path(asset, verify=True)
        handoff = NarratedHandoff(pin, plan["plan_sha256"], report["report_sha256"],
                                  len(timeline["captions"]), timeline["captions"][-1]["end_ms"],
                                  windows[0]["placement_id"])
        return handoff, plan, raw, vtt
    except (Conflict, OSError, KeyError, TypeError, ValueError, RecursionError, EOFError, wave.Error) as error:
        if type(error) is MediaError:
            raise
        raise MediaError("PRIVATE_NARRATION_CUSTODY",
                         "The exact current private narration custody cannot be established.") from None


def _observe_current(context):
    try:
        pin = _snapshot(context)
        checked = _read_handoff(context.assets, context.revision, pin)
        _require(_snapshot(context) == pin)
        return checked
    except Conflict:
        raise MediaError("PRIVATE_NARRATION_CUSTODY",
                         "The exact current private Render claim is no longer active.") from None


def observe_current_narrated_handoff(context):
    """Authenticate retained predecessors without returning raw bytes."""
    return _observe_current(context)[0]


@dataclass(frozen=True)
class CurrentNarratedRender:
    context: NodeContext
    expected: NarratedHandoff

    def read(self):
        checked = _observe_current(self.context)
        _require(checked[0] == self.expected)
        return checked[1:]  # bounded plan and owned raw/VTT byte copies


def completed_narrated_handoff(cx, store, run_id, render_attempt_id, *, assets=None):
    """Rebind all original local inputs only for the exact completed Render."""
    run = cx.execute("SELECT id,revision_id,state,cancel_requested FROM v3_runs WHERE id=?", (run_id,)).fetchone()
    revision = store._read_revision(cx, run_id)
    _require(run is not None and not run["cancel_requested"] and type(revision) is PrivateNarratedRevision)
    rows = store._verified_graph_rows(cx, run_id)
    graph, by_id = {n.asset_id: n for n in revision.nodes}, {r["node_id"]: r for r in rows}
    speech = [node for node in revision.nodes if node.kind == "audio"]
    _require(len(speech) == 1)
    assets = AssetStore(store) if assets is None else assets
    _require(isinstance(assets, AssetStore) and assets.store is store)
    render, timeline, narration, captions = (
        _producer(cx, store, assets, run, revision, rows, spec, by_id[spec.node_id])
        for spec in (graph["_render"], graph["_timeline"], speech[0], graph["_captions"]))
    _require(render.producer_attempt_id == render_attempt_id
             and matches_raw_speech(narration.asset, speech[0].request["speech"]))
    pin = NarratedRenderPin(run_id, revision.revision_id, revision.digest, render.producer_attempt_id,
                             render.materialized_request_sha256, timeline, narration, captions)
    return _read_handoff(assets, revision, pin)[0]


def _timeline(context, destination):
    _context(context, "timeline")
    timeline, evidence = compile_pinned_caption_timeline(context.revision, assets=context.inputs,
        asset_store=context.assets, runner=ToolRunner(cancelled=context.cancelled))
    _write(destination, canonical(timeline.to_dict()).encode("utf-8"))
    return {"schema_version": "cutline.timeline.v1", "timeline_digest": timeline.digest,
            "pinned_caption_evidence": evidence}


def _captions(context, destination):
    _context(context, "captions")
    asset = context.inputs["_timeline"]
    timeline = validate_timeline(json.loads(_read_verified(context.assets, asset, limit=MAX_DOCUMENT_BYTES)))
    report = verify_pinned_caption_report(timeline, asset.metadata.get("pinned_caption_evidence"), context.revision)
    sidecar = pinned_webvtt(timeline).encode("utf-8")
    _require(len(sidecar) <= _VTT_MAX)
    _write(destination, sidecar)
    return {"schema_version": "cutline.captions.v1", "format": "webvtt",
            "status": timeline["caption_status"], "precision": "utterance_window",
            "caption_delivery": caption_delivery(timeline, report, sidecar)}


def _audio(context, destination):
    _context(context, "audio")
    request = context.node.request
    return synthesize_pinned_fixture(request["speech"], destination, audio_id=context.node.asset_id,
        text=request["audio"]["text"], runner=ToolRunner(cancelled=context.cancelled))


def _render_handoff_only(context, destination):
    observe_current_narrated_handoff(context)
    raise MediaError(_HANDOFF_ONLY, "The exact private narration inputs passed; native rendering is not enabled.")


def _verify_unavailable(_context, _destination):
    raise MediaError(_HANDOFF_ONLY, "This private narrated handoff does not produce an export.")


def private_narrated_handoff_handlers():
    handlers = offline_handlers()
    handlers.update(audio=_audio, timeline=_timeline, captions=_captions, render=_render_handoff_only,
                    verify=_verify_unavailable)
    return handlers
