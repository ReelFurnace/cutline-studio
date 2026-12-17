"""Internal PCM assembly for already-authorized synthetic fixture takes."""
from dataclasses import dataclass
import hashlib
import io
import struct
import wave

from .assets import AssetRevision
from .audio import SAMPLE_RATE, SAMPLES_PER_FRAME
from .media_probe import MediaError
from .offline_mix_plan import compile_offline_mix_plan


_FRAME_BYTES = 4  # interleaved little-endian stereo s16
_PROGRAM_LIMIT = SAMPLE_RATE * 60
_SOURCE_BYTES_LIMIT = 24 * 1024 * 1024
_READ_FRAMES = 4_096


@dataclass(frozen=True)
class PreparedFixtureSpeech:
    """Internal handoff only: the scoped caller owns normalization and admission."""
    source: AssetRevision
    original_wav: bytes
    normalized_pcm_s16le: bytes
    normalized_pcm_sha256: str
    sample_rate: int
    channels: int
    sample_width_bytes: int


@dataclass(frozen=True)
class AssembledFixturePCM:
    pcm_s16le: bytes
    pcm_sha256: str
    plan_sha256: str
    samples_per_channel: int


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _verify_original(take, pin):
    asset, data = take.source, take.original_wav
    if (type(asset) is not AssetRevision or asset.asset_id != pin["asset_id"] or asset.kind != "audio"
            or asset.provenance != "synthetic_offline" or asset.revision_id != pin["revision_id"]
            or asset.sha256 != pin["sha256"] or asset.size_bytes != len(data)
            or _sha(data) != pin["sha256"]):
        raise MediaError("MIX_ASSEMBLY_SOURCE", "The complete synthetic input differs from its pinned source.")
    expected = (pin["sample_rate"], pin["channels"], pin["sample_width_bytes"], pin["samples"][1])
    try:
        with wave.open(io.BytesIO(data), "rb") as source:
            if ((source.getframerate(), source.getnchannels(), source.getsampwidth(), source.getnframes()) != expected
                    or source.getcomptype() != "NONE"):
                raise MediaError("MIX_ASSEMBLY_SOURCE", "The PCM source header differs from its measured original.")
            left = expected[3]
            while left:
                count = min(left, _READ_FRAMES)
                if len(source.readframes(count)) != count * expected[1] * expected[2]:
                    raise MediaError("MIX_ASSEMBLY_SOURCE", "The pinned PCM source does not contain its full take.")
                left -= count
    except (EOFError, OSError, wave.Error, struct.error):
        raise MediaError("MIX_ASSEMBLY_SOURCE", "The pinned original PCM is unavailable or malformed.") from None


def _verify_prepared(take, window, ceiling):
    raw = take.normalized_pcm_s16le
    start, stop = window["output_samples"]
    if ((type(take.sample_rate), type(take.channels), type(take.sample_width_bytes)) != (int, int, int)
            or (take.sample_rate, take.channels, take.sample_width_bytes) != (SAMPLE_RATE, 2, 2)
            or type(raw) is not bytes or len(raw) % _FRAME_BYTES
            or not window["resampled_count_min"] <= len(raw) // _FRAME_BYTES <= window["resampled_count_max"]
            or not 0 <= stop - start - len(raw) // _FRAME_BYTES <= SAMPLES_PER_FRAME):
        raise MediaError("MIX_ASSEMBLY_COUNT", "The prepared PCM cannot fill the exact narration window untrimmed.")
    if type(take.normalized_pcm_sha256) is not str or _sha(raw) != take.normalized_pcm_sha256:
        raise MediaError("MIX_ASSEMBLY_HASH", "The prepared PCM differs from its handoff checksum.")
    peak = max(abs(value) for (value,) in struct.iter_unpack("<h", raw))
    if not 1 < peak <= ceiling:
        raise MediaError("MIX_ASSEMBLY_SIGNAL", "The prepared narration is empty or exceeds the sample-peak ceiling.")
    return raw


def assemble_offline_fixture_pcm(timeline, prepared, *, optional_tracks=()):
    """Assemble exact PCM bytes without rendering, resampling or admitting a track.

    The trusted caller has already obtained the canonical scoped fixture timeline
    and original immutable assets, then prepared PCM using its own native worker.
    Checks below are identity, extent and handoff integrity, not proof that an
    arbitrary supplied normalization was honestly derived from the original.
    """
    plan = compile_offline_mix_plan(timeline, optional_tracks=optional_tracks)
    program = plan["program_samples_per_channel"]
    speech = {w["placement_id"]: w for w in plan["windows"] if w["kind"] == "narration"}
    if type(prepared) is not dict or len(prepared) != len(speech) or set(prepared) != set(speech):
        raise MediaError("MIX_ASSEMBLY_COVERAGE", "Supply one prepared take for each exact narration window only.")
    prepared = prepared.copy()
    if not 0 < program <= _PROGRAM_LIMIT:
        raise MediaError("MIX_ASSEMBLY_SIZE", "The offline PCM program exceeds the fixture envelope.")
    total = 0
    for take in prepared.values():
        if type(take) is not PreparedFixtureSpeech or type(take.original_wav) is not bytes:
            raise MediaError("MIX_ASSEMBLY_SOURCE", "A trusted prepared fixture take with immutable bytes is required.")
        total += len(take.original_wav)
        if total > _SOURCE_BYTES_LIMIT:
            raise MediaError("MIX_ASSEMBLY_SIZE", "The original WAV inputs exceed the fixture byte envelope.")

    # One program-sized mutable buffer, followed by a bounded immutable result.
    # No section can write to the originally zero-filled silence beyond its own take.
    signal = bytearray(program * _FRAME_BYTES)
    for placement_id, window in speech.items():
        take = prepared[placement_id]
        _verify_original(take, window["source"])
        raw = _verify_prepared(take, window, plan["gain_policy"]["sample_peak_ceiling_s16"])
        offset = window["output_samples"][0] * _FRAME_BYTES
        signal[offset:offset + len(raw)] = raw
    result = bytes(signal)
    return AssembledFixturePCM(result, _sha(result), plan["plan_sha256"], program)
