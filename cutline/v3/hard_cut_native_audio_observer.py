"""Private synthetic #87 AAC clock collection inside the owning mux context."""
import os
import stat

from .hard_cut_final_audio_clock import _MAX_PCM_BYTES, _MAX_PROBE_BYTES, observe_private_decoded_audio_clock
from .hard_cut_native_normalize import _check, _live, _sealed_bytes
from .media_probe import MediaError


_PCM_NAME = "verified.pcm"
_ENTRIES = ("stream=index,codec_type,codec_name,time_base,sample_rate,channels:"
            "frame=media_type,stream_index,pts,best_effort_timestamp,nb_samples")


def _audio_probe_args(name, threads):
    # Selecting exact entries activates the frame/stream sections. Broad
    # -show_streams/-show_frames would also enable nested unreviewed fields.
    return ["-v", "error", "-threads", str(threads), "-protocol_whitelist", "file",
            "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0",
            "-select_streams", "a:0", "-show_entries", _ENTRIES, "-of", "json=compact=1", name]


def _read_pcm(path, extent, runner):
    """Read exactly one bounded regular no-follow descriptor, with live checks."""
    _live(runner)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb", buffering=0) as source:
            info = os.fstat(source.fileno())
            _check(stat.S_ISREG(info.st_mode) and info.st_size == extent,
                   "FINAL_AUDIO_PCM_BINDING", "The private raw PCM no longer matches its sealed extent.")
            data = bytearray(extent)
            view, position = memoryview(data), 0
            while position < extent:
                _live(runner)
                size = source.readinto(view[position:min(position + 65_536, extent)])
                _check(bool(size), "FINAL_AUDIO_PCM_BINDING", "The private raw PCM is incomplete.")
                position += size
            _check(not source.read(1), "FINAL_AUDIO_PCM_BINDING", "The private raw PCM grew during observation.")
        _live(runner)
        return bytes(data)
    except OSError:
        raise MediaError("FINAL_AUDIO_PCM_BINDING", "The exact private raw PCM could not be read.") from None


def _collect_retained_aac_clock(attempt, candidate_seal, pcm_seal):
    """Use the caller-owned closed private candidate and strict decode output.

    This is not an input-path API, a receipt or a certification. The mux
    orchestration already strictly decoded the exact candidate to interleaved
    stereo s16le with this demuxer policy, without trim, rebase or resampling.
    """
    runner, recipe = attempt.runner, attempt.recipe
    limits = recipe.media_limits
    candidate = attempt.cwd / recipe.mux.output_name
    pcm = attempt.cwd / _PCM_NAME
    probe_limit = min(limits.max_tool_output_bytes, _MAX_PROBE_BYTES)
    pcm_limit = min(recipe.verification_pcm_limit_bytes, limits.max_input_bytes, limits.max_output_bytes,
                    limits.max_temporary_bytes, _MAX_PCM_BYTES)
    _check(0 < pcm_seal.size_bytes <= pcm_limit and 0 < probe_limit,
           "FINAL_AUDIO_CLOCK_SIZE", "The strict PCM and decoded clock observations exceed the local envelope.")
    # Allow for the still-live mix, mutable/immutable raw buffers and bounded
    # JSON object overhead. This is not an OS-wide Python memory guarantee.
    in_memory = (recipe.planned_audio_samples * 4 + 2 * pcm_seal.size_bytes
                 + 32 * probe_limit + 8 * 1024 * 1024)
    _check(in_memory <= limits.max_memory_bytes // 2, "FINAL_AUDIO_CLOCK_SIZE",
           "The strict decoded clock observations exceed the local assembly envelope.")

    def unchanged():
        _check(_sealed_bytes(candidate, recipe.mux.file_limit_bytes, runner) == candidate_seal,
               "FINAL_AUDIO_CANDIDATE_BYTES", "The candidate changed around decoded clock observation.")
        _check(_sealed_bytes(pcm, pcm_limit, runner) == pcm_seal,
               "FINAL_AUDIO_PCM_BINDING", "The strict PCM changed around decoded clock observation.")

    unchanged()
    # Exactly the same MOV policy as #253 strict raw decode. Select decoded
    # frames, no disabling edit lists, fallback clock or packet timestamps.
    probe = runner.run("ffprobe", _audio_probe_args(candidate.name, limits.threads),
                       cwd=attempt.cwd, timeout=45, output_limit=probe_limit)
    observed = observe_private_decoded_audio_clock(probe, _read_pcm(pcm, pcm_seal.size_bytes, runner),
        sealed_pcm=pcm_seal, probe_limit_bytes=probe_limit, pcm_limit_bytes=pcm_limit)
    unchanged()
    _live(runner)
    return observed
