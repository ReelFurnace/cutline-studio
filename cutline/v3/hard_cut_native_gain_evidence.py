"""Private fixed-synthetic gain evidence; no I/O or export authority."""
from dataclasses import dataclass
from hashlib import sha256
import struct

from .hard_cut_final_waveform import observe_private_waveform
from .media_probe import MediaError
from .offline_narration_gain import PROFILE, NarrationAttenuation
from .offline_pcm_assembly import AssembledFixturePCM


_PROFILE = "cutline.private-offline-gain-evidence.v1"
_GAIN_Q15 = 24_576  # Fixed first candidate: 0.75×, not a UI range.
_WIDTH = 4  # 48 kHz stereo s16 little endian.
_MAX_PROGRAM = 60 * 48_000
_WINDOW = 960  # 20 ms, anchored to programme sample zero.
_ACTIVE_RMS = 768
_MIN_WINDOWS = 5
_LO, _HI = 81, 121  # Energy band of ±10% amplitude for this fixture only.


@dataclass(frozen=True)
class PrivateGainFacts:
    profile: str
    outcome: str
    reason: str
    original_pcm_sha256: str
    adjusted_pcm_sha256: str
    decoded_pcm_sha256: str
    informative_windows: tuple[int, int]
    original_energy: tuple[int, int]
    adjusted_energy: tuple[int, int]
    decoded_energy: tuple[int, int]


def _check(value):
    if not value:
        raise MediaError("FINAL_GAIN_INPUT", "The exact offline gain reference, source or sample window is unavailable.")


def observe_private_narration_gain(original, adjusted, decoded_pcm, *, expected_original_pcm_sha256,
                                     audio_clock, live):
    """Match both shape and requested level against already-authenticated inputs.

    The owning caller must bind the previous exact reference, prepared source,
    and fresh decoded media. This observer cannot establish custody, decide a
    mix revision, write a receipt, or grant creative/publication approval.
    """
    return _observe_attenuation(original, adjusted, decoded_pcm,
        expected_original_pcm_sha256=expected_original_pcm_sha256, audio_clock=audio_clock, live=live,
        expected_gain_q15=_GAIN_Q15, evidence_profile=_PROFILE, success_reason="fixed_offline_attenuation_only")


def observe_private_normalization_attenuation(original, adjusted, decoded_pcm, *, expected_original_pcm_sha256,
                                              expected_gain_q15, audio_clock, live):
    """Trial-only observer; no evidence or compatibility changes to the fixed path."""
    _check(type(expected_gain_q15) is int and 16_423 <= expected_gain_q15 < 32_768)
    return _observe_attenuation(original, adjusted, decoded_pcm,
        expected_original_pcm_sha256=expected_original_pcm_sha256, audio_clock=audio_clock, live=live,
        expected_gain_q15=expected_gain_q15, evidence_profile="cutline.private-normalization-waveform.v1",
        success_reason="measured_offline_attenuation_only")


def _observe_attenuation(original, adjusted, decoded_pcm, *, expected_original_pcm_sha256,
                         audio_clock, live, expected_gain_q15, evidence_profile, success_reason):
    _check(type(original) is AssembledFixturePCM and type(adjusted) is NarrationAttenuation
           and adjusted.profile == PROFILE and type(adjusted.gain_q15) is int
           and adjusted.gain_q15 == expected_gain_q15 and callable(live))
    n = original.samples_per_channel
    window = adjusted.output_samples
    _check(type(n) is int and 0 < n <= _MAX_PROGRAM and type(adjusted.samples_per_channel) is int
           and adjusted.samples_per_channel == n and type(window) is tuple and len(window) == 2
           and all(type(bound) is int for bound in window) and 0 <= window[0] < window[1] <= n
           and original.plan_sha256 == adjusted.plan_sha256
           and type(expected_original_pcm_sha256) is str
           and original.pcm_sha256 == adjusted.original_pcm_sha256 == expected_original_pcm_sha256
           and type(original.pcm_s16le) is bytes and type(adjusted.pcm_s16le) is bytes
           and len(original.pcm_s16le) == len(adjusted.pcm_s16le) == n * _WIDTH)
    live()
    _check(sha256(original.pcm_s16le).hexdigest() == expected_original_pcm_sha256
           and sha256(adjusted.pcm_s16le).hexdigest() == adjusted.pcm_sha256
           and adjusted.pcm_sha256 != expected_original_pcm_sha256)
    speech_start, speech_stop = window
    def magnitude(sample):
        whole, remainder = divmod(abs(sample) * expected_gain_q15, 32_768)
        return whole + (remainder >= 16_384)

    before, target = memoryview(original.pcm_s16le), memoryview(adjusted.pcm_s16le)
    _check(before[:speech_start * _WIDTH] == target[:speech_start * _WIDTH]
           and before[speech_stop * _WIDTH:] == target[speech_stop * _WIDTH:])
    # Existing strict clock, independently decoded bytes, shape, explicit
    # quiet, peak and tail checks still all apply. None grant authority.
    wave = observe_private_waveform(adjusted.pcm_s16le, decoded_pcm,
        reference_pcm_sha256=adjusted.pcm_sha256, audio_clock=audio_clock,
        planned_samples=n, policy="external_narration", live=live)

    heard = memoryview(decoded_pcm)
    active, source_total, target_total, heard_total = ([0, 0] for _ in range(4))
    first = speech_start + (-speech_start % _WINDOW)
    for start in range(speech_start, speech_stop, _WINDOW):
        live()
        stop = min(start + _WINDOW, speech_stop)
        for (left, right), (scaled_left, scaled_right) in zip(
                struct.iter_unpack("<hh", before[start * _WIDTH:stop * _WIDTH]),
                struct.iter_unpack("<hh", target[start * _WIDTH:stop * _WIDTH]), strict=True):
            # Independent signed rational calculation (not the producer's helper).
            want_l, want_r = magnitude(left), magnitude(right)
            _check((scaled_left, scaled_right) == (-want_l if left < 0 else want_l,
                                                    -want_r if right < 0 else want_r))
    for start in range(first, speech_stop - _WINDOW + 1, _WINDOW):
        live()
        section = slice(start * _WIDTH, (start + _WINDOW) * _WIDTH)
        values = [[0, 0] for _ in range(3)]
        for i, pcm in enumerate((before, target, heard)):
            for left, right in struct.iter_unpack("<hh", pcm[section]):
                values[i][0] += left * left
                values[i][1] += right * right
        for ch in range(2):
            if values[0][ch] >= _WINDOW * _ACTIVE_RMS ** 2:
                active[ch] += 1
                source_total[ch] += values[0][ch]
                target_total[ch] += values[1][ch]
                heard_total[ch] += values[2][ch]

    live()
    if wave.outcome == "mismatch":
        outcome, why = "mismatch", wave.reason
    elif wave.outcome != "pinned_waveform_verified" or min(active) < _MIN_WINDOWS or min(target_total) <= 0:
        outcome, why = "inconclusive", "insufficient_informative_channels"
    elif any(_HI * target_energy >= (100 if evidence_profile == _PROFILE else _LO) * source_energy
             for source_energy, target_energy in zip(source_total, target_total, strict=True)):
        outcome, why = "inconclusive", "gain_band_overlaps_original"
    elif any(not _LO * target_energy <= 100 * observed <= _HI * target_energy
             for target_energy, observed in zip(target_total, heard_total, strict=True)):
        outcome, why = "mismatch", "channel_gain_mismatch"
    else:
        outcome, why = "gain_verified", success_reason
    return PrivateGainFacts(evidence_profile, outcome, why, expected_original_pcm_sha256, adjusted.pcm_sha256,
                            wave.decoded_pcm_sha256, tuple(active), tuple(source_total),
                            tuple(target_total), tuple(heard_total))
