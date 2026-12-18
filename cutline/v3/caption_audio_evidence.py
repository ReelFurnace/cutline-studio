"""Conservative waveform witnesses for exact opted-in rendered audio only."""
from array import array
import sys
import wave

from .media_probe import MediaError
from .speech import NATIVE_RATE

METHOD = "offline-native-to-aac-waveform-windows-v1"
_OUTPUT_RATE = 48000
_BLOCK_SAMPLES = 800  # 50 ms at 16 kHz.
_STRIDE = 4
_LAG_OUTPUT_FRAMES = 192  # At most 4 ms, sampled at 12-frame increments.
_SILENCE_GUARD = 1440  # Ignore 30 ms of codec transition at either end.
_SILENCE_PEAK = 256
_MIN_SOURCE_RMS = 96


def _pcm(path, *, frames, rate, channels, cancelled):
    samples = array("h")
    try:
        with wave.open(str(path), "rb") as stream:
            if (stream.getframerate(), stream.getnchannels(), stream.getsampwidth(), stream.getnframes()) != (rate, channels, 2, frames):
                raise ValueError()
            for offset in range(0, frames, 8192):
                count = min(8192, frames - offset)
                if cancelled():
                    raise MediaError("MEDIA_CANCELLED", "The decoded speech comparison was cancelled.")
                block = stream.readframes(count)
                if len(block) != count * channels * 2:
                    raise ValueError()
                samples.frombytes(block)
        if sys.byteorder != "little":
            samples.byteswap()
        return samples
    except (wave.Error, OSError, EOFError, ValueError) as error:
        if isinstance(error, MediaError):
            raise
        raise MediaError("SPEECH_OUTPUT_PCM_INVALID", "The pinned waveform comparison needs complete native PCM.") from None


def _mono(signal, frame):
    return (signal[2 * frame] + signal[2 * frame + 1]) // 2


def _anchor_compare(expected, actual, energy, origin):
    # Mean-corrected positive waveform agreement is scale independent: the
    # existing stereo mix may legitimately change the sample amplitude.
    count = len(expected)
    sx = sum(expected)
    lag_order = (0, *(lag for step in range(12, _LAG_OUTPUT_FRAMES + 1, 12) for lag in (step, -step)))
    for lag in lag_order:
        start = origin + lag
        end = start + (count - 1) * (_STRIDE * 3)
        if start < 0 or 2 * end + 1 >= len(actual):
            continue
        observed = [_mono(actual, start + index * (_STRIDE * 3)) for index in range(count)]
        sy = sum(observed)
        observed_energy = count * sum(y * y for y in observed) - sy * sy
        if observed_energy * 16 < energy:
            continue
        cross = count * sum(x * y for x, y in zip(expected, observed, strict=True)) - sx * sy
        if cross > 0 and 25 * cross * cross >= 9 * energy * observed_energy:
            return abs(lag)
    return None


def _quiet(actual, start, end, cancelled):
    start, end = start + _SILENCE_GUARD, end - _SILENCE_GUARD
    for offset in range(start, end, 4096):
        if cancelled():
            raise MediaError("MEDIA_CANCELLED", "The decoded speech comparison was cancelled.")
        block_end = min(end, offset + 4096)
        if any(abs(sample) >= _SILENCE_PEAK for sample in actual[2 * offset:2 * block_end]):
            raise MediaError("SPEECH_OUTPUT_SILENCE_CHANGED", "Decoded output contains unexpected signal inside declared silence.")


def verify_rendered_speech(path, meta, timeline, assets, asset_store, *, limits, cancelled):
    """Witness rendered time-aligned signal loss/shift, not phoneme accuracy."""
    total = meta["sample_count"]
    if (meta["sample_rate"], meta["channels"]) != (_OUTPUT_RATE, 2):
        raise MediaError("SPEECH_OUTPUT_PCM_INVALID", "The decoded soundtrack layout is not the pinned stereo output.")
    largest_source = max((entry["sample_count"] * 2 for entry in timeline["audio"] if entry["kind"] == "narration"), default=0)
    if total * 4 + largest_source > limits.max_memory_bytes // 2:
        raise MediaError("SPEECH_OUTPUT_MEMORY", "Decoded speech verification exceeds its fixture memory envelope.")
    actual = _pcm(path, frames=total, rate=_OUTPUT_RATE, channels=2, cancelled=cancelled)
    evidence, silence_count = [], 0
    for entry in timeline["audio"]:
        origin = entry["start_frame"] * 1600
        if entry["kind"] == "silence":
            end = origin + entry["duration_frames"] * 1600
            _quiet(actual, origin, end, cancelled)
            silence_count += end - origin > 2 * _SILENCE_GUARD
            continue
        logical = entry["asset_id"]
        asset = assets[logical]
        count = entry["sample_count"]
        if entry["sample_rate"] != NATIVE_RATE or entry["source_in_sample"] != 0:
            raise MediaError("SPEECH_OUTPUT_PCM_INVALID", "Decoded speech comparison requires whole native speech.")
        native = _pcm(asset_store.path(asset, verify=True), frames=count, rate=NATIVE_RATE,
                      channels=1, cancelled=cancelled)
        anchors, maximum = 0, 0
        first, last = None, None
        for start in range(0, count, _BLOCK_SAMPLES):
            if cancelled():
                raise MediaError("MEDIA_CANCELLED", "The decoded speech comparison was cancelled.")
            end = min(count, start + _BLOCK_SAMPLES)
            expected = native[start:end:_STRIDE]
            points = len(expected)
            energy = points * sum(x * x for x in expected) - sum(expected) ** 2
            if points < 40 or energy < (points * _MIN_SOURCE_RMS) ** 2:
                continue  # Do not score noise or very short fragments.
            found = _anchor_compare(expected, actual, energy, origin + start * 3)
            if found is None:
                raise MediaError("SPEECH_OUTPUT_SHIFT_OR_LOSS",
                    "A measured speech waveform window is missing or shifted in the decoded export.",
                    "Review the export and original spoken audio; do not repurchase a take automatically.")
            first = start if first is None else first
            last = end
            anchors += 1
            maximum = max(maximum, found)
        if not anchors:
            raise MediaError("SPEECH_OUTPUT_TIMING_INCONCLUSIVE", "No reliable waveform window is available to verify this narration in the export.")
        evidence.append({"asset_id": logical, "asset_revision_id": asset.revision_id,
                         "output_start_frame": entry["start_frame"], "sample_rate": NATIVE_RATE,
                         "source_first_window_sample": first, "source_final_window_end_sample": last,
                         "compared_windows": anchors, "max_output_lag_frames": maximum})
    return {"method": METHOD, "status": "sampled_waveform_verified" if evidence else "declared_silence_verified",
            "decoded_sample_count": total, "decoded_sample_rate": _OUTPUT_RATE, "max_lag_frames": _LAG_OUTPUT_FRAMES,
            "window_native_samples": _BLOCK_SAMPLES, "examined_silence_interiors": silence_count,
            "word_alignment": False, "segments": evidence}


def verify_saved_audio_timing(report, timeline):
    """Check the immutable export report binds measured output to source revisions."""
    timing = report.get("pinned_audio_timing")
    audio = report["audio"]
    narration = [entry for entry in timeline["audio"] if entry["kind"] == "narration"]
    try:
        if (type(timing) is not dict or timing["method"] != METHOD
                or timing["status"] != ("sampled_waveform_verified" if narration else "declared_silence_verified")
                or timing["decoded_sample_count"] != audio["sample_count"]
                or timing["decoded_sample_rate"] != audio["sample_rate"] or audio["sample_rate"] != _OUTPUT_RATE
                or timing["word_alignment"] is not False or timing["max_lag_frames"] != _LAG_OUTPUT_FRAMES
                or timing["window_native_samples"] != _BLOCK_SAMPLES or len(timing["segments"]) != len(narration)):
            raise ValueError()
        for witness, entry in zip(timing["segments"], narration, strict=True):
            if (witness["asset_id"] != entry["asset_id"] or witness["asset_revision_id"] != entry["asset_revision_id"]
                    or witness["output_start_frame"] != entry["start_frame"] or witness["sample_rate"] != NATIVE_RATE
                    or type(witness["compared_windows"]) is not int or witness["compared_windows"] <= 0
                    or not 0 <= witness["source_first_window_sample"] < witness["source_final_window_end_sample"] <= entry["sample_count"]
                    or not 0 <= witness["max_output_lag_frames"] <= _LAG_OUTPUT_FRAMES):
                raise ValueError()
    except (ValueError, TypeError, KeyError):
        raise MediaError("SPEECH_OUTPUT_EVIDENCE_CHANGED", "The saved output timing evidence does not match the pinned audio sources.") from None
