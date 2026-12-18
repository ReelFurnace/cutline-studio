"""Bounded private evidence for the fixed offline 48 kHz stereo AAC fixture.

This consumes exact PCM already in one owned native attempt. It is not a
decoder, durable receipt, route, or creative/listening verdict.
"""
from dataclasses import dataclass
from hashlib import sha256
import re
import struct

from .hard_cut_final_audio_clock import PrivateDecodedAudioClock
from .media_probe import MediaError


_RATE = 48_000
_WIDTH = 4  # two signed 16-bit channels per sample-frame
_WINDOW = 960  # 20 ms, anchored at sample zero; never search for a better lag
_MAX_PROGRAM = 60 * _RATE
_MAX_TAIL = 1_024
_SHA = re.compile(r"[0-9a-f]{64}")
# Diagnostic thresholds for the narrow synthetic profile, not mastering specs.
_ACTIVE_RMS = 512
_QUIET_RMS = 384
_MIN_ACTIVE_WINDOWS = 5
_CLIP = 32_767


@dataclass(frozen=True)
class PrivateWaveformFacts:
    reference_pcm_sha256: str
    decoded_pcm_sha256: str
    decoded_samples_per_channel: int
    outcome: str
    reason: str
    checked_windows: int
    active_windows: int


def _hold(message):
    raise MediaError("FINAL_WAVEFORM_INPUT", message,
                     "Reopen the exact mix and strict decode inside the same owned private attempt.")


def _digest(value):
    return type(value) is str and _SHA.fullmatch(value) is not None


def observe_private_waveform(reference_pcm, decoded_pcm, *, reference_pcm_sha256, audio_clock,
                             planned_samples, policy, live):
    """Compare exact pre-AAC program and strict decoded stereo PCM privately.

    `live` must enforce the owning runner's deadline and cancellation. No
    expected bytes may come from the candidate. A digest is not custody: the
    future caller must bind both byte sources to the same sealed attempt.
    """
    if (type(planned_samples) is not int or not _WINDOW <= planned_samples <= _MAX_PROGRAM
            or type(reference_pcm) is not bytes or len(reference_pcm) != planned_samples * _WIDTH
            or type(decoded_pcm) is not bytes or len(decoded_pcm) % _WIDTH
            or not planned_samples * _WIDTH <= len(decoded_pcm) <= (planned_samples + _MAX_TAIL) * _WIDTH
            or not _digest(reference_pcm_sha256) or not callable(live)
            or type(policy) is not str or policy not in ("fully_silent", "external_narration")
            or type(audio_clock) is not PrivateDecodedAudioClock):
        _hold("The private waveform evidence has invalid policy, size or provenance fields.")

    count = len(decoded_pcm) // _WIDTH
    if ((audio_clock.audio_codec, audio_clock.audio_rate, audio_clock.audio_channels, audio_clock.audio_first_sample,
         audio_clock.audio_clock, audio_clock.audio_samples) != ("aac", _RATE, 2, 0, "continuous", count)
            or any(type(v) is not int for v in (audio_clock.audio_rate, audio_clock.audio_channels,
                   audio_clock.audio_first_sample, audio_clock.audio_samples, audio_clock.decoded_peak))
            or not 0 <= audio_clock.decoded_peak <= 32_768
            or not _digest(audio_clock.decoded_pcm_sha256)):
        _hold("The strict decoded sample clock is unavailable or disagrees with the retained PCM.")

    live()
    ref_hash, decoded_hash = sha256(reference_pcm).hexdigest(), sha256(decoded_pcm).hexdigest()
    live()
    if (ref_hash, decoded_hash) != (reference_pcm_sha256, audio_clock.decoded_pcm_sha256):
        _hold("The exact mix or strict decode changed after observation.")

    ref, heard = memoryview(reference_pcm), memoryview(decoded_pcm)
    decoder_peak, mix_peak = 0, 0
    active, checked = 0, 0
    anomaly = None

    # Accumulate integer-only energies and phase-sensitive dot products per
    # channel. Never downmix, recenter, normalize, or discard program samples.
    for start in range(0, planned_samples, _WINDOW):
        live()
        stop = min(planned_samples, start + _WINDOW)
        n = stop - start
        re_left = re_right = de_left = de_right = dot_left = dot_right = 0
        for (rl, rr), (dl, dr) in zip(
                struct.iter_unpack("<hh", ref[start * _WIDTH:stop * _WIDTH]),
                struct.iter_unpack("<hh", heard[start * _WIDTH:stop * _WIDTH]), strict=True):
            mix_peak = max(mix_peak, abs(rl), abs(rr))
            decoder_peak = max(decoder_peak, abs(dl), abs(dr))
            re_left += rl * rl
            re_right += rr * rr
            de_left += dl * dl
            de_right += dr * dr
            dot_left += rl * dl
            dot_right += rr * dr
        checked += 1
        if policy == "fully_silent":
            continue
        informative = False
        for r_energy, d_energy, dot in ((re_left, de_left, dot_left), (re_right, de_right, dot_right)):
            if r_energy >= n * _ACTIVE_RMS ** 2:
                informative = True
                # Require polarity, energy within a 4x ratio, and correlation
                # squared at least 72%; do not reward one good channel.
                if (dot <= 0 or 4 * d_energy < r_energy or d_energy > 4 * r_energy
                        or 100 * dot * dot < 72 * r_energy * d_energy):
                    anomaly = anomaly or "active_window_mismatch"
            elif r_energy <= n * _QUIET_RMS ** 2 and d_energy > n * 2 * _QUIET_RMS ** 2:
                # Only a known quiet window can support an unexpected-audio
                # claim. Middle-energy windows never count toward a match.
                anomaly = anomaly or "quiet_window_mismatch"
        active += int(informative)

    live()
    # Only a bounded decoder tail is tolerated. It is not part of the program
    # but still participates in whole-file digest, peak and quiet checks.
    tail_count = count - planned_samples
    tail_energy = 0
    for left, right in struct.iter_unpack("<hh", heard[planned_samples * _WIDTH:]):
        decoder_peak = max(decoder_peak, abs(left), abs(right))
        tail_energy += left * left + right * right
    live()
    if decoder_peak != audio_clock.decoded_peak:
        _hold("The native decoded peak does not describe the exact retained samples.")

    if policy == "fully_silent":
        if mix_peak:
            _hold("The declared-silent reference programme was not actually silent.")
        outcome, reason = (("mismatch", "unexpected_audio") if decoder_peak else
                           ("declared_silence_verified", "zero_program_and_tail"))
    elif mix_peak >= _CLIP:
        _hold("The reference PCM is already clipped; no comparison can qualify it.")
    elif decoder_peak >= _CLIP:
        outcome, reason = "mismatch", "decoded_clipping"
    elif anomaly:
        outcome, reason = "mismatch", anomaly
    elif tail_count and tail_energy > 2 * tail_count * _QUIET_RMS ** 2:
        outcome, reason = "mismatch", "unexpected_audio_tail"
    elif active < _MIN_ACTIVE_WINDOWS:
        outcome, reason = "inconclusive", "insufficient_informative_programme"
    else:
        outcome, reason = "pinned_waveform_verified", "bounded_synthetic_windows_only"

    return PrivateWaveformFacts(ref_hash, decoded_hash, count, outcome, reason, checked, active)
