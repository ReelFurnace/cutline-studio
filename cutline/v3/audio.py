"""Independent local utterances and measured PCM mixing, separate from cuts."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import tempfile
import wave

from .media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, disk_preflight, preflight_tools, probe_audio, publish_new


SAMPLE_RATE = 48_000
SAMPLES_PER_FRAME = 1_600
VOICE = "offline-flite-slt"


def _pcm_budget(size, limits, *, retained=0):
    if size > limits.max_output_bytes:
        raise MediaError("OUTPUT_LIMIT", "The PCM artifact exceeds its configured file size limit.")
    if size + retained > limits.max_temporary_bytes:
        raise MediaError("TEMPORARY_LIMIT", "The PCM operation exceeds its aggregate temporary storage budget.")


def utterances(text):
    """Conservative sentence boundaries; never split using a visual shot count."""
    if not isinstance(text, str) or not text.strip() or "\x00" in text:
        raise MediaError("SPEECH_TEXT", "Narration requires bounded nonempty text.")
    try:
        if len(text.encode("utf-8")) > 4096:
            raise MediaError("SPEECH_TEXT", "The local synthesis text exceeds its supported bound.")
    except UnicodeError:
        raise MediaError("SPEECH_TEXT", "Narration must contain valid Unicode.") from None
    parts, start = [], 0
    for match in re.finditer(r"[.!?](?:[\"'”’])?\s+", text):
        prefix = text[start:match.start() + 1].strip()
        last = prefix.rsplit(" ", 1)[-1].casefold()
        if last in {"dr.", "mr.", "mrs.", "ms.", "prof.", "e.g.", "i.e.", "vs."} or re.fullmatch(r"[a-z]\.", last):
            continue
        parts.append(text[start:match.end()].strip())
        start = match.end()
    if text[start:].strip():
        parts.append(text[start:].strip())
    if len(parts) > 32:
        raise MediaError("UTTERANCE_LIMIT", "The local narration contains too many utterances.")
    return tuple(parts)


def synthesize_offline(text, destination, *, voice=VOICE, runner=None, limits=DEFAULT_LIMITS):
    """Actual local speech with measured utterance windows, never word alignment.

    Native 16 kHz PCM is retained as the primary artifact. Normalization occurs
    only in a render derivative. This local voice is synthetic fixture evidence.
    """
    if voice != VOICE:
        raise MediaError("VOICE_UNSUPPORTED", "The pinned offline voice is unsupported.")
    parts = utterances(text)
    destination = Path(destination)
    runner = runner or ToolRunner(limits=limits)
    disk_preflight(destination.parent, limits=limits)
    preflight_tools(runner, destination.parent, synthesis=True)
    cues, cursor = [], 0
    with tempfile.TemporaryDirectory(prefix="v3-speech-", dir=destination.parent) as temporary:
        directory = Path(temporary)
        combined = directory / "speech.wav"
        with wave.open(str(combined), "wb") as output:
            output.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
            for index, text_part in enumerate(parts):
                text_name = f"utterance_{index:03}.txt"
                (directory / text_name).write_text(text_part, encoding="utf-8")
                text_size = (directory / text_name).stat().st_size
                take = directory / f"utterance_{index:03}.wav"
                runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-threads", "1", "-filter_threads", "1",
                    "-f", "lavfi", "-i", f"flite=textfile={text_name}:voice=slt", "-t", "60.1",
                    "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", str(take)],
                    cwd=directory, timeout=30,
                    file_limit=limits.max_temporary_bytes - (44 + cursor * 2) - text_size)
                measured = probe_audio(take, limits=limits)
                if not measured["nonzero_samples"] or measured["clipped_samples"]:
                    raise MediaError("SPEECH_SIGNAL", "The local speech is empty or clipped.")
                pause = 3200 if index else 0
                end = cursor + pause + measured["sample_count"]
                if end > 16_000 * limits.max_duration_seconds:
                    raise MediaError("SPEECH_DURATION", "The complete local utterance exceeds the supported duration.")
                _pcm_budget(44 + end * 2, limits, retained=take.stat().st_size + text_size)
                if runner.cancelled():
                    raise MediaError("MEDIA_CANCELLED", "The local speech operation was cancelled.")
                if pause:
                    output.writeframes(b"\0\0" * pause)
                    cursor += pause
                with wave.open(str(take), "rb") as source:
                    output.writeframes(source.readframes(measured["sample_count"]))
                take.unlink()
                (directory / text_name).unlink()
                cues.append({"text": text_part, "start_sample": cursor, "end_sample": end})
                cursor = end
        metadata = probe_audio(combined, limits=limits)
        metadata.update(voice=VOICE, raw_pcm=True, normalization_applied=False, provenance="synthetic_offline",
            alignment={"schema_version": "cutline.alignment.v1", "method": "offline-flite-measured-utterances-v1",
                "precision": "utterance_window", "word_precision": False, "status": "measured_windows",
                "transcript_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "join_pause_samples": 3200, "cues": cues})
        publish_new(combined, destination)
    return metadata


def mix_audio(timeline, assets, asset_store, destination, *, runner=None, limits=DEFAULT_LIMITS,
              quiet_joins=False):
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
            if quiet_joins:
                if ((normalized_meta["sample_rate"], normalized_meta["channels"], normalized_meta["sample_width"])
                        != (SAMPLE_RATE, 2, 2) or len(pcm) != 4 * normalized_meta["sample_count"]):
                    raise MediaError("MIX_AUDIO_PROFILE", "The normalized stereo samples could not be verified.")
                prepared[entry["id"]] = (asset.revision_id, asset.provenance, normalized_meta["sample_count"])
        quiet_evidence = None
        if quiet_joins:
            from .offline_quiet_join_taper import taper_render_quiet_joins
            quiet_evidence = taper_render_quiet_joins(timeline, signal, prepared, cancelled=runner.cancelled)
        if runner.cancelled():
            raise MediaError("MEDIA_CANCELLED", "The local mix was cancelled before completion.")
        mixed = directory / "mix.wav"
        with wave.open(str(mixed), "wb") as output:
            output.setparams((2, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            output.writeframes(signal)
        metadata = probe_audio(mixed, limits=limits)
        metadata.update(mix_version="cutline.mix.v1", native_audio_policy="mute_all", gains=gains,
            loudness_assessment="not_performed", peak_ceiling_dbfs=-1.4)
        if quiet_evidence is not None:
            metadata["quiet_join_mix"] = quiet_evidence
        publish_new(mixed, destination)
    return metadata
