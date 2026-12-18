"""Policy-only candidate selection for a prospective owner-only narration mix.

The existing fixed-gain profiles must not call this module. Measurement
objects are not authority: a future pinned caller must bind each meter
result to exact PCM bytes, sample clock and tool version, and preserve
caption, silence, waveform and timeline verification separately.
"""
from dataclasses import dataclass
from decimal import Context, Decimal, ROUND_FLOOR, localcontext
import re

from .media_probe import MediaError


PROFILE = "cutline.private-narration-normalization.trial-v1"
Q15_UNITY = 32768
_MIN_Q15 = 16423  # ceil(32768 * 10**(-6/20)); never attenuate by >6 dB.
_TARGET_MILLILUFS = -18_000
_LOW_MILLILUFS = -19_999
_HIGH_MILLILUFS = -16_001
_PCM_MAX_MILLI_FS = 793  # Measured milli-FS + one unit is below -2 dBTP.
_AAC_MAX_MILLI_FS = 890  # Measured milli-FS + one unit is below -1 dBTP.
_MAX_SAMPLES = 1800 * 1600  # Ordinary 60-second 48 kHz stereo programme.
_HEX = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class ProgrammeLevels:
    pcm_sha256: str
    samples_per_channel: int
    integrated_milli_lufs: int | None
    true_peak_milli_full_scale: tuple[int, int]


@dataclass(frozen=True)
class NormalizationCandidate:
    profile: str
    source: ProgrammeLevels
    gain_q15: int


def _levels(levels, *, pcm_sha256, samples):
    if (type(levels) is not ProgrammeLevels or type(pcm_sha256) is not str
            or not _HEX.fullmatch(pcm_sha256) or type(levels.pcm_sha256) is not str
            or levels.pcm_sha256 != pcm_sha256 or type(samples) is not int
            or not 1 <= samples <= _MAX_SAMPLES or type(levels.samples_per_channel) is not int
            or levels.samples_per_channel != samples or type(levels.true_peak_milli_full_scale) is not tuple
            or len(levels.true_peak_milli_full_scale) != 2
            or any(type(p) is not int or not 0 <= p <= 99_999 for p in levels.true_peak_milli_full_scale)
            or (levels.integrated_milli_lufs is not None
                and (type(levels.integrated_milli_lufs) is not int
                     or not -70_000 < levels.integrated_milli_lufs <= 10_000))):
        raise MediaError("MIX_NORMALIZATION_EVIDENCE", "The exact measured programme is unavailable.")
    peak = max(levels.true_peak_milli_full_scale)
    if levels.integrated_milli_lufs is None or peak == 0:
        raise MediaError("MIX_NORMALIZATION_NO_SIGNAL", "Narration levels could not be measured.")
    return levels.integrated_milli_lufs, peak


def prepare_normalization(levels, *, pcm_sha256, samples):
    """Pick at most one static attenuation candidate. Not a pass or permission."""
    loudness, max_peak = _levels(levels, pcm_sha256=pcm_sha256, samples=samples)
    if loudness < _LOW_MILLILUFS:
        raise MediaError("MIX_NORMALIZATION_TOO_QUIET", "Narration is below the trial range; no boost was applied.")
    # Reserve one complete meter quantization unit independently of how
    # FFmpeg rounds the text. Never extrapolate this into a measured pass.
    q_peak = _PCM_MAX_MILLI_FS * Q15_UNITY // (max_peak + 1)
    if max_peak <= _PCM_MAX_MILLI_FS:
        q_peak = Q15_UNITY
    if loudness <= _TARGET_MILLILUFS:
        q_loudness = Q15_UNITY
    else:
        with localcontext(Context(prec=40, rounding=ROUND_FLOOR)):
            db_ratio = Decimal(_TARGET_MILLILUFS - loudness) / 20_000
            q_loudness = int(Decimal(Q15_UNITY) * (Decimal(10) ** db_ratio))
    gain_q15 = min(q_peak, q_loudness)
    if gain_q15 < _MIN_Q15:
        raise MediaError("MIX_NORMALIZATION_RANGE", "Required attenuation exceeds the trial limit.")
    return NormalizationCandidate(PROFILE, levels, gain_q15)


def require_trial_levels(levels, *, pcm_sha256, samples, decoded_aac):
    """Require actual measured candidate levels, not a predicted scalar outcome.

    Call separately on the exact derived PCM and on freshly decoded AAC after
    clock and custody checks. Reject an unavailable result in either phase.
    """
    if type(decoded_aac) is not bool:
        raise MediaError("MIX_NORMALIZATION_EVIDENCE", "The programme measurement phase is unavailable.")
    loudness, max_peak = _levels(levels, pcm_sha256=pcm_sha256, samples=samples)
    max_allowed = _AAC_MAX_MILLI_FS if decoded_aac else _PCM_MAX_MILLI_FS
    if not _LOW_MILLILUFS <= loudness <= _HIGH_MILLILUFS or max_peak > max_allowed:
        raise MediaError("MIX_NORMALIZATION_LEVELS", "Measured narration falls outside the trial range.")
