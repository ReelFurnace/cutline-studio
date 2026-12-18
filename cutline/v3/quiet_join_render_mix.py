"""Measured ordinary PCM mix for a distinct quiet-join profile only.

The legacy composer is byte-pinned by historical Director receipts, so this
profile owns its normalization/write path and reuses shared arithmetic, limits,
media tools and the fixed quiet-edge guard without editing that composer.
"""
from pathlib import Path
import tempfile
import wave

from .audio import SAMPLE_RATE, SAMPLES_PER_FRAME, _pcm_budget
from .media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, disk_preflight, probe_audio, publish_new
from .offline_quiet_join_taper import taper_render_quiet_joins


def mix_quiet_join_audio(timeline, assets, asset_store, destination, *, runner=None, limits=DEFAULT_LIMITS):
    """Make exact-length stereo PCM from declared narration and explicit silence.

    Never uses native clip audio, stretching, loops, purchased silence or hidden
    music. At most one output frame of sample-rounding silence is permitted.
    """
    destination = Path(destination)
    runner = runner or ToolRunner(limits=limits)
    sample_total = timeline["duration_frames"] * SAMPLES_PER_FRAME
    if type(sample_total) is not int or not 0 < sample_total <= SAMPLE_RATE * limits.max_duration_seconds:
        raise MediaError("MIX_DURATION", "The audio mix duration exceeds the resource envelope.")
    _pcm_budget(44 + sample_total * 4, limits)
    if sample_total * 8 > limits.max_memory_bytes:
        raise MediaError("MIX_MEMORY", "The PCM mix exceeds its configured memory budget.")
    disk_preflight(destination.parent, required_bytes=44 + sample_total * 4, limits=limits)
    signal = bytearray(sample_total * 4)
    gains, prepared = [], {}
    with tempfile.TemporaryDirectory(prefix="v3-mix-", dir=destination.parent) as temporary:
        directory = Path(temporary)
        for index, entry in enumerate(timeline["audio"]):
            if entry["kind"] == "silence":
                continue
            asset = assets[entry["asset_id"]]
            source_path = asset_store.path(asset, verify=True)
            measured = probe_audio(source_path, limits=limits)
            if not measured["nonzero_samples"]:
                raise MediaError("NARRATION_EMPTY", "A planned narration artifact contains only silence.")
            if measured["clipped_samples"]:
                raise MediaError("NARRATION_CLIPPED", "The source narration contains clipped PCM samples.")
            gain = min(1.0, 27852 / measured["peak_sample"])
            gains.append({"asset_id": entry["asset_id"], "gain": round(gain, 8)})
            normalized = directory / f"normalized_{index:03}.wav"
            start, end = entry["source_in_sample"], entry["source_in_sample"] + entry["sample_count"]
            runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-threads", "1", "-filter_threads", "1",
                "-protocol_whitelist", "file", "-f", "wav", "-i", str(source_path), "-vn",
                "-af", f"atrim=start_sample={start}:end_sample={end},asetpts=PTS-STARTPTS,aresample=48000:async=0,volume={gain:.8f}",
                "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", "-f", "wav", str(normalized)], cwd=directory, timeout=30,
                file_limit=limits.max_temporary_bytes)
            normalized_meta = probe_audio(normalized, limits=limits)
            window = entry["duration_frames"] * SAMPLES_PER_FRAME
            if normalized_meta["sample_count"] > window or window - normalized_meta["sample_count"] > SAMPLES_PER_FRAME:
                raise MediaError("AUDIO_WINDOW_MISMATCH", "Measured narration cannot fit its pinned placement without a timing edit.")
            with wave.open(str(normalized), "rb") as source:
                pcm = source.readframes(normalized_meta["sample_count"])
            normalized.unlink()
            offset = entry["start_frame"] * SAMPLES_PER_FRAME * 4
            if not 0 <= offset <= len(signal) or offset + len(pcm) > len(signal):
                raise MediaError("AUDIO_WINDOW_MISMATCH", "The measured narration exceeds the output PCM window.")
            signal[offset:offset + len(pcm)] = pcm
            if ((normalized_meta["sample_rate"], normalized_meta["channels"], normalized_meta["sample_width"])
                    != (SAMPLE_RATE, 2, 2) or len(pcm) != 4 * normalized_meta["sample_count"]):
                raise MediaError("MIX_AUDIO_PROFILE", "The normalized stereo samples could not be verified.")
            prepared[entry["id"]] = (asset.revision_id, asset.provenance, normalized_meta["sample_count"])
        quiet_evidence = taper_render_quiet_joins(timeline, signal, prepared, cancelled=runner.cancelled)
        if runner.cancelled():
            raise MediaError("MEDIA_CANCELLED", "The local mix was cancelled before completion.")
        mixed = directory / "mix.wav"
        with wave.open(str(mixed), "wb") as output:
            output.setparams((2, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            output.writeframes(signal)
        metadata = probe_audio(mixed, limits=limits)
        metadata.update(mix_version="cutline.mix.quiet-joins.v1", native_audio_policy="mute_all", gains=gains,
            loudness_assessment="not_performed", peak_ceiling_dbfs=-1.4)
        metadata["quiet_join_mix"] = quiet_evidence
        publish_new(mixed, destination)
    return metadata
