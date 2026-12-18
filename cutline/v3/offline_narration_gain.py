"""Deterministic audition-only attenuation of one trusted offline narration."""
from dataclasses import dataclass
from hashlib import sha256
import struct

from .media_probe import MediaError
from .offline_mix_plan import compile_offline_mix_plan
from .offline_pcm_assembly import assemble_offline_fixture_pcm


PROFILE = "cutline.offline-narration-attenuation.v1"
_Q15_ONE = 32_768
_Q15_MIN = 16_384
_WIDTH = 4  # One 48 kHz stereo s16le sample frame.


@dataclass(frozen=True)
class NarrationAttenuation:
    profile: str
    plan_sha256: str
    original_pcm_sha256: str
    narration_revision_id: str
    narration_sha256: str
    placement_id: str
    output_samples: tuple[int, int]
    gain_q15: int
    original_peaks_s16: tuple[int, int]
    adjusted_peaks_s16: tuple[int, int]
    samples_per_channel: int
    pcm_sha256: str
    pcm_s16le: bytes


def _scaled(sample, gain):
    magnitude = (abs(sample) * gain + _Q15_ONE // 2) // _Q15_ONE
    return -magnitude if sample < 0 else magnitude


def attenuate_offline_fixture_narration(timeline, prepared, *, expected_plan_sha256,
                                        expected_original_pcm_sha256, placement_id, gain_q15):
    """Apply sub-unity gain after bounded assembly without touching any other window.

    A trusted, scoped offline caller must already have obtained exact prepared
    fixture takes and independent expected pins; the digest is not authority.
    No file, network, asset insertion, receipt, optional track or app route.
    """
    if type(gain_q15) is not int or not _Q15_MIN <= gain_q15 < _Q15_ONE:
        raise MediaError("MIX_GAIN_RANGE", "Choose a bounded attenuation, not mute, boost or an unchanged gain.")
    if type(placement_id) is not str or not 0 < len(placement_id) <= 128:
        raise MediaError("MIX_GAIN_PLACEMENT", "Select one existing narration placement.")

    plan = compile_offline_mix_plan(timeline)
    if type(expected_plan_sha256) is not str or plan["plan_sha256"] != expected_plan_sha256:
        raise MediaError("MIX_GAIN_PLAN_CHANGED", "The saved offline mix plan changed.")
    window = next((item for item in plan["windows"] if item["placement_id"] == placement_id
                   and item["kind"] == "narration"), None)
    if window is None:
        raise MediaError("MIX_GAIN_PLACEMENT", "Select one existing narration placement, not silence or another track.")

    original = assemble_offline_fixture_pcm(timeline, prepared)
    if (type(expected_original_pcm_sha256) is not str or original.plan_sha256 != expected_plan_sha256
            or original.pcm_sha256 != expected_original_pcm_sha256):
        raise MediaError("MIX_GAIN_SOURCE_CHANGED", "The exact assembled offline reference changed.")
    start, stop = window["output_samples"]
    view = memoryview(original.pcm_s16le)
    adjusted = bytearray(view)
    before_l = before_r = after_l = after_r = 0
    changed = False
    for index, (left, right) in enumerate(struct.iter_unpack("<hh", view[start * _WIDTH:stop * _WIDTH]), start):
        l_out, r_out = _scaled(left, gain_q15), _scaled(right, gain_q15)
        before_l, before_r = max(before_l, abs(left)), max(before_r, abs(right))
        after_l, after_r = max(after_l, abs(l_out)), max(after_r, abs(r_out))
        changed |= (l_out, r_out) != (left, right)
        struct.pack_into("<hh", adjusted, index * _WIDTH, l_out, r_out)
    if not changed:
        raise MediaError("MIX_GAIN_NO_CHANGE", "The bounded gain does not change any sample in this take.")
    result = bytes(adjusted)
    source = window["source"]
    return NarrationAttenuation(PROFILE, plan["plan_sha256"], original.pcm_sha256, source["revision_id"],
        source["sha256"], placement_id, (start, stop), gain_q15, (before_l, before_r), (after_l, after_r),
        original.samples_per_channel, sha256(result).hexdigest(), result)
