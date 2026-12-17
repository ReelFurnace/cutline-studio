"""Pure private #87 interpretation of exact decoded AAC clock observations.

The future owner obtains all bytes inside one sealed native attempt. Inputs to
this arithmetic checker are not a decoder, authorization or candidate binding.
"""
from dataclasses import dataclass
import hashlib
import json
import re
import struct

from .hard_cut_normalized_evidence import SealedIntermediate
from .media_probe import MediaError


_RATE = 48_000
_CHANNELS = 2
_PCM_FRAME_BYTES = 4
_MAX_PROBE_BYTES = 1_048_576
_MAX_DECODED_SAMPLES = 1_800 * 1_600 + 1_024
_MAX_PCM_BYTES = _MAX_DECODED_SAMPLES * _PCM_FRAME_BYTES
_MAX_FRAME_ROWS = 4_096
_MAX_AAC_FRAME_SAMPLES = 1_024
_S64_LO = -(1 << 63)
_S64_HI = (1 << 63) - 1
_DECIMAL = re.compile(r"(?:0|-?[1-9][0-9]{0,18})\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_PROBE_STREAM = frozenset(("index", "codec_type", "codec_name", "sample_rate", "channels", "time_base"))
_PROBE_FRAME = frozenset(("media_type", "stream_index", "pts", "nb_samples"))


@dataclass(frozen=True)
class PrivateDecodedAudioClock:
    """Measured numeric facts only; #87 separately binds expected coverage."""

    audio_codec: str
    audio_rate: int
    audio_channels: int
    audio_first_sample: int
    audio_clock: str
    audio_samples: int
    decoded_pcm_sha256: str
    decoded_peak: int


def _hold(code, message):
    raise MediaError(code, message,
                     "Use complete post-edit-list decoded observations of the same private candidate.")


def _integer(value):
    """Parse ffprobe's integer or ASCII integer string, never a guessed clock."""
    if type(value) is str:
        if len(value) > 20 or not _DECIMAL.fullmatch(value):
            raise ValueError()
        value = int(value)
    if type(value) is not int or not _S64_LO <= value <= _S64_HI:
        raise ValueError()
    return value


def _object(pairs):
    item = {}
    for key, value in pairs:
        if key in item:
            raise ValueError()
        item[key] = value
    return item


def _not_integer(_):
    raise ValueError()


def _probe_stream(payload):
    try:
        data = json.loads(payload.decode("utf-8", "strict"), object_pairs_hook=_object,
                          parse_int=_integer, parse_float=_not_integer, parse_constant=_not_integer)
        required, empty_wrappers = {"streams", "frames"}, {"programs", "stream_groups"}
        if (type(data) is not dict or not required <= data.keys()
                or set(data) - required - empty_wrappers
                or any(data[key] != [] for key in empty_wrappers & data.keys())):
            raise ValueError()
        streams, frames = data["streams"], data["frames"]
        if type(streams) is not list or len(streams) != 1 or type(frames) is not list or not 0 < len(frames) <= _MAX_FRAME_ROWS:
            raise ValueError()
        stream = streams[0]
        if type(stream) is not dict or stream.keys() != _PROBE_STREAM:
            raise ValueError()
        index = _integer(stream["index"])
        if not 0 <= index <= 127:
            raise ValueError()
        rate, channels = _integer(stream["sample_rate"]), _integer(stream["channels"])
        if (stream["codec_type"], stream["codec_name"], stream["time_base"], rate, channels) != (
                "audio", "aac", "1/48000", _RATE, _CHANNELS):
            _hold("FINAL_AUDIO_CLOCK_PROFILE", "The selected stream is not AAC 48 kHz stereo on a sample clock.")
        return index, frames
    except MediaError:
        raise
    except (ValueError, RecursionError):
        _hold("FINAL_AUDIO_CLOCK_UNAVAILABLE", "A complete decoded audio stream and frame inventory is required.")


def _frame_clock(index, frames):
    first, end, total, continuous = None, None, 0, True
    for frame in frames:
        try:
            if (type(frame) is not dict or not _PROBE_FRAME <= frame.keys()
                    or set(frame) - _PROBE_FRAME - {"best_effort_timestamp"}
                    or frame["media_type"] != "audio" or _integer(frame["stream_index"]) != index):
                raise ValueError()
            pts, count = _integer(frame["pts"]), _integer(frame["nb_samples"])
            if (not 1 <= count <= _MAX_AAC_FRAME_SAMPLES
                    or not -_MAX_DECODED_SAMPLES <= pts <= _MAX_DECODED_SAMPLES
                    or ("best_effort_timestamp" in frame and _integer(frame["best_effort_timestamp"]) != pts)):
                raise ValueError()
        except ValueError:
            _hold("FINAL_AUDIO_CLOCK_UNAVAILABLE", "A selected decoded frame lacks reliable integer audio timing.")
        if first is None:
            first = pts
            continuous = pts == 0
        else:
            continuous = continuous and pts == end
        end = pts + count
        total += count
        if end > _MAX_DECODED_SAMPLES or total > _MAX_DECODED_SAMPLES:
            _hold("FINAL_AUDIO_CLOCK_SIZE", "Decoded audio exceeds the private fixture observation envelope.")
    return first, total, "continuous" if continuous else "discontinuous"


def observe_private_decoded_audio_clock(probe_json, decoded_pcm, *, sealed_pcm, probe_limit_bytes, pcm_limit_bytes):
    """Check already-obtained native frames and sealed strict raw stereo s16le.

    Requires decoded frame PTS, observed after MOV edit lists and AAC priming;
    a future native caller must arrange that independently. No packet timings,
    stream start/duration, sorting, dropping priming frames, or guessed PTS.
    Exact digest/count and peak supplement the sample-clock facts. The
    comparator still checks planned coverage, AAC-tail policy, clipping and
    waveform separately. This function does not measure ownership or same-file
    custody, and is not wired into a tool, route, or worker.
    """
    if (type(probe_limit_bytes) is not int or not 0 < probe_limit_bytes <= _MAX_PROBE_BYTES
            or type(pcm_limit_bytes) is not int or not 0 < pcm_limit_bytes <= _MAX_PCM_BYTES):
        _hold("FINAL_AUDIO_CLOCK_SIZE", "The observation resource limits are missing or outside the fixture envelope.")
    if type(probe_json) is not bytes or not 0 < len(probe_json) <= probe_limit_bytes:
        _hold("FINAL_AUDIO_CLOCK_SIZE", "The decoded audio probe is empty or exceeds its byte envelope.")
    if (type(decoded_pcm) is not bytes or not 0 < len(decoded_pcm) <= pcm_limit_bytes
            or len(decoded_pcm) % _PCM_FRAME_BYTES):
        _hold("FINAL_AUDIO_PCM_UNAVAILABLE", "The decoded soundtrack is not complete interleaved stereo s16 PCM.")
    if (type(sealed_pcm) is not SealedIntermediate or type(sealed_pcm.alias) is not str
            or sealed_pcm.alias != "verified.pcm"
            or type(sealed_pcm.size_bytes) is not int or sealed_pcm.size_bytes != len(decoded_pcm)
            or type(sealed_pcm.sha256) is not str or not _SHA.fullmatch(sealed_pcm.sha256)):
        _hold("FINAL_AUDIO_PCM_BINDING", "The retained raw PCM does not match its strict private decode seal.")
    index, frames = _probe_stream(probe_json)
    first, total, status = _frame_clock(index, frames)
    if total * _PCM_FRAME_BYTES != len(decoded_pcm):
        _hold("FINAL_AUDIO_PCM_COUNT", "Decoded audio frame samples disagree with the exact sealed byte extent.")
    digest = hashlib.sha256(decoded_pcm).hexdigest()
    if digest != sealed_pcm.sha256:
        _hold("FINAL_AUDIO_PCM_BINDING", "The retained raw PCM does not match its strict private decode seal.")
    peak = max(abs(sample) for (sample,) in struct.iter_unpack("<h", decoded_pcm))
    return PrivateDecodedAudioClock("aac", _RATE, _CHANNELS, first, status, total, digest, peak)
