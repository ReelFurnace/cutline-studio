"""Pure handoff check for one sealed hard-cut normalization intermediate.

The native observer and private bytes are supplied by a future scoped executor.
There is no decoder, filesystem IO, user route, publication or authenticity
grant in this module. #87 separately checks final exports.
"""
from dataclasses import dataclass
import re

from .hard_cut_commands import (COMMAND_PROFILE, PRIVATE_DISSOLVE_PROFILE, Command, HardCutRecipe,
                                _private_long_profile_for_frames)
from .media_probe import MediaError


_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_CLOCK_HZ = 15_360
_TICKS_PER_FRAME = _CLOCK_HZ // 30
_MAX_FRAMES = 1800


@dataclass(frozen=True)
class SealedIntermediate:
    alias: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class NormalizedVideoObservation:
    inspected: SealedIntermediate
    decode_complete: bool
    codec: str
    pixel_format: str
    width_height: tuple[int, int]
    video_audio_other_streams: tuple[int, int, int]
    sample_aspect_ratio: tuple[int, int]
    time_base: tuple[int, int]
    presentation_ticks: tuple[int, ...]
    last_frame_duration_ticks: int | None


@dataclass(frozen=True)
class CheckedNormalizedSlot:
    recipe_sha256: str
    ordinal: int
    sealed: SealedIntermediate
    frames: int
    time_base: tuple[int, int]
    first_pts: int
    final_pts: int
    exclusive_end: int


def _check(condition, code, message):
    if not condition:
        raise MediaError(code, message,
                         "Verify the same private intermediate again or retry only the failed local render stage.")


def verify_normalized_slot(recipe, ordinal, *, sealed, observation):
    """Require all decoded PTS, not inferred duration/cadence or containers.

    The caller reopens the scoped measured edit, recomputes the trusted recipe,
    and supplies byte identities measured from independent verifier and mux
    snapshots of the same retained result. Equal hashes do not prove ancestry
    or authority: the open/decode and eventual mux consume those same checked
    immutable bytes in the executor's private scratch.
    """
    return _verify_normalized_slot(recipe, ordinal, sealed, observation, COMMAND_PROFILE)


def _verify_private_long_silent_slot(recipe, ordinal, *, sealed, observation):
    # The spool owner independently reconstructs and hash-checks the exact
    # recipe. Check its selected movie-clock profile against that same frame
    # plan, not against a two-profile allowlist or one individual slot length.
    # No long program length alters the individual normalized slot limits.
    invalid = "A known private long normalization recipe and exact frame plan are required."
    _check(type(recipe) is HardCutRecipe and type(recipe.mux) is Command
           and type(recipe.normalize) is tuple and all(type(stage) is Command
              and type(stage.expected_video_frames) is int and stage.expected_video_frames > 0
              for stage in recipe.normalize), "NORMALIZED_SLOT_SCOPE", invalid)
    frames = recipe.mux.expected_video_frames
    expected = _private_long_profile_for_frames(frames)
    _check(expected is not None and sum(stage.expected_video_frames for stage in recipe.normalize) == frames,
           "NORMALIZED_SLOT_SCOPE", invalid)
    return _verify_normalized_slot(recipe, ordinal, sealed, observation, expected)


def _verify_private_dissolve_slot(recipe, ordinal, *, sealed, observation):
    _check(type(recipe) is HardCutRecipe and type(recipe.mux) is Command
           and recipe.mux.expected_video_frames == 450 and type(recipe.normalize) is tuple
           and len(recipe.normalize) == 2
           and all(type(stage) is Command and stage.expected_video_frames == 230 for stage in recipe.normalize),
           "NORMALIZED_SLOT_SCOPE", "The fixed private dissolve needs two exact 230-frame normalized slots.")
    return _verify_normalized_slot(recipe, ordinal, sealed, observation, PRIVATE_DISSOLVE_PROFILE)


def _verify_normalized_slot(recipe, ordinal, sealed, observation, expected_profile):
    _check(type(recipe) is HardCutRecipe and recipe.profile == expected_profile
           and type(ordinal) is int and 0 <= ordinal < len(recipe.normalize),
           "NORMALIZED_SLOT_SCOPE", "A known normalization slot and command recipe are required.")
    stage = recipe.normalize[ordinal]
    _check(type(sealed) is SealedIntermediate and sealed.alias == stage.output_name
           and type(sealed.sha256) is str and len(sealed.sha256) == 64 and _DIGEST.fullmatch(sealed.sha256)
           and type(sealed.size_bytes) is int and 0 < sealed.size_bytes <= min(
               stage.file_limit_bytes, recipe.media_limits.max_input_bytes, recipe.media_limits.max_output_bytes),
           "NORMALIZED_SLOT_SCOPE", "The sealed intermediate does not match the slot or its resource envelope.")
    _check(type(observation) is NormalizedVideoObservation and type(observation.inspected) is SealedIntermediate
           and type(observation.inspected.size_bytes) is int and observation.inspected == sealed,
           "NORMALIZED_SLOT_BYTES", "The decode observations do not bind to the sealed intermediate bytes.")
    _check(observation.decode_complete is True and type(observation.presentation_ticks) is tuple
           and observation.last_frame_duration_ticks is not None,
           "NORMALIZED_SLOT_UNVERIFIED", "The native decode or its final-frame duration is incomplete.")

    def pair_or_triple(got, expected):
        return type(got) is tuple and got == expected and all(type(value) is int for value in got)

    _check(observation.codec == "h264" and observation.pixel_format == "yuv420p"
           and pair_or_triple(observation.width_height, (720, 1280))
           and pair_or_triple(observation.video_audio_other_streams, (1, 0, 0))
           and pair_or_triple(observation.sample_aspect_ratio, (1, 1)),
           "NORMALIZED_SLOT_PROFILE", "The intermediate is not one normalized video-only stream.")
    _check(pair_or_triple(observation.time_base, (1, _CLOCK_HZ)),
           "NORMALIZED_SLOT_CLOCK", "The normalized video is using the wrong track time base.")
    frame_count = stage.expected_video_frames
    timestamps = observation.presentation_ticks
    _check(type(frame_count) is int and 0 < frame_count <= _MAX_FRAMES and len(timestamps) == frame_count,
           "NORMALIZED_SLOT_COUNT", "The actual number of decoded frames disagrees with the exact trim.")
    _check(all(type(pts) is int and pts == i * _TICKS_PER_FRAME for i, pts in enumerate(timestamps))
           and type(observation.last_frame_duration_ticks) is int
           and observation.last_frame_duration_ticks == _TICKS_PER_FRAME,
           "NORMALIZED_SLOT_CLOCK", "The actual presentation interval has a delayed, missing or shifted frame.")
    return CheckedNormalizedSlot(recipe.sha256, ordinal, sealed, frame_count, observation.time_base,
                                 timestamps[0], timestamps[-1], timestamps[-1] + observation.last_frame_duration_ticks)
