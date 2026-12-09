"""Bounded local media tools and byte-derived measurements; no remote import."""
from __future__ import annotations

import array
from dataclasses import dataclass
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import time
import wave


class MediaError(ValueError):
    """Safe constants only: never expose child stderr, secrets or private paths."""
    def __init__(self, code, message, action="Inspect the local artifact or revise the plan."):
        self.code, self.message, self.action = code, message, action
        super().__init__(message)

    def to_dict(self):
        return {"code": self.code, "message": self.message, "action": self.action}


@dataclass(frozen=True)
class MediaLimits:
    max_input_bytes: int = 134_217_728
    max_output_bytes: int = 268_435_456
    max_temporary_bytes: int = 536_870_912
    max_tool_output_bytes: int = 1_048_576
    max_memory_bytes: int = 2_147_483_648
    max_duration_seconds: int = 60
    max_width: int = 4096
    max_height: int = 4096
    max_pixels: int = 8_388_608
    max_fps: int = 120
    max_frames: int = 7200
    max_process_seconds: int = 180
    max_operation_seconds: int = 300
    min_free_bytes: int = 67_108_864
    threads: int = 2


DEFAULT_LIMITS = MediaLimits()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1_048_576), b""):
            digest.update(block)
    return digest.hexdigest()


def local_file(path, *, limits=DEFAULT_LIMITS):
    if not isinstance(path, Path):
        raise MediaError("LOCAL_PATH_REQUIRED", "Only an internal local Path is supported; remote import is disabled.")
    try:
        path = path.absolute()
        if path != path.resolve(strict=True):
            raise MediaError("MEDIA_PATH", "Symlinked or noncanonical media paths are unsupported.")
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limits.max_input_bytes:
            raise MediaError("MEDIA_SIZE", "The media file is empty, nonregular or exceeds the byte limit.")
        return path
    except OSError:
        raise MediaError("MEDIA_UNAVAILABLE", "A required local media artifact is unavailable.") from None


class ToolRunner:
    """Bounded pipes and wall/CPU/memory/file limits, without shell or preexec_fn."""
    def __init__(self, *, limits=DEFAULT_LIMITS, cancelled=None):
        self.limits, self.cancelled = limits, cancelled or (lambda: False)
        self.deadline = time.monotonic() + limits.max_operation_seconds

    def run(self, tool, args, *, cwd, timeout=60, output_limit=None, file_limit=None):
        if tool not in ("ffmpeg", "ffprobe"):
            raise MediaError("TOOL_POLICY", "The requested media tool is unsupported.")
        executable, limiter = shutil.which(tool), shutil.which("prlimit")
        if not executable or not limiter:
            raise MediaError("TOOL_UNAVAILABLE", "FFmpeg, FFprobe and prlimit must be installed.")
        if len(args) > 1024 or sum(len(str(arg)) for arg in args) > 65_536:
            raise MediaError("TOOL_ARGUMENT_LIMIT", "The media command exceeds its resource envelope.")
        timeout = min(float(timeout), self.limits.max_process_seconds, self.deadline - time.monotonic())
        if not math.isfinite(timeout) or timeout <= 0:
            raise MediaError("MEDIA_TIMEOUT", "The media operation exhausted its bounded runtime.")
        maximum = min(output_limit or self.limits.max_tool_output_bytes, self.limits.max_tool_output_bytes)
        maximum_file = self.limits.max_output_bytes if file_limit is None else min(self.limits.max_output_bytes, file_limit)
        if type(maximum_file) is not int or maximum_file <= 0:
            raise MediaError("TEMPORARY_LIMIT", "The media operation exhausted its temporary storage budget.")
        command = [limiter, f"--as={self.limits.max_memory_bytes}",
                   f"--fsize={maximum_file}", f"--cpu={math.ceil(timeout) + 2}",
                   "--nofile=128", "--", executable, *map(str, args)]
        if self.cancelled():
            raise MediaError("MEDIA_CANCELLED", "The local media operation was cancelled.")
        started = time.monotonic()
        try:
            process = subprocess.Popen(command, cwd=str(cwd), stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env={"PATH": os.defpath, "LANG": "C", "LC_ALL": "C"}, start_new_session=True)
        except OSError:
            raise MediaError("TOOL_START_FAILED", "A required media process could not be started.") from None
        output = {"stdout": bytearray(), "stderr": bytearray()}
        try:
            with selectors.DefaultSelector() as selector:
                for name in output:
                    stream = getattr(process, name)
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, name)
                while selector.get_map():
                    if self.cancelled():
                        raise MediaError("MEDIA_CANCELLED", "The local media operation was cancelled.")
                    if time.monotonic() - started > timeout:
                        raise MediaError("MEDIA_TIMEOUT", "The local media operation exceeded its bounded runtime.")
                    for key, _ in selector.select(0.1):
                        block = os.read(key.fileobj.fileno(), 65_536)
                        if not block:
                            selector.unregister(key.fileobj)
                            continue
                        output[key.data].extend(block)
                        if sum(map(len, output.values())) > maximum:
                            raise MediaError("TOOL_OUTPUT_LIMIT", "The media process emitted excessive diagnostics or data.")
            process.wait(timeout=max(0.1, timeout - (time.monotonic() - started)))
            if process.returncode or output["stderr"].strip():
                raise MediaError("MEDIA_TOOL_FAILED", "The media decoder or renderer rejected the local artifact.")
            return bytes(output["stdout"])
        except subprocess.TimeoutExpired:
            raise MediaError("MEDIA_TIMEOUT", "The local media operation exceeded its bounded runtime.") from None
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.wait()
            process.stdout.close()
            process.stderr.close()


def _fraction(value):
    try:
        result = Fraction(str(value))
        if result <= 0 or result.numerator > 10**12 or result.denominator > 10**12:
            raise ValueError()
        return result
    except (ValueError, ZeroDivisionError, TypeError):
        raise MediaError("MEDIA_TIMING", "The source has unsupported or missing rational timing.") from None


def probe_video(path, *, runner=None, limits=DEFAULT_LIMITS):
    runner = runner or ToolRunner(limits=limits)
    path = local_file(path, limits=limits)
    with path.open("rb") as handle:
        if handle.read(12)[4:8] != b"ftyp":
            raise MediaError("VIDEO_CONTAINER", "Only supported MP4 video files are accepted.")
    options = ["-v", "error", "-threads", str(limits.threads), "-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]
    raw = runner.run("ffprobe", [*options, "-show_entries",
        "format=format_name:stream=codec_name,codec_type,width,height,r_frame_rate,avg_frame_rate,time_base,duration_ts,sample_rate,channels",
        "-of", "json", str(path)], cwd=path.parent, timeout=20)
    try:
        streams = json.loads(raw)["streams"]
        videos = [s for s in streams if s["codec_type"] == "video"]
        audios = [s for s in streams if s["codec_type"] == "audio"]
        if len(videos) != 1 or len(audios) > 1 or len(streams) != len(videos) + len(audios):
            raise MediaError("VIDEO_STREAMS", "The video has an unsupported stream layout.")
        video = videos[0]
        width, height = video["width"], video["height"]
        if video["codec_name"] != "h264" or any(a["codec_name"] != "aac" for a in audios):
            raise MediaError("VIDEO_CODEC", "The offline video profile supports H.264 and optional AAC only.")
        if not 1 <= width <= limits.max_width or not 1 <= height <= limits.max_height or width * height > limits.max_pixels:
            raise MediaError("VIDEO_DIMENSIONS", "The video dimensions exceed the media resource envelope.")
        fps, average = _fraction(video["r_frame_rate"]), _fraction(video["avg_frame_rate"])
        if fps != average or fps > limits.max_fps:
            raise MediaError("VIDEO_RATE", "Variable or excessive input frame rates are not supported by this profile.")
        timebase = _fraction(video["time_base"])
        duration = int(video["duration_ts"]) * timebase
        if not 0 < duration <= limits.max_duration_seconds:
            raise MediaError("VIDEO_DURATION", "The video duration exceeds the supported media envelope.")
        frames = json.loads(runner.run("ffprobe", [*options, "-select_streams", "v:0", "-show_frames",
            "-show_entries", "frame=best_effort_timestamp", "-of", "json", str(path)],
            cwd=path.parent, timeout=min(120, 20 + int(duration) * 2)))["frames"]
        if not 0 < len(frames) <= limits.max_frames:
            raise MediaError("VIDEO_FRAME_COUNT", "The decoded frame count is invalid or excessive.")
        stamps = [int(frame["best_effort_timestamp"]) * timebase for frame in frames]
        if any(b <= a or abs((b - a) - 1 / fps) >= timebase for a, b in zip(stamps, stamps[1:])):
            raise MediaError("VIDEO_TIMESTAMPS", "The source contains variable, missing or discontinuous frame timestamps.")
        measured = Fraction(len(frames), 1) / fps
        if abs(measured - duration) >= timebase:
            raise MediaError("VIDEO_DURATION", "Container duration disagrees with decoded frame coverage.")
        result = {"width": width, "height": height, "fps_num": fps.numerator, "fps_den": fps.denominator,
            "frame_count": len(frames), "duration_num": measured.numerator, "duration_den": measured.denominator,
            "codec": "h264", "native_audio_streams": len(audios), "decode_complete": True}
        if audios:
            result.update(audio_sample_rate=int(audios[0]["sample_rate"]), audio_channels=int(audios[0]["channels"]))
        return result
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, MediaError):
            raise
        raise MediaError("VIDEO_METADATA", "The decoded video metadata is malformed or incomplete.") from None


def probe_audio(path, *, limits=DEFAULT_LIMITS, duration_tolerance_samples=0):
    path = local_file(path, limits=limits)
    count, peak, energy, nonzero, clipped = 0, 0, 0, 0, 0
    try:
        with wave.open(str(path), "rb") as source:
            rate, channels, width, declared = source.getframerate(), source.getnchannels(), source.getsampwidth(), source.getnframes()
            if source.getcomptype() != "NONE" or width != 2 or channels not in (1, 2) or rate not in (8000, 16000, 22050, 24000, 32000, 44100, 48000, 96000):
                raise MediaError("AUDIO_FORMAT", "Only bounded mono/stereo 16-bit PCM WAV is supported.")
            if not 0 < declared <= rate * limits.max_duration_seconds + duration_tolerance_samples:
                raise MediaError("AUDIO_DURATION", "The narration length exceeds the supported media envelope.")
            while block := source.readframes(8192):
                if len(block) % (channels * width):
                    raise MediaError("AUDIO_TRUNCATED", "The PCM audio ends inside a sample frame.")
                samples = array.array("h", block)
                if sys.byteorder != "little":
                    samples.byteswap()
                count += len(samples) // channels
                peak = max(peak, max(map(abs, samples), default=0))
                energy += sum(sample * sample for sample in samples)
                nonzero += sum(sample != 0 for sample in samples)
                clipped += sum(abs(sample) >= 32767 for sample in samples)
            if count != declared:
                raise MediaError("AUDIO_TRUNCATED", "The PCM audio is shorter than its declared sample count.")
        return {"sample_rate": rate, "sample_count": count, "channels": channels, "sample_width": width,
            "peak_sample": peak, "rms_sample": round(math.sqrt(energy / (count * channels)), 3),
            "nonzero_samples": nonzero, "clipped_samples": clipped, "decode_complete": True}
    except (wave.Error, EOFError, OSError):
        raise MediaError("AUDIO_DECODE", "The local audio is not a complete supported PCM WAV.") from None


def publish_new(source, destination):
    """Atomic no-clobber completion; worker ingests a new immutable revision."""
    destination = Path(destination)
    if destination.parent.absolute() != destination.parent.resolve(strict=True):
        raise MediaError("OUTPUT_PATH", "The output directory is not canonical.")
    try:
        with source.open("rb") as handle:
            os.fsync(handle.fileno())
        os.link(source, destination)
        descriptor = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except FileExistsError:
        raise MediaError("OUTPUT_EXISTS", "An existing output cannot be overwritten.") from None
    except OSError:
        raise MediaError("OUTPUT_PUBLISH", "The validated output could not be atomically published.") from None


def disk_preflight(directory, *, required_bytes=0, limits=DEFAULT_LIMITS):
    try:
        if shutil.disk_usage(directory).free < limits.min_free_bytes + required_bytes:
            raise MediaError("MEDIA_DISK_SPACE", "Insufficient free disk space for the bounded local render.")
    except OSError:
        raise MediaError("MEDIA_DISK_SPACE", "The local render volume is unavailable.") from None


def preflight_tools(runner, directory, *, synthesis=False, generator=False):
    """Check the installed binary's actual filters/codecs before media work."""
    def names(flag):
        output = runner.run("ffmpeg", ["-v", "error", flag], cwd=directory, timeout=10).decode("utf-8", errors="strict")
        return {parts[1] for line in output.splitlines() if len(parts := line.split()) >= 2}
    filters = {"fps", "trim", "setpts", "scale", "pad", "setsar", "format", "aresample", "atrim", "asetpts", "volume"}
    if synthesis:
        filters.add("flite")
    if generator:
        filters.update(("testsrc2", "hue", "sine"))
    if not filters <= names("-filters") or not {"libx264", "aac", "pcm_s16le"} <= names("-encoders"):
        raise MediaError("TOOL_CAPABILITY", "The installed FFmpeg lacks a required filter or codec.")
    return runner.run("ffmpeg", ["-version"], cwd=directory, timeout=10).decode().splitlines()[0]
