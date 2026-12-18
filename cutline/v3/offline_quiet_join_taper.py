"""Fixed opt-in low-level join taper for authorised synthetic offline PCM."""
from dataclasses import dataclass
from hashlib import sha256
import struct

from .caption_alignment import pinned_webvtt
from .audio import SAMPLES_PER_FRAME as _SAMPLES_PER_FRAME
from .quiet_join_execution import QUIET_JOIN_MIX_PROFILE
from .media_probe import MediaError
from .offline_mix_plan import compile_offline_mix_plan
from .offline_pcm_assembly import assemble_offline_fixture_pcm


PROFILE = QUIET_JOIN_MIX_PROFILE
_GUARD = 480  # each known side: 10 ms at the existing 48 kHz program rate
_RAMP = 240  # each side: 5 ms, with exact unity and zero endpoints
_CEILING = 32  # <= -60.2 dBFS signed sample peak in each channel (not true peak)
_WIDTH = 4  # interleaved stereo s16le sample frame
_SAMPLES_PER_MS = 48


@dataclass(frozen=True)
class QuietJoinTaper:
    profile: str
    plan_sha256: str
    original_pcm_sha256: str
    captions_sha256: str
    source_revisions: tuple[str, str]
    placements: tuple[str, str]
    join_sample: int
    inspected_samples: tuple[int, int]
    tapered_samples: tuple[int, int]
    original_left_peaks_s16: tuple[int, int]
    original_right_peaks_s16: tuple[int, int]
    original_join_steps_s16: tuple[int, int]
    tapered_join_steps_s16: tuple[int, int]
    original_band_max_steps_s16: tuple[int, int]
    tapered_band_max_steps_s16: tuple[int, int]
    samples_per_channel: int
    pcm_sha256: str
    pcm_s16le: bytes


def _hold(code, message):
    raise MediaError(code, message)


def _peak(pcm):
    left_peak = right_peak = 0
    for left, right in struct.iter_unpack("<hh", pcm):
        left_peak = max(left_peak, abs(left))
        right_peak = max(right_peak, abs(right))
    return left_peak, right_peak


def _scale(value, step):
    # Both signs use nearest integer; no boost, clipping, shift, or dither.
    denominator = _RAMP - 1
    magnitude = (abs(value) * step + denominator // 2) // denominator
    return -magnitude if value < 0 else magnitude


def _slope(pcm, join):
    a, b, c, d = struct.unpack_from("<hhhh", pcm, (join - 1) * _WIDTH)
    return abs(c - a), abs(d - b)


def _maximum_steps(pcm):
    samples = struct.iter_unpack("<hh", pcm)
    left, right = next(samples)
    left_step = right_step = 0
    for new_left, new_right in samples:
        left_step = max(left_step, abs(new_left - left))
        right_step = max(right_step, abs(new_right - right))
        left, right = new_left, new_right
    return left_step, right_step


def _caption_guard_ok(timeline, bindings, begin, end):
    cues = timeline["captions"]
    return (timeline["caption_status"] == "measured_utterance_windows"
            and all(any(cue["asset_id"] == binding for cue in cues) for binding in bindings)
            and not any(cue["start_ms"] * _SAMPLES_PER_MS < end
                        and cue["end_ms"] * _SAMPLES_PER_MS > begin for cue in cues))


def _fixed_taper_guard(raw_guard):
    """Transform only the measured, caller-owned 20 ms guard."""
    view = memoryview(raw_guard)
    peaks = (_peak(view[:_GUARD * _WIDTH]), _peak(view[_GUARD * _WIDTH:]))
    if max(*peaks[0], *peaks[1]) > _CEILING:
        _hold("MIX_JOIN_EDGE_NOT_QUIET", "Both channels on both sides must meet the fixed quiet-edge ceiling.")
    steps_before = _slope(view, _GUARD)
    if not any(steps_before):
        _hold("MIX_JOIN_NO_STEP", "The selected boundary has no measured sample step to taper.")
    output = bytearray(view)
    for position in range(_GUARD - _RAMP, _GUARD + _RAMP):
        step = _GUARD - 1 - position if position < _GUARD else position - _GUARD
        samples = struct.unpack_from("<hh", view, position * _WIDTH)
        struct.pack_into("<hh", output, position * _WIDTH, *(_scale(value, step) for value in samples))
    before_max, after_max = _maximum_steps(view), _maximum_steps(output)
    if any(after > before for before, after in zip(before_max, after_max, strict=True)):
        _hold("MIX_JOIN_STEPS_HOLD", "The fixed taper would increase an adjacent sample step in a quiet channel.")
    return output, peaks, steps_before, before_max, after_max


def taper_render_quiet_joins(timeline, signal, prepared, *, cancelled):
    """Apply known quiet edges of adjacent real source takes, not zero-fill.

    prepared maps each placement to (retained revision, provenance, measured
    normalized sample count), populated inside the actual offline producer.
    Ineligible pairs remain bit-for-bit as mixed. No speech recognition.
    """
    original = sha256(signal).hexdigest()
    results = []
    for left, right in zip(timeline["audio"], timeline["audio"][1:]):
        if cancelled():
            _hold("MEDIA_CANCELLED", "The local mix was cancelled before completion.")
        if left["kind"] != "narration" or right["kind"] != "narration":
            continue
        left_pin, left_provenance, left_observed = prepared[left["id"]]
        right_pin, right_provenance, right_observed = prepared[right["id"]]
        left_start = left["start_frame"] * _SAMPLES_PER_FRAME
        left_end = left_start + left["duration_frames"] * _SAMPLES_PER_FRAME
        join = right["start_frame"] * _SAMPLES_PER_FRAME
        begin, end = join - _GUARD, join + _GUARD
        pair = {"placements": [left["id"], right["id"]], "source_revisions": [left_pin, right_pin],
                "join_sample": join}
        if (left_end != join or left_pin == right_pin or left["asset_id"] == right["asset_id"]
                or left_provenance != "synthetic_offline" or right_provenance != "synthetic_offline"
                or left_observed != join - left_start or left_observed < _GUARD or right_observed < _GUARD
                or begin < 0 or end * _WIDTH > len(signal)):
            results.append({**pair, "status": "preserved", "reason": "unverified_or_padded_edge"})
            continue
        if not _caption_guard_ok(timeline, (left["asset_id"], right["asset_id"]), begin, end):
            results.append({**pair, "status": "preserved", "reason": "unmeasured_or_caption_protected"})
            continue
        try:
            marked, _, before, before_max, after_max = _fixed_taper_guard(
                signal[begin * _WIDTH:end * _WIDTH])
        except MediaError as error:
            results.append({**pair, "status": "preserved", "reason": error.code})
            continue
        inner_begin, inner_end = join - _RAMP, join + _RAMP
        signal[inner_begin * _WIDTH:inner_end * _WIDTH] = marked[(_GUARD - _RAMP) * _WIDTH:(_GUARD + _RAMP) * _WIDTH]
        results.append({**pair, "status": "tapered", "sample_range": [inner_begin, inner_end],
                        "join_step_before_s16": list(before), "join_step_after_s16": [0, 0],
                        "max_band_step_before_s16": list(before_max), "max_band_step_after_s16": list(after_max)})
    return {"profile": PROFILE, "original_pcm_sha256": original, "pcm_sha256": sha256(signal).hexdigest(),
            "joins": results}


def taper_offline_quiet_narration_join(timeline, prepared, *, expected_plan_sha256,
                                       expected_original_pcm_sha256, left_placement, right_placement):
    """Derive one exact two-sided taper or hold without producing any derivative.

    Only a trusted synthetic caller provides prepared takes and independently
    approved immutable references. This is not caller authority, phoneme
    detection, a timing edit, or an app/provider mode.
    """
    plan = compile_offline_mix_plan(timeline)
    if plan["plan_sha256"] != expected_plan_sha256:
        _hold("MIX_JOIN_PLAN_CHANGED", "The saved narration mix plan or cue clock changed.")
    if (type(left_placement) is not str or type(right_placement) is not str
            or left_placement == right_placement):
        _hold("MIX_JOIN_PAIR", "Select an ordered pair of adjacent narration placements.")
    pairs = [(first, second) for first, second in zip(plan["windows"], plan["windows"][1:])
             if (first["placement_id"], second["placement_id"]) == (left_placement, right_placement)
             and first["kind"] == second["kind"] == "narration"]
    if len(pairs) != 1:
        _hold("MIX_JOIN_PAIR", "The selected narration placements do not share one adjacent boundary.")
    left, right = pairs[0]
    sources = tuple(window["source"]["revision_id"] for window in (left, right))
    bindings = tuple(window["source"]["asset_id"] for window in (left, right))
    left_start, join = left["output_samples"]
    right_start, right_end = right["output_samples"]
    if (len(set(sources)) != 2 or len(set(bindings)) != 2 or join != right_start
            or join - left_start < _GUARD or right_end - join < _GUARD):
        _hold("MIX_JOIN_PAIR", "The selected boundary does not have two distinct, bounded narration edges.")

    # Utterance windows are deliberately conservative. Silence in an
    # inconclusive caption document cannot establish an unprotected edge.
    begin, end = join - _GUARD, join + _GUARD
    if not _caption_guard_ok(timeline, bindings, begin, end):
        _hold("MIX_JOIN_CAPTION_HOLD", "The full quiet-edge guards need measured captions outside both bands.")

    original = assemble_offline_fixture_pcm(timeline, prepared)
    if original.plan_sha256 != expected_plan_sha256 or original.pcm_sha256 != expected_original_pcm_sha256:
        _hold("MIX_JOIN_SOURCE_CHANGED", "The exact assembled narration bytes changed.")
    if (len(prepared[left_placement].normalized_pcm_s16le) != (join - left_start) * _WIDTH
            or len(prepared[right_placement].normalized_pcm_s16le) != (right_end - join) * _WIDTH):
        _hold("MIX_JOIN_EDGE_UNKNOWN", "A zero-filled assembly tail cannot prove a quiet original edge.")

    block, peaks, steps_before, before_max, after_max = _fixed_taper_guard(
        original.pcm_s16le[begin * _WIDTH:end * _WIDTH])
    first_changed, last_changed = join - _RAMP, join + _RAMP
    output = bytearray(original.pcm_s16le)
    output[first_changed * _WIDTH:last_changed * _WIDTH] = block[(_GUARD - _RAMP) * _WIDTH:(_GUARD + _RAMP) * _WIDTH]
    raw = bytes(output)
    return QuietJoinTaper(
        PROFILE, plan["plan_sha256"], original.pcm_sha256,
        sha256(pinned_webvtt(timeline).encode("utf-8")).hexdigest(), sources,
        (left_placement, right_placement), join, (begin, end), (first_changed, last_changed),
        peaks[0], peaks[1], steps_before, _slope(raw, join), before_max, after_max,
        original.samples_per_channel, sha256(raw).hexdigest(), raw)
