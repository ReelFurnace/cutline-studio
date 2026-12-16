"""Execute the pinned fixture with local Flite; no paid retry or live adapter."""
from pathlib import Path
import tempfile
import wave

from .media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, disk_preflight, preflight_tools, probe_audio, publish_new, sha256_file
from .speech import NATIVE_RATE, VOICE, verify_speech

# Allow fixed WAV container overhead beyond the decoded PCM threshold. The
# process limit is not evidence of EOF; a file reaching it is incomplete.
_WAV_HEADER_ALLOWANCE = 4096


def _fixture_take(utterance, directory, runner, *, file_limit):
    """Run one local take and return its private path and terminal status."""
    utterance_id = utterance["utterance_id"]
    text_file = directory / (utterance_id + ".txt")
    take = directory / (utterance_id + ".wav")
    # FFmpeg receives a fixed path/voice expression, never the transcript as
    # filters, shell text or options. Input bytes preserve newlines exactly.
    text_file.write_bytes(utterance["text"].encode("utf-8"))
    try:
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-threads", "1", "-filter_threads", "1",
            "-f", "lavfi", "-i", f"flite=textfile={text_file.name}:voice=slt",
            "-ac", "1", "-ar", str(NATIVE_RATE), "-c:a", "pcm_s16le", "-f", "wav", str(take)],
            cwd=directory, timeout=30, file_limit=file_limit)
    except MediaError as error:
        if error.code == "MEDIA_TOOL_FAILED" and take.is_file() and take.stat().st_size >= file_limit:
            return take, "incomplete"
        raise
    finally:
        text_file.unlink()
    # An explicit FFmpeg duration trim could report a shortened take as
    # complete. Run to natural EOF under ToolRunner's time/CPU/file guards.
    status = "incomplete" if take.is_file() and take.stat().st_size >= file_limit else "complete"
    return take, status


def _measure_take(take, status, *, limits):
    if status == "refused":
        raise MediaError("SPEECH_REFUSED", "The pinned speech fixture refused this utterance.")
    if status == "incomplete":
        raise MediaError("SPEECH_INCOMPLETE", "The original speech take was incomplete.")
    if status != "complete":
        raise MediaError("SPEECH_MALFORMED", "The fixture take returned an unknown terminal status.")
    try:
        measured = probe_audio(take, limits=limits)
    except MediaError as error:
        if error.code in ("AUDIO_DURATION", "AUDIO_TRUNCATED"):
            raise MediaError("SPEECH_INCOMPLETE", "The speech take has no complete decoded length in the fixture envelope.") from None
        raise MediaError("SPEECH_MALFORMED", "The speech take is not a readable native PCM WAV.") from None
    if (measured["sample_rate"], measured["channels"], measured["sample_width"]) != (NATIVE_RATE, 1, 2):
        raise MediaError("SPEECH_MALFORMED", "The speech take is not in the pinned native layout.")
    if not measured["nonzero_samples"]:
        raise MediaError("SPEECH_EMPTY", "The narration take has no audible PCM signal.")
    if measured["clipped_samples"]:
        raise MediaError("SPEECH_CLIPPED", "The narration take contains clipped PCM samples.")
    return measured


def synthesize_pinned_fixture(plan, destination, *, audio_id, text, runner=None, limits=DEFAULT_LIMITS):
    """Persist native WAV samples and a measured journal for a single segment.

    No word alignment or verification that every intended word was pronounced.
    No silence is synthesized; only the frozen inter-utterance join is inserted.
    """
    plan = verify_speech(plan, audio_id=audio_id, text=text)
    if type(limits.max_duration_seconds) is not int or limits.max_duration_seconds <= 0:
        raise MediaError("SPEECH_DURATION", "A positive fixture speech resource duration is required.")
    max_samples = NATIVE_RATE * limits.max_duration_seconds
    destination = Path(destination)
    runner = runner or ToolRunner(limits=limits)
    disk_preflight(destination.parent, limits=limits)
    preflight_tools(runner, destination.parent, synthesis=True)
    cursor, takes = 0, []
    with tempfile.TemporaryDirectory(prefix="v3-pinned-speech-", dir=destination.parent) as temporary:
        directory = Path(temporary)
        combined = directory / "speech.wav"
        with wave.open(str(combined), "wb") as output:
            output.setparams((1, 2, NATIVE_RATE, 0, "NONE", "not compressed"))
            for utterance in plan["utterances"]:
                text_size = len(utterance["text"].encode("utf-8"))
                remaining = limits.max_temporary_bytes - (44 + cursor * 2) - text_size
                if remaining <= 0:
                    raise MediaError("TEMPORARY_LIMIT", "The original speech takes exceed the temporary storage envelope.")
                pause = utterance["pause_before_samples"]
                start = cursor + pause
                if start >= max_samples:
                    raise MediaError("SPEECH_DURATION", "Complete local narration exceeds the fixture resource envelope.")
                file_limit = min(remaining, limits.max_input_bytes, limits.max_output_bytes,
                                 (max_samples - start) * 2 + _WAV_HEADER_ALLOWANCE)
                if file_limit <= 44:
                    raise MediaError("OUTPUT_LIMIT", "The speech artifact exceeds its configured file size limit.")
                take, status = _fixture_take(utterance, directory, runner, file_limit=file_limit)
                measured = _measure_take(take, status, limits=limits)
                end = start + measured["sample_count"]
                combined_size = 44 + end * 2
                if end > max_samples:
                    raise MediaError("SPEECH_DURATION", "Complete local narration exceeds the fixture resource envelope.")
                if combined_size > limits.max_output_bytes or combined_size > limits.max_input_bytes:
                    raise MediaError("OUTPUT_LIMIT", "The speech artifact exceeds its configured file size limit.")
                if combined_size + take.stat().st_size > limits.max_temporary_bytes:
                    raise MediaError("TEMPORARY_LIMIT", "The speech operation exceeds its temporary storage envelope.")
                if runner.cancelled():
                    raise MediaError("MEDIA_CANCELLED", "The pinned local speech operation was cancelled.")
                output.writeframesraw(b"\0\0" * pause)
                # Copy exactly the validated native samples, not a normalized
                # or tempo-adjusted derivative. Fail closed on a short reread.
                with wave.open(str(take), "rb") as source:
                    remaining_samples = measured["sample_count"]
                    while remaining_samples:
                        count = min(remaining_samples, 8192)
                        pcm = source.readframes(count)
                        if len(pcm) != 2 * count:
                            raise MediaError("SPEECH_INCOMPLETE", "The validated native take became incomplete.")
                        output.writeframesraw(pcm)
                        remaining_samples -= count
                takes.append({"utterance_id": utterance["utterance_id"], "pause_before_samples": pause,
                    "start_sample": start, "end_sample": end, "native_sample_count": measured["sample_count"],
                    "take_sha256": sha256_file(take)})
                take.unlink()
                cursor = end
        metadata = probe_audio(combined, limits=limits)
        if runner.cancelled():
            raise MediaError("MEDIA_CANCELLED", "The pinned local speech operation was cancelled.")
        metadata.update(voice=VOICE, raw_pcm=True, normalization_applied=False, provenance="synthetic_offline",
            speech={"schema_version": plan["schema_version"], "audio_segment_id": audio_id,
                "request_sha256": plan["request_sha256"], "content_sha256": sha256_file(combined),
                "artifact_role": "raw_native_joined", "duration_num": metadata["sample_count"],
                "duration_den": metadata["sample_rate"], "utterances": takes,
                "transcript_completeness": "not_assessed"})
        publish_new(combined, destination)
    return metadata
