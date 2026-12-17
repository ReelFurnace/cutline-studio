"""Fixed opt-in low-level join taper for authorised synthetic offline PCM."""
from dataclasses import dataclass
from hashlib import sha256
import struct

from .caption_alignment import pinned_webvtt
from .media_probe import MediaError
from .offline_mix_plan import compile_offline_mix_plan
from .offline_pcm_assembly import assemble_offline_fixture_pcm


PROFILE = "cutline.offline-quiet-narration-join.v1"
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
    cues = timeline["captions"]
    begin, end = join - _GUARD, join + _GUARD
    if (timeline["caption_status"] != "measured_utterance_windows"
            or any(not any(cue["asset_id"] == binding for cue in cues) for binding in bindings)
            or any(cue["start_ms"] * _SAMPLES_PER_MS < end
                   and cue["end_ms"] * _SAMPLES_PER_MS > begin for cue in cues)):
        _hold("MIX_JOIN_CAPTION_HOLD", "The full quiet-edge guards need measured captions outside both bands.")

    original = assemble_offline_fixture_pcm(timeline, prepared)
    if original.plan_sha256 != expected_plan_sha256 or original.pcm_sha256 != expected_original_pcm_sha256:
        _hold("MIX_JOIN_SOURCE_CHANGED", "The exact assembled narration bytes changed.")
    if (len(prepared[left_placement].normalized_pcm_s16le) != (join - left_start) * _WIDTH
            or len(prepared[right_placement].normalized_pcm_s16le) != (right_end - join) * _WIDTH):
        _hold("MIX_JOIN_EDGE_UNKNOWN", "A zero-filled assembly tail cannot prove a quiet original edge.")

    view = memoryview(original.pcm_s16le)
    peaks = (_peak(view[begin * _WIDTH:join * _WIDTH]), _peak(view[join * _WIDTH:end * _WIDTH]))
    if max(*peaks[0], *peaks[1]) > _CEILING:
        _hold("MIX_JOIN_EDGE_NOT_QUIET", "Both channels on both sides must meet the fixed quiet-edge ceiling.")
    steps_before = _slope(view, join)
    if not any(steps_before):
        _hold("MIX_JOIN_NO_STEP", "The selected boundary has no measured sample step to taper.")

    output = bytearray(view)
    first_changed, last_changed = join - _RAMP, join + _RAMP
    for position in range(first_changed, last_changed):
        step = join - 1 - position if position < join else position - join
        samples = struct.unpack_from("<hh", view, position * _WIDTH)
        struct.pack_into("<hh", output, position * _WIDTH, *(_scale(value, step) for value in samples))

    before_max = _maximum_steps(view[begin * _WIDTH:end * _WIDTH])
    after_max = _maximum_steps(memoryview(output)[begin * _WIDTH:end * _WIDTH])
    if any(after > before for before, after in zip(before_max, after_max, strict=True)):
        _hold("MIX_JOIN_STEPS_HOLD", "The fixed taper would increase an adjacent sample step in a quiet channel.")
    raw = bytes(output)
    return QuietJoinTaper(
        PROFILE, plan["plan_sha256"], original.pcm_sha256,
        sha256(pinned_webvtt(timeline).encode("utf-8")).hexdigest(), sources,
        (left_placement, right_placement), join, (begin, end), (first_changed, last_changed),
        peaks[0], peaks[1], steps_before, _slope(raw, join), before_max, after_max,
        original.samples_per_channel, sha256(raw).hexdigest(), raw)
