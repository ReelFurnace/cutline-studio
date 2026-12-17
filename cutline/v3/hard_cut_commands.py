"""Static #86 fixed-profile command recipe; contains no executor or route."""
from dataclasses import asdict, dataclass
import hashlib
from math import lcm

from .execution import canonical
from .measured_edit import FPS
from .measured_render_plan import (MAX_PROGRAM_FRAMES, _PRIVATE_LONG_MAX_FRAMES,
                                   _plan_private_long_silent_render, plan_measured_render)
from .media_probe import DEFAULT_LIMITS, MediaError, MediaLimits


COMMAND_PROFILE = "offline-vertical-hard-cut-argv-v1"
_PRIVATE_LONG_COMMAND_PROFILE = "offline-vertical-private-silent-61s-hard-cut-argv-v2"
_PRIVATE_LONG_EXACT_MOVIE_PROFILE = "offline-vertical-private-silent-61s-exact-movie-argv-v3"
_VIDEO_TRACK_TIMESCALE = 15_360
_AAC_SAMPLE_RATE = 48_000
_LEGACY_MOVIE_TIMESCALE = 1_000
_EXACT_MOVIE_TIMESCALE = lcm(_VIDEO_TRACK_TIMESCALE, _AAC_SAMPLE_RATE)
_PRIVATE_LONG_JOIN_NAME = "normalized.ffconcat"
_PRIVATE_LONG_JOIN_LIMIT = 1_024
_PRIVATE_LONG_MUX_SETUP_SECONDS = 20
_PRIVATE_LONG_MUX_FRAMES_PER_SECOND = 15


@dataclass(frozen=True)
class InputSlot:
    name: str
    revision_id: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class Command:
    # argv excludes the executable. A future caller must use ToolRunner,
    # a verified private cwd, and the document's stricter stage envelopes.
    argv: tuple[str, ...]
    output_name: str
    expected_video_frames: int
    timeout_seconds: int
    file_limit_bytes: int


@dataclass(frozen=True)
class MixWindow:
    kind: str
    snapshot_name: str | None
    program_samples: tuple[int, int]
    native_samples_and_rate: tuple[int, int, int] | None


@dataclass(frozen=True)
class HardCutRecipe:
    profile: str
    measured_render_plan_sha256: str
    inputs: tuple[InputSlot, ...]
    normalize: tuple[Command, ...]
    mix_output_name: str
    mix_windows: tuple[MixWindow, ...]
    planned_audio_samples: int
    mix_output_limit_bytes: int
    resampled_take_limit_bytes: int
    verification_pcm_limit_bytes: int
    mux: Command
    total_scratch_bytes: int
    minimum_free_bytes: int
    operation_timeout_seconds: int
    media_limits: MediaLimits

    @property
    def sha256(self):
        return hashlib.sha256(canonical(asdict(self)).encode("utf-8")).hexdigest()


def _mov_input(name, threads):
    return ("-threads", threads, "-err_detect", "explode", "-protocol_whitelist", "file",
            "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0", "-i", name)


def _video_encoder(threads, quality):
    return ("-c:v", "libx264", "-preset", "ultrafast", "-crf", quality, "-pix_fmt", "yuv420p", "-bf", "0",
            "-threads:v", threads, "-fps_mode:v", "passthrough", "-enc_time_base:v", "1:30",
            "-video_track_timescale", str(_VIDEO_TRACK_TIMESCALE))


def plan_hard_cuts(edit, *, revision_sizes, limits=DEFAULT_LIMITS):
    """Build from a scoped reopened edit, not externally supplied argv, JSON or paths.

    This function resolves no paths, creates no files and invokes no programs.
    Its digest is identity only, not a grant to render, approve or publish.
    """
    measured = plan_measured_render(edit, revision_sizes=revision_sizes, limits=limits)
    return _hard_cut_commands(measured, limits, COMMAND_PROFILE)


def _private_long_profile_for_frames(frames):
    if type(frames) is not int or not MAX_PROGRAM_FRAMES < frames <= _PRIVATE_LONG_MAX_FRAMES:
        return None
    if frames * _LEGACY_MOVIE_TIMESCALE % FPS:
        return _PRIVATE_LONG_EXACT_MOVIE_PROFILE
    return _PRIVATE_LONG_COMMAND_PROFILE


def _plan_private_long_silent_hard_cuts(edit, *, revision_sizes, limits=DEFAULT_LIMITS):
    measured = _plan_private_long_silent_render(edit, revision_sizes=revision_sizes, limits=limits)
    return _hard_cut_commands(measured, limits, _PRIVATE_LONG_COMMAND_PROFILE)


def _hard_cut_commands(measured, limits, command_profile):
    data = measured.to_dict()
    segments = data["normalize"]
    if not 2 <= len(segments) <= 5 or any(join["kind"] != "cut" or join["overlap_frames"] for join in data["joins"]):
        raise MediaError("HARD_CUT_PROFILE", "The first fixed profile requires two to five video placements with no overlap.",
                         "Keep this edit for a compatible renderer rather than dropping a transition.")
    resources, output = data["resources"], data["output"]
    stages = resources["stages_bytes"]
    threads = str(limits.threads)
    common = ("-nostdin", "-v", "error", "-n", "-xerror", "-filter_threads", "1")
    snapshots = tuple(InputSlot(
        f"source_{source['slot']:03d}.{'mp4' if source['kind'] == 'video' else 'wav'}",
        source["revision_id"], source["sha256"], source["size_bytes"],
    ) for source in data["source_slots"])
    normalize = []
    for segment, cap in zip(segments, stages["normalized_segment_caps"], strict=True):
        n = segment["slot"]
        name = f"normalized_{n:03d}.mp4"
        start, end = segment["source_frames_at_output_rate"]
        frames = segment["expected_frames"]
        filters = ("setpts=PTS-STARTPTS,fps=30:start_time=0:round=near,"
                   f"trim=start_frame={start}:end_frame={end},settb=1/30,setpts=N,"
                   "scale=720:1280:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                   "pad=720:1280:(ow-iw)/2:(oh-ih)/2:black,setsar=1,format=yuv420p")
        argv = (*common, *_mov_input(snapshots[segment["source_slot"]].name, threads),
                "-map", "0:v:0", "-an", "-sn", "-dn", "-vf", filters, "-frames:v", str(frames),
                *_video_encoder(threads, "18"), "-map_metadata", "-1", "-map_chapters", "-1",
                "-f", "mp4", name)
        normalize.append(Command(argv, name, frames, segment["timeout_seconds"], cap))

    mix_windows = tuple(MixWindow(row["kind"],
        None if row["source_slot"] is None else snapshots[row["source_slot"]].name,
        tuple(row["program_samples"]), None if row["native_samples_and_rate"] is None else tuple(row["native_samples_and_rate"]))
        for row in data["audio"])
    audio_name, candidate = "mixed.wav", "candidate.mp4"
    video_inputs = tuple(arg for command in normalize for arg in _mov_input(command.output_name, threads))
    count = len(normalize)
    # Use a video-only filter join and reconstruct the zero-origin 30fps PTS
    # from ordinal frames. Never mix audio per clip or use concat's mixed
    # stream duration/rounding to move a speech/caption window.
    zero = "".join(f"[{i}:v:0]setpts=PTS-STARTPTS[v{i}];" for i in range(count))
    labels = "".join(f"[v{i}]" for i in range(count))
    join = f"{zero}{labels}concat=n={count}:v=1:a=0,settb=1/30,setpts=N[outv]"
    wav_input = ("-threads", threads, "-err_detect", "explode", "-protocol_whitelist", "file", "-f", "wav", "-i", audio_name)
    frames = output["duration_frames"]
    result_profile, movie_clock = command_profile, ()
    if command_profile == _PRIVATE_LONG_COMMAND_PROFILE:
        result_profile = _private_long_profile_for_frames(frames)
        if result_profile is None:
            raise MediaError("HARD_CUT_PROFILE", "The exact private long program is outside the supported clock range.")
        if result_profile == _PRIVATE_LONG_EXACT_MOVIE_PROFILE:
            # A fractional-millisecond program and AAC priming must be
            # representable without rounding into/out of the MP4 edit list.
            # Keep previously representable long recipes byte-identical.
            movie_clock = ("-movie_timescale", str(_EXACT_MOVIE_TIMESCALE))
        # Read encoder-owned normalized video sequentially, not through a
        # filter for every simultaneously open decoder. The manifest is a
        # bounded, verified private alias list written by the scoped executor.
        # Nothing in file metadata is allowed to set the program's clock.
        joined_input = ("-threads", threads, "-err_detect", "explode", "-protocol_whitelist", "file",
                        "-format_whitelist", "concat,mov", "-f", "concat", "-safe", "1",
                        "-auto_convert", "1", "-i", _PRIVATE_LONG_JOIN_NAME)
        joined_mapping = ("-map", "0:v:0", "-vf", "settb=1/30,setpts=N", "-map", "1:a:0")
        selected = (*joined_input, *wav_input, *joined_mapping)
        # Fixed launch/flush allowance plus one second per 15 program frames
        # for the reviewed local decode/re-encode. Inherited ceilings still
        # clamp the child command and the one shared wall deadline.
        timeout = _PRIVATE_LONG_MUX_SETUP_SECONDS + (
            frames + _PRIVATE_LONG_MUX_FRAMES_PER_SECOND - 1) // _PRIVATE_LONG_MUX_FRAMES_PER_SECOND
    else:
        selected = ("-filter_complex_threads", "1", *video_inputs, *wav_input,
                    "-filter_complex", join, "-map", "[outv]", "-map", f"{count}:a:0")
        timeout = 120
    args = (*common, *selected, "-sn", "-dn",
            *_video_encoder(threads, "23"), "-c:a", "aac", "-b:a", "128k", "-ar", str(_AAC_SAMPLE_RATE), "-ac", "2",
            "-map_metadata", "-1", "-map_chapters", "-1", *movie_clock, "-movflags", "+faststart", "-f", "mp4", candidate)
    mux = Command(args, candidate, frames,
                  min(timeout, resources["process_timeout_seconds"]), stages["candidate_mp4"])
    return HardCutRecipe(result_profile, measured.digest, snapshots, tuple(normalize), audio_name, mix_windows,
                         output["planned_audio_samples"], stages["mixed_pcm"], stages["resampled_pcm"],
                         stages["decoded_verification_pcm"], mux, resources["reserved_scratch_bytes"],
                         resources["minimum_free_bytes"], resources["operation_timeout_seconds"], limits)
