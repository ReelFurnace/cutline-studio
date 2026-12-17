"""Native long-silent handlers wired through the normal bounded offline worker."""
from dataclasses import asdict
from fractions import Fraction
import json
from types import SimpleNamespace

from .execution import canonical, digest_json
from .hard_cut_commands import _plan_private_long_silent_hard_cuts
from .hard_cut_native_long_silent import _rehearse_private_long_silent
from .hard_cut_native_mux import _inspect_candidate
from .hard_cut_native_normalize import _sealed_bytes
from .long_silent_execution import LONG_SILENT_COMPILER, LONG_SILENT_TIMELINE, PROFILE
from .measured_edit import MeasuredEdit, REQUEST_SCHEMA, compile_measured_edit
from .media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, disk_preflight

SIDECAR = b"WEBVTT\n\nNOTE No captions for the explicitly silent offline test.\n"
VERIFICATION = "cutline.media-verification.v1"
MAX_DOCUMENT = 262_144


def _hold(condition):
    if not condition:
        raise MediaError("LONG_SILENT_EVIDENCE", "The offline long render evidence is missing or changed.")


def _request(revision, revisions, hashes):
    timeline = revision.manifest["timeline"]
    source_ids = {item["shot_id"] for item in timeline["video"]}
    _hold(set(revisions) == set(hashes) == source_ids)
    return {"schema_version": REQUEST_SCHEMA, "duration": revision.manifest["duration_policy"],
            "video": [{"id": p["id"], "source_id": p["shot_id"], "start_frame": p["start_frame"],
                "end_frame": p["start_frame"] + p["duration_frames"], "source_in_frame": p["source_in_frame"],
                "transition": {"kind": "cut", "frames": 0}, "purpose": "Exact saved offline cut", "repeat_of": None}
                for p in timeline["video"]],
            "audio": [{"id": "whole_silence", "kind": "silence", "source_id": None, "start_frame": 0,
                "end_frame": timeline["duration_frames"], "repeat_of": None, "purpose": "Explicit whole-program silence"}],
            "sources": {key: {"revision_id": revisions[key], "sha256": hashes[key]} for key in sorted(source_ids)},
            "caption_run_id": None}


def _document(revision, measured, revisions, hashes):
    timeline = revision.manifest["timeline"]
    return {"schema_version": LONG_SILENT_TIMELINE, "profile": PROFILE, "execution_digest": revision.digest,
            "fps": 30, "width": 720, "height": 1280, "duration_frames": timeline["duration_frames"],
            "video": timeline["video"], "audio": timeline["audio"], "audio_policy": "fully_silent",
            "caption_status": "not_applicable", "captions": [], "source_revisions": revisions, "source_hashes": hashes,
            "measured_edit": measured}


def validate_long_silent_timeline(data, revision):
    try:
        _hold(revision.compiler_version == LONG_SILENT_COMPILER)
        measured = data["measured_edit"]
        revisions, hashes = data["source_revisions"], data["source_hashes"]
        _hold(data == _document(revision, measured, revisions, hashes))
        request = _request(revision, revisions, hashes)
        _hold(measured["request"] == request and measured["scope"] == revision.scope.to_dict()
              and measured["duration_frames"] == data["duration_frames"] and measured["audio_policy"] == "fully_silent"
              and set(measured["sources"]) == set(request["sources"])
              and all(measured["sources"][key]["revision_id"] == pin["revision_id"]
                      and measured["sources"][key]["sha256"] == pin["sha256"] for key, pin in request["sources"].items()))
    except (ValueError, TypeError, KeyError, AttributeError):
        _hold(False)


def _read(context):
    asset = context.inputs["_timeline"]
    _hold(asset.kind == "json" and 0 < asset.size_bytes <= MAX_DOCUMENT)
    raw = context.assets.path(asset, verify=True).read_bytes()
    data = json.loads(raw)
    validate_long_silent_timeline(data, context.revision)
    _hold(asset.metadata == {"schema_version": LONG_SILENT_TIMELINE, "timeline_digest": digest_json(data)})
    _hold(all((context.inputs[key].revision_id, context.inputs[key].sha256) ==
              (revision_id, data["source_hashes"][key]) for key, revision_id in data["source_revisions"].items()))
    return data


def _recipe(context, data):
    encoded = canonical(data["measured_edit"])
    measured = MeasuredEdit(encoded, digest_json(data["measured_edit"]))
    sizes = {context.inputs[key].revision_id: context.inputs[key].size_bytes for key in data["source_revisions"]}
    return measured, _plan_private_long_silent_hard_cuts(measured, revision_sizes=sizes)


def _metadata(frames, timeline, native):
    observed = Fraction(frames, 30)
    return {"width": 720, "height": 1280, "fps_num": 30, "fps_den": 1, "frame_count": frames,
            "duration_num": observed.numerator, "duration_den": observed.denominator,
            "timeline_digest": digest_json(timeline), "long_silent_native": native}


def _timeline(context, destination):
    source_ids = [slot["shot_id"] for slot in context.revision.manifest["timeline"]["video"]]
    inputs = {key: context.inputs[key] for key in source_ids}
    _hold(all(asset.kind == "video" and asset.provenance == "synthetic_offline" for asset in inputs.values()))
    revisions = {key: asset.revision_id for key, asset in inputs.items()}
    hashes = {key: asset.sha256 for key, asset in inputs.items()}
    measured = compile_measured_edit(_request(context.revision, revisions, hashes), asset_store=context.assets)
    data = _document(context.revision, measured.to_dict(), revisions, hashes)
    validate_long_silent_timeline(data, context.revision)
    raw = canonical(data).encode()
    _hold(len(raw) <= MAX_DOCUMENT)
    destination.write_bytes(raw)
    return {"schema_version": LONG_SILENT_TIMELINE, "timeline_digest": digest_json(data)}


def _render(context, destination):
    data = _read(context)
    measured, recipe = _recipe(context, data)
    facts = _rehearse_private_long_silent(measured, asset_store=context.assets, expected_recipe_sha256=recipe.sha256,
                    cancelled=context.cancelled, worker_destination=destination)
    native = asdict(facts)
    native["slot_frames"] = list(native["slot_frames"])
    return _metadata(facts.video_frames, data, native)


def _captions(context, destination):
    _read(context)
    destination.write_bytes(SIDECAR)
    return {"schema_version": "cutline.captions.v1", "format": "webvtt", "status": "not_applicable",
            "precision": "utterance_window"}


def _sample_motion(path, data, runner):
    # Observe two separated frames per actual rendered slot. This is a
    # bounded motion check, not a claim of identity or continuous motion.
    anchors = [p["start_frame"] + p["duration_frames"] * step // 3
               for p in data["video"] for step in (1, 2)]
    selected = "+".join("eq(n\\," + str(frame) + ")" for frame in anchors)
    sample = runner.run("ffmpeg", ["-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
        "-threads", str(runner.limits.threads), "-protocol_whitelist", "file,pipe", "-f", "mov",
        "-enable_drefs", "0", "-use_absolute_path", "0", "-i", path.name, "-an",
        "-vf", "select=" + selected + ",scale=16:16,format=gray", "-fps_mode", "passthrough",
        "-pix_fmt", "gray", "-f", "rawvideo", "-"], cwd=path.parent, timeout=45)
    size = 256
    _hold(len(sample) == len(anchors) * size)
    checks = []
    for index, slot in enumerate(data["video"]):
        offset = index * 2 * size
        _hold(sample[offset:offset + size] != sample[offset + size:offset + 2 * size])
        checks.append({"placement_id": slot["id"], "frames": anchors[index * 2:index * 2 + 2],
                       "different_samples": True})
    return checks


def _verify(context, destination):
    data = _read(context)
    measured, recipe = _recipe(context, data)
    asset = context.inputs["_render"]
    _hold(context.assets.path(context.inputs["_captions"], verify=True).read_bytes() == SIDECAR)
    runner = ToolRunner(limits=DEFAULT_LIMITS, cancelled=context.cancelled)
    scratch = destination.parent
    disk_preflight(scratch, required_bytes=asset.size_bytes + recipe.verification_pcm_limit_bytes, limits=DEFAULT_LIMITS)
    staged = scratch / "inspect.mp4"
    copied = _sealed_bytes(context.assets.path(asset, verify=False), recipe.mux.file_limit_bytes, runner, copy_to=staged)
    _hold((copied.sha256, copied.size_bytes) == (asset.sha256, asset.size_bytes))
    sealed, frames, end, decoded, pcm = _inspect_candidate(SimpleNamespace(recipe=recipe, runner=runner, cwd=scratch),
                                                           staged, silent=True)
    facts = {"edit_sha256": measured.digest, "recipe_sha256": recipe.sha256,
             "slot_frames": [stage.expected_video_frames for stage in recipe.normalize],
             "candidate_sha256": sealed.sha256, "candidate_bytes": sealed.size_bytes, "video_frames": frames,
             "exclusive_video_end_ticks": end, "program_samples_per_channel": recipe.planned_audio_samples,
             "decoded_samples_per_channel": decoded, "strict_decoded_pcm_sha256": pcm.sha256}
    expected = _metadata(frames, data, facts)
    _hold(asset.metadata == expected)
    report = {"schema_version": VERIFICATION, "technical_status": "pass", "creative_status": "not_reviewed",
              "video": {key: expected[key] for key in ("width", "height", "fps_num", "fps_den", "frame_count",
                                                       "duration_num", "duration_den")},
              "timeline_digest": expected["timeline_digest"], "artifact_sha256": sealed.sha256,
              "source_revisions": data["source_revisions"], "source_hashes": data["source_hashes"],
              "captions": {"status": "not_applicable"}, "long_silent_native": facts,
              "motion_samples": _sample_motion(staged, data, runner)}
    destination.write_text(canonical(report), encoding="utf-8")
    return {"schema_version": VERIFICATION, "technical_status": "pass", "creative_status": "not_reviewed"}


def with_long_silent_handlers(legacy):
    def selected(kind, handler):
        fallback = legacy[kind]
        def run(context, destination):
            return (handler if context.revision.compiler_version == LONG_SILENT_COMPILER else fallback)(context, destination)
        return run
    return {**legacy, **{kind: selected(kind, handler) for kind, handler in
               {"timeline": _timeline, "render": _render, "captions": _captions, "verify": _verify}.items()}}


def validate_long_silent_export_record(timeline, verification, asset):
    """Require the technical observer's exact native clock/silence evidence bound to Review."""
    native = verification.get("long_silent_native")
    frames = timeline["duration_frames"]
    _hold(type(native) is dict and native == asset.metadata.get("long_silent_native")
          and native["candidate_sha256"] == asset.sha256 and native["candidate_bytes"] == asset.size_bytes
          and native["video_frames"] == frames and native["exclusive_video_end_ticks"] == frames * 512
          and native["program_samples_per_channel"] == frames * 1600
          and frames * 1600 <= native["decoded_samples_per_channel"] <= frames * 1600 + 1024
          and native["slot_frames"] == [p["duration_frames"] for p in timeline["video"]]
          and timeline["measured_edit"] is not None
          and native["edit_sha256"] == digest_json(timeline["measured_edit"])
          and verification["motion_samples"] == [{"placement_id": slot["id"],
               "frames": [slot["start_frame"] + slot["duration_frames"] * step // 3 for step in (1, 2)],
               "different_samples": True} for slot in timeline["video"]]
          and verification["technical_status"] == "pass" and verification["creative_status"] == "not_reviewed")
