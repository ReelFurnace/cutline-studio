"""Private #84/#86 native 61-second silent render lab; no public admission."""
from dataclasses import dataclass
import hashlib
import time

from ..db import Conflict
from .execution import digest_json
from .hard_cut_native_mux import _FRAME_BYTES, _inspect_candidate, _write_mix
from .hard_cut_native_normalize import _check, _live, _open_normalized_attempt, _resolve_rehearsal, _sealed_bytes
from .media_probe import DEFAULT_LIMITS, MediaError, disk_preflight
from .offline_pcm_assembly import AssembledFixturePCM


@dataclass(frozen=True)
class _PrivateLongSilentFacts:
    edit_sha256: str
    recipe_sha256: str
    slot_frames: tuple[int, ...]
    candidate_sha256: str
    candidate_bytes: int
    video_frames: int
    exclusive_video_end_ticks: int
    program_samples_per_channel: int
    decoded_samples_per_channel: int
    strict_decoded_pcm_sha256: str


def _rehearse_private_long_silent(edit, *, asset_store, expected_recipe_sha256,
                                  limits=DEFAULT_LIMITS, cancelled=None):
    """Run the separate long-silence profile in a single owned native attempt."""
    _check(cancelled is None or callable(cancelled), "LONG_SILENT_SCOPE", "The cancellation guard is invalid.")
    if cancelled is not None and cancelled():
        raise MediaError("MEDIA_CANCELLED", "The private long render was cancelled.")
    try:
        _, _, recipe = _resolve_rehearsal(edit, asset_store, expected_recipe_sha256, limits, long_silent=True)
        deadline = time.monotonic() + recipe.operation_timeout_seconds

        def stop():
            if time.monotonic() >= deadline:
                raise MediaError("MEDIA_TIMEOUT", "The private long render exhausted its shared deadline.")
            if cancelled is not None and cancelled():
                raise MediaError("MEDIA_CANCELLED", "The private long render was cancelled.")
            return False

        program = recipe.planned_audio_samples
        window, = recipe.mix_windows
        needed = program * _FRAME_BYTES
        _check(window.kind == "silence" and window.snapshot_name is None
               and window.native_samples_and_rate is None and window.program_samples == (0, program)
               and needed + 44 <= recipe.mix_output_limit_bytes
               and 2 * needed + 8 * 1024 * 1024 <= limits.max_memory_bytes,
               "LONG_SILENT_MIX", "The exact whole silent track exceeds its admitted sample or memory envelope.")
        work = asset_store.private_directory("work")
        disk_preflight(work, required_bytes=recipe.total_scratch_bytes, limits=limits)
        stop()
        with _open_normalized_attempt(edit, asset_store=asset_store,
                expected_recipe_sha256=expected_recipe_sha256, limits=limits,
                cancelled=stop, long_silent=True) as attempt:
            _check(attempt.recipe == recipe and tuple(s.ordinal for s in attempt.slots) == tuple(range(len(recipe.normalize))),
                   "LONG_SILENT_SOURCE", "The admitted private recipe or normalized slots changed.")
            attempt.runner.deadline = min(attempt.runner.deadline, deadline)
            _live(attempt.runner)
            # Do not invoke a TTS or legacy timeline on this profile. The one
            # admitted edit window declares silence over the exact sample span.
            raw = bytes(needed)
            pcm = AssembledFixturePCM(raw, hashlib.sha256(raw).hexdigest(), digest_json({
                "profile": "private-long-silent-pcm-v1", "recipe_sha256": recipe.sha256,
                "program_samples_per_channel": program}), program)
            wave = _write_mix(attempt, pcm, {"plan_sha256": pcm.plan_sha256})
            candidate = attempt.cwd / recipe.mux.output_name

            def recheck():
                attempt.recheck_retained_bytes()
                _check(_sealed_bytes(attempt.cwd / recipe.mix_output_name,
                                     recipe.mix_output_limit_bytes, attempt.runner) == wave,
                       "LONG_SILENT_BYTES", "The exact private silence track changed.")

            disk_preflight(attempt.cwd, required_bytes=recipe.mux.file_limit_bytes + recipe.verification_pcm_limit_bytes,
                           limits=limits)
            recheck()
            attempt.runner.run("ffmpeg", recipe.mux.argv, cwd=attempt.cwd,
                               timeout=recipe.mux.timeout_seconds, file_limit=recipe.mux.file_limit_bytes)
            recheck()
            sealed, frames, end, decoded, strict_pcm = _inspect_candidate(attempt, candidate, silent=True)
            recheck()
            stop()
            return _PrivateLongSilentFacts(edit.digest, recipe.sha256,
                tuple(stage.expected_video_frames for stage in recipe.normalize),
                sealed.sha256, sealed.size_bytes, frames, end, program, decoded, strict_pcm.sha256)
    except MediaError:
        raise
    except (Conflict, OSError, TypeError, KeyError, ValueError, RecursionError):
        raise MediaError("LONG_SILENT_UNAVAILABLE", "The private long render could not complete safely.") from None
