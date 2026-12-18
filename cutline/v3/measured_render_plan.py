"""Pure #86 measured-edit render planning. No media I/O or execution authority."""
from dataclasses import asdict, dataclass
from fractions import Fraction
import hashlib
import json

from .audio import SAMPLE_RATE as AUDIO_RATE, SAMPLES_PER_FRAME as _OUTPUT_SAMPLES_PER_FRAME
from .execution import canonical
from .measured_edit import FPS, MAX_DOCUMENT_BYTES, MAX_SOURCE_BYTES, SCHEMA as EDIT_SCHEMA, MeasuredEdit, _precheck
from .media_probe import DEFAULT_LIMITS, MediaError, MediaLimits


SCHEMA = "cutline.measured-render-plan.v1"
PROFILE = "offline-vertical-v1"
MIN_PROGRAM_FRAMES, MAX_PROGRAM_FRAMES = 450, 1800
_PRIVATE_LONG_MAX_FRAMES = 61 * FPS
_PRIVATE_LONG_PROFILE = "offline-vertical-private-silent-61s-v1"
WIDTH, HEIGHT = 720, 1280
AUDIO_CHANNELS, AUDIO_SAMPLE_BYTES = 2, 2
_CONTAINER_RESERVE = 16384
_AAC_TAIL_SAMPLES = 1024
_VIDEO_BYTES_PER_FRAME = 60000  # Existing renderer's disk-preflight policy, now reserved per stage.


@dataclass(frozen=True)
class MeasuredRenderPlan:
    _json: str
    digest: str

    def to_dict(self):
        return json.loads(self._json)


def _require(condition, code, message, action):
    if not condition:
        raise MediaError(code, message, action)


def _edit_data(edit):
    invalid = "Use a freshly reopened measured-edit revision from the authenticated workspace."
    _require(type(edit) is MeasuredEdit, "RENDER_PLAN_EDIT", "A measured edit is required.", invalid)
    try:
        _require(type(edit._json) is str and 0 < len(edit._json) <= MAX_DOCUMENT_BYTES,
                 "RENDER_PLAN_EDIT", "The measured edit size is unsupported.", invalid)
        raw = edit._json.encode("utf-8")
        data = json.loads(raw)
        _require(len(raw) <= MAX_DOCUMENT_BYTES and hashlib.sha256(raw).hexdigest() == edit.digest
                 and canonical(data) == edit._json and data["schema_version"] == EDIT_SCHEMA
                 and data["timebase"] == {"video": [1, FPS], "audio": "native_samples", "captions": "milliseconds"}
                 and data["provider_dispatch_authorized"] is False and data["production_qualified"] is False
                 and data["visual_source_audio"] == "discard",
                 "RENDER_PLAN_EDIT", "The measured edit does not match its pinned format.", invalid)
        end, used = _precheck(data["request"])
        _require(type(data["duration_frames"]) is int and end == data["duration_frames"]
                 and type(data["sources"]) is dict and data["sources"].keys() == used.keys(),
                 "RENDER_PLAN_EDIT", "The measured edit does not match its validated placements.", invalid)
        request = data["request"]
        for track in ("video", "audio"):
            _require(type(data[track]) is list and len(data[track]) == len(request[track]),
                     "RENDER_PLAN_EDIT", "A measured track is incomplete.", invalid)
            for placement, original in zip(data[track], request[track], strict=True):
                _require(type(placement) is dict and all(canonical(placement[k]) == canonical(v) for k, v in original.items()),
                         "RENDER_PLAN_EDIT", "A measured placement does not match its pinned request.", invalid)
        return data, end, used
    except (KeyError, TypeError, ValueError, UnicodeError, RecursionError, OverflowError) as error:
        if isinstance(error, MediaError):
            raise
        raise MediaError("RENDER_PLAN_EDIT", "The measured edit cannot be read.", invalid) from None


def _limits(limits):
    safe = "Choose a tighter local envelope or restore the pinned offline profile."
    _require(type(limits) is MediaLimits, "RENDER_PLAN_RESOURCE", "The media envelope is unavailable.", safe)
    for name, ceiling in asdict(DEFAULT_LIMITS).items():
        value = getattr(limits, name)
        valid = type(value) is int and (ceiling <= value <= 2**53 - 1 if name == "min_free_bytes" else 0 < value <= ceiling)
        _require(valid, "RENDER_PLAN_RESOURCE", "A local media limit weakens the pinned profile.", safe)


def _source_inventory(data, used, revision_sizes, limits):
    invalid = "Use the exact retained asset revisions and their trusted byte inventory."
    _require(type(revision_sizes) is dict and len(revision_sizes) <= len(used),
             "RENDER_PLAN_SOURCE", "The source inventory is missing or unbounded.", invalid)
    inventory, logical_slots, measures = {}, {}, {}
    for logical, kind in sorted(used.items()):
        source = data["sources"][logical]
        pin = data["request"]["sources"][logical]
        _require(type(source) is dict and all(source[k] == pin[k] for k in ("revision_id", "sha256"))
                 and source["kind"] == kind and type(source["measurements"]) is dict,
                 "RENDER_PLAN_SOURCE", "The measured source no longer matches its saved pin.", invalid)
        revision, digest = pin["revision_id"], pin["sha256"]
        size = revision_sizes.get(revision)
        _require(type(size) is int and 0 < size <= limits.max_input_bytes,
                 "RENDER_PLAN_SOURCE", "A pinned source exceeds or is missing from the byte envelope.", invalid)
        measured = source["measurements"]
        old = inventory.get(revision)
        descriptor = {"slot": old["slot"] if old else len(inventory), "revision_id": revision, "sha256": digest,
                      "kind": kind, "size_bytes": size, "demuxer": "mov" if kind == "video" else "wav"}
        _require(not old or (old == descriptor and canonical(measures[revision]) == canonical(measured)),
                 "RENDER_PLAN_SOURCE", "Aliases disagree about one retained source revision.", invalid)
        inventory[revision] = descriptor
        measures[revision] = measured
        logical_slots[logical] = descriptor["slot"]
        if kind == "video":
            names = ("width", "height", "fps_num", "fps_den", "frame_count", "duration_num", "duration_den")
            _require(all(type(measured.get(k)) is int and 0 < measured[k] <= (1 << 53) - 1 for k in names)
                     and measured["width"] <= limits.max_width and measured["height"] <= limits.max_height
                     and measured["width"] * measured["height"] <= limits.max_pixels
                     and measured["frame_count"] <= limits.max_frames
                     and measured["fps_num"] <= limits.max_fps * measured["fps_den"]
                     and measured["frame_count"] * measured["fps_den"] * measured["duration_den"]
                     == measured["fps_num"] * measured["duration_num"]
                     and measured["duration_num"] <= limits.max_duration_seconds * measured["duration_den"]
                     and measured.get("decode_complete") is True and measured.get("codec") == "h264",
                     "RENDER_PLAN_SOURCE", "A measured video is incompatible with the local profile.", invalid)
        else:
            rate, count = measured.get("sample_rate"), measured.get("sample_count")
            _require(type(rate) is int and rate in (8000, 16000, 22050, 24000, 32000, 44100, 48000, 96000)
                     and type(count) is int and 0 < count <= rate * limits.max_duration_seconds
                     and type(measured.get("channels")) is int and measured["channels"] in (1, 2)
                     and type(measured.get("sample_width")) is int and measured["sample_width"] == 2
                     and count * measured["channels"] * 2 <= size
                     and measured.get("decode_complete") is True,
                     "RENDER_PLAN_SOURCE", "A measured narration is incompatible with the local PCM profile.", invalid)
    _require(revision_sizes.keys() == inventory.keys(), "RENDER_PLAN_SOURCE",
             "The source inventory contains unrelated revisions.", invalid)
    _require(sum(row["size_bytes"] for row in inventory.values()) <= MAX_SOURCE_BYTES,
             "RENDER_PLAN_RESOURCE", "The source snapshots exceed the aggregate byte envelope.",
             "Select fewer retained sources or split the edit.")
    return list(inventory.values()), logical_slots


def _placements(data, slots, limits):
    invalid = "Reopen the exact measured edit; do not substitute a source or trim narration."
    shots, narration, joins = [], [], []
    for p in data["video"]:
        start, end, source_in = p["start_frame"], p["end_frame"], p["source_in_frame"]
        source = data["sources"][p["source_id"]]
        measured = source["measurements"]
        length = end - start
        source_out = source_in + length
        _require(type(p["source_out_frame"]) is int and p["source_out_frame"] == source_out
                 and p["asset_revision_id"] == source["revision_id"]
                 and source_out * measured["duration_den"] <= FPS * measured["duration_num"],
                 "RENDER_PLAN_EDIT", "A normalized trim exceeds its measured source.", invalid)
        slot = len(shots)
        if slot > 0:
            # The accumulated composition always starts at frame zero. The
            # boundary is the offset into that composition, not the preceding
            # source's trim or the beginning of the source file.
            overlap = p["transition"]["frames"]
            joins.append({"kind": p["transition"]["kind"], "input_slot": slot,
                          "boundary_frame": start, "overlap_frames": overlap,
                          "expected_composite_end_frame": end})
        shots.append({"slot": slot, "source_slot": slots[p["source_id"]],
                      "program_frames": [start, end], "source_frames_at_output_rate": [source_in, source_out],
                      "expected_frames": length, "timeout_seconds": min(
                          30 + (length + 14) // 15, limits.max_process_seconds, limits.max_operation_seconds)})
    for p in data["audio"]:
        start, end = p["start_frame"], p["end_frame"]
        kind = p["kind"]
        if kind == "narration":
            source = data["sources"][p["source_id"]]
            m = source["measurements"]
            count, rate = m["sample_count"], m["sample_rate"]
            remainder = Fraction(end - start, FPS) - Fraction(count, rate)
            _require(type(p["source_in_sample"]) is int and p["source_in_sample"] == 0
                     and all(type(p[key]) is int and p[key] == count for key in ("source_out_sample", "sample_count"))
                     and type(p["sample_rate"]) is int and p["sample_rate"] == rate
                     and p["asset_revision_id"] == source["revision_id"] and 0 <= remainder <= Fraction(1, FPS),
                     "RENDER_PLAN_EDIT", "A pinned whole narration take no longer fits its placement.", invalid)
            source_slot, native, rounding = slots[p["source_id"]], [0, count, rate], [remainder.numerator, remainder.denominator]
        else:
            _require(all(p[k] is None for k in ("asset_revision_id", "source_in_sample", "source_out_sample", "sample_count", "sample_rate")),
                     "RENDER_PLAN_EDIT", "An explicit silence placement may not carry source audio.", invalid)
            source_slot = native = rounding = None
        narration.append({"kind": kind, "source_slot": source_slot, "native_samples_and_rate": native,
                          "program_samples": [start * _OUTPUT_SAMPLES_PER_FRAME, end * _OUTPUT_SAMPLES_PER_FRAME],
                          "rounding_seconds": rounding})
    _require(data["audio_policy"] == ("external_narration" if any(row["kind"] == "narration" for row in narration) else "fully_silent"),
             "RENDER_PLAN_EDIT", "The audio policy conflicts with the measured placements.", invalid)
    return shots, joins, narration


def _resources(frames, sources, shots, joins, audio, limits):
    # Every figure is a hard ceiling for a future consumer, not a prediction of
    # encoded size or runtime. A faster/less compressible source can still hold.
    mix = frames * _OUTPUT_SAMPLES_PER_FRAME * AUDIO_CHANNELS * AUDIO_SAMPLE_BYTES + _CONTAINER_RESERVE
    decoded = mix + _AAC_TAIL_SAMPLES * AUDIO_CHANNELS * AUDIO_SAMPLE_BYTES
    largest_take = max((p["program_samples"][1] - p["program_samples"][0]
                        for p in audio if p["kind"] == "narration"), default=0)
    # The existing mixer serializes resampled PCM takes and keeps the whole
    # mix in memory. Any future path with parallel resampling needs a new cap.
    resampled_take = largest_take * AUDIO_CHANNELS * AUDIO_SAMPLE_BYTES + _CONTAINER_RESERVE if largest_take else 0
    mix_memory = frames * _OUTPUT_SAMPLES_PER_FRAME * AUDIO_CHANNELS * AUDIO_SAMPLE_BYTES * 2
    snapshots = sum(source["size_bytes"] for source in sources)
    video_bytes = frames * _VIDEO_BYTES_PER_FRAME + _CONTAINER_RESERVE
    has_fade = any(join["overlap_frames"] for join in joins)
    stages = {"source_snapshots": snapshots,
              "normalized_segment_caps": [shot["expected_frames"] * _VIDEO_BYTES_PER_FRAME + _CONTAINER_RESERVE for shot in shots],
              # A future consumer may retain two composite files during an
              # intermediate join, not merely the final one.
              "composite_buffers": [video_bytes, video_bytes] if has_fade else [],
              "resampled_pcm": resampled_take, "mixed_pcm": mix, "candidate_mp4": video_bytes + mix,
              "decoded_verification_pcm": decoded,
              "control_files": _CONTAINER_RESERVE}
    products = [*stages["normalized_segment_caps"], *stages["composite_buffers"], mix,
                resampled_take, stages["candidate_mp4"], decoded, stages["control_files"]]
    peak = snapshots + sum(products)
    _require(all(x <= limits.max_output_bytes for x in products) and peak <= limits.max_temporary_bytes
             and mix_memory <= limits.max_memory_bytes,
             "RENDER_PLAN_RESOURCE", "The measured render exceeds its reserved scratch envelope.",
             "Use a shorter compatible edit or select fewer source revisions.")
    # The existing verifier probes the mux and normalized MP4 as inputs. A
    # future executor cannot rely on a larger output cap to pass that probe.
    _require(all(size <= limits.max_input_bytes for size in
                 (*stages["normalized_segment_caps"], *stages["composite_buffers"], stages["candidate_mp4"],
                  resampled_take, mix, decoded)),
             "RENDER_PLAN_RESOURCE", "A rendered derivative would exceed the decoder file envelope.",
             "Use a shorter compatible edit; do not bypass the decoder limit.")
    return {"stages_bytes": stages, "reserved_scratch_bytes": peak, "minimum_free_bytes": limits.min_free_bytes + peak,
            "process_timeout_seconds": min(limits.max_process_seconds, limits.max_operation_seconds),
            "operation_timeout_seconds": limits.max_operation_seconds, "mix_memory_allowance_bytes": mix_memory,
            "media_limits": asdict(limits)}


def plan_measured_render(edit, *, revision_sizes, limits=DEFAULT_LIMITS):
    """Return pathless numeric operations bound to a trusted, reopened #84 edit.

    The caller must reopen the measured edit and obtain sizes from the same
    authenticated asset store. Rechecking this object's digest is an identity
    check, not proof of provenance. Neither this function nor its returned
    document grants permission to resolve sources, run a tool, or publish.
    """
    return _plan_measured_render(edit, revision_sizes, limits, long_silent=False)


def _plan_private_long_silent_render(edit, *, revision_sizes, limits):
    """A fixed minimum-only 61-second lab without any public authority."""
    return _plan_measured_render(edit, revision_sizes, limits, long_silent=True)


def _plan_measured_render(edit, revision_sizes, limits, *, long_silent):
    _limits(limits)
    data, frames, used = _edit_data(edit)
    minimum, maximum, profile = MIN_PROGRAM_FRAMES, MAX_PROGRAM_FRAMES, PROFILE
    program_limit = limits.max_duration_seconds * FPS
    if long_silent:
        minimum, maximum, profile = MAX_PROGRAM_FRAMES + 1, _PRIVATE_LONG_MAX_FRAMES, _PRIVATE_LONG_PROFILE
        # Extend the program only. Every source and tighter supplied envelope
        # still obeys the original media limits.
        if limits.max_duration_seconds == DEFAULT_LIMITS.max_duration_seconds:
            program_limit = _PRIVATE_LONG_MAX_FRAMES
        duration = data["request"]["duration"]
        captions = data["captions"]
        _require(type(duration["minimum_frames"]) is int and duration["maximum_frames"] is None
                 and duration["target_frames"] is None and data["audio_policy"] == "fully_silent"
                 and len(data["audio"]) == 1 and data["audio"][0]["kind"] == "silence"
                 and data["request"]["caption_run_id"] is None and captions["status"] == "not_applicable"
                 and captions["proof"] is None and not captions["cues"],
                 "RENDER_PLAN_LONG_SILENT", "The 61-second lab needs a minimum-only edit with explicit full silence.",
                 "Use the supported profile for other duration policies, narration or captions.")
    _require(minimum <= frames <= min(maximum, program_limit, limits.max_frames)
             and WIDTH <= limits.max_width and HEIGHT <= limits.max_height and WIDTH * HEIGHT <= limits.max_pixels
             and FPS <= limits.max_fps,
             "RENDER_PLAN_PROFILE", "The edit falls outside the existing vertical render envelope.",
             "Keep the saved edit, or select a compatible duration/profile without a silent trim.")
    try:
        sources, slots = _source_inventory(data, used, revision_sizes, limits)
        shots, joins, audio = _placements(data, slots, limits)
    except (KeyError, TypeError, ValueError, RecursionError, OverflowError) as error:
        if isinstance(error, MediaError):
            raise
        raise MediaError("RENDER_PLAN_EDIT", "A measured placement or source is incomplete.",
                         "Reopen the exact compatible measured-edit revision.") from None
    resources = _resources(frames, sources, shots, joins, audio, limits)
    result = {"schema_version": SCHEMA, "profile": profile, "measured_edit_sha256": edit.digest,
              "output": {"duration_frames": frames, "video_timebase": [1, FPS], "width": WIDTH, "height": HEIGHT,
                         "video_codec": "h264", "audio_codec": "aac", "audio_rate": AUDIO_RATE,
                         "audio_channels": AUDIO_CHANNELS, "planned_audio_samples": frames * _OUTPUT_SAMPLES_PER_FRAME,
                         "visual_source_audio": "discard", "captions": "not_applicable" if long_silent
                             else "separate_verified_webvtt"},
              "source_slots": sources, "normalize": shots, "joins": joins, "audio": audio, "resources": resources,
              "command_policy": {"extra_filters_to_preflight": ["xfade"] if any(j["overlap_frames"] for j in joins) else [],
                                 "protocols": ["file", "pipe"], "external_mov_references": False,
                                 "shell": False, "stdin": False, "overwrite": False, "path_policy": "verified_private_slots_only"},
              "provider_dispatch_authorized": False, "production_qualified": False}
    raw = canonical(result)
    return MeasuredRenderPlan(raw, hashlib.sha256(raw.encode("utf-8")).hexdigest())
