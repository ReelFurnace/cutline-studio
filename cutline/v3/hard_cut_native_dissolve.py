"""One exact synthetic private dissolve, with no runtime route or publication."""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import wave

from .assets import AssetStore
from .hard_cut_native_mux import _claimed_spool_preflight, _inspect_candidate
from .hard_cut_native_normalize import _check, _live, _open_normalized_attempt, _sealed_bytes
from .hard_cut_normalized_evidence import CheckedNormalizedSlot, SealedIntermediate
from .measured_edit import reopen_measured_edit
from .media_probe import DEFAULT_LIMITS, MediaError, disk_preflight


_SAMPLES = 720_000
_PCM_BYTES = _SAMPLES * 4
_POINTS = (219, 220, 225, 229, 230)
_PIXELS = 16 * 16
_SILENT_VTT = b"WEBVTT\n\nNOTE Intentionally silent; captions do not apply. No word alignment.\n\n"


@dataclass(frozen=True)
class RehearsedPrivateDissolve:
    profile: str
    edit_sha256: str
    recipe_sha256: str
    normalized_slots: tuple[CheckedNormalizedSlot, ...]
    candidate: SealedIntermediate
    frames: int
    exclusive_video_end_ticks: int
    audio_program_samples: int
    decoded_audio_samples: int
    decoded_pcm_sha256: str
    vtt_bytes: bytes
    vtt_sha256: str
    ffmpeg_version: str
    sampled_ticks: tuple[int, ...]
    mean_gray: tuple[int, ...]


def _write_silence(attempt):
    limit = attempt.recipe.mix_output_limit_bytes
    required = _PCM_BYTES + 44
    _check(attempt.recipe.planned_audio_samples == _SAMPLES and required <= limit,
           "DISSOLVE_AUDIO_CLOCK", "The fixed silent program does not fit the exact mux.")
    disk_preflight(attempt.cwd, required_bytes=required, limits=attempt.recipe.media_limits)
    path = attempt.cwd / attempt.recipe.mix_output_name
    zero = b"\x00" * 65_536
    with path.open("xb") as file:
        with wave.open(file, "wb") as pcm:
            pcm.setparams((2, 2, 48_000, _SAMPLES, "NONE", "not compressed"))
            for offset in range(0, _PCM_BYTES, len(zero)):
                _live(attempt.runner)
                block = zero[:min(len(zero), _PCM_BYTES - offset)]
                pcm.writeframesraw(block)
        file.flush()
        os.fchmod(file.fileno(), 0o400)
    sealed = _sealed_bytes(path, limit, attempt.runner)
    _check(sealed.size_bytes == required, "DISSOLVE_AUDIO_CLOCK", "The private silent WAV is incomplete.")
    return sealed


def _pixels(attempt, name, points):
    selection = "+".join(f"eq(n\\,{point})" for point in points)
    required = len(points) * _PIXELS
    raw = attempt.runner.run("ffmpeg", ["-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
        "-threads", "1", "-filter_threads", "1", "-protocol_whitelist", "file", "-f", "mov",
        "-enable_drefs", "0", "-use_absolute_path", "0", "-i", name, "-map", "0:v:0", "-an",
        "-vf", f"select={selection},scale=16:16:flags=area,format=gray", "-fps_mode", "passthrough",
        "-c:v", "rawvideo", "-threads:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        cwd=attempt.cwd, output_limit=required, timeout=20)
    _check(len(raw) == required, "DISSOLVE_VISUAL_WITNESS", "The native dissolve samples are incomplete.")
    return tuple(raw[i:i + _PIXELS] for i in range(0, required, _PIXELS))


def _witness(attempt, verify_custody):
    # Their independent decoders already proved every PTS and exact ordinal.
    # Check the normalized trims and final frames at the same ordinal positions.
    first = _pixels(attempt, attempt.recipe.normalize[0].output_name, (219, 220, 225, 229))
    verify_custody()
    second = _pixels(attempt, attempt.recipe.normalize[1].output_name, (5, 9, 10))
    verify_custody()
    actual = _pixels(attempt, attempt.recipe.mux.output_name, _POINTS)
    verify_custody()

    def delta(a, b):
        return sum(abs(x - y) for x, y in zip(a, b, strict=True))

    def mixed(a, b, weight_a):
        return bytes((weight_a * x + (10 - weight_a) * y + 5) // 10
                     for x, y in zip(a, b, strict=True))

    # Near-identical sources provide no useful positive witness in this
    # calibration. No broad artistic, identity or transition assessment.
    if delta(first[2], second[0]) < 40 * _PIXELS:
        raise MediaError("DISSOLVE_WITNESS_INCONCLUSIVE", "The private source samples cannot distinguish a dissolve.",
                         "Use distinguishable fixed offline calibration footage without changing the edit.")
    expected = (first[0], first[1], mixed(first[2], second[0], 5), mixed(first[3], second[1], 1), second[2])
    _check(all(delta(a, e) <= 8 * _PIXELS for a, e in zip(actual, expected, strict=True))
           and min(delta(actual[2], first[2]), delta(actual[2], second[0])) >= 12 * _PIXELS,
           "DISSOLVE_VISUAL_WITNESS", "The actual decoded neighbors or blend disagree with the authored dissolve.")
    return tuple(sum(frame) // _PIXELS for frame in actual)


def rehearse_private_dissolve(edit_revision_id, *, edit_sha256, expected_recipe_sha256,
                             asset_store, limits=DEFAULT_LIMITS, cancelled=None):
    """Reopen a saved scoped edit and return private ephemeral calibration facts."""
    return _rehearse(edit_revision_id, edit_sha256=edit_sha256, expected_recipe_sha256=expected_recipe_sha256,
                     asset_store=asset_store, limits=limits, cancelled=cancelled)


def _claimed_dissolve_candidate(context, destination, recheck_claim):
    """Only an exact live private Render may keep the validated file."""
    from .private_dissolve_revision import DISSOLVE_COMPILER, PrivateDissolveRevision
    from .worker import NodeContext

    _check(type(context) is NodeContext and type(context.revision) is PrivateDissolveRevision
           and context.store._private_compiler == DISSOLVE_COMPILER and context.assets.store is context.store
           and context.node.kind == "render" and context.claim.node_id == context.node.node_id
           and context.claim.run_id == context.run_id and isinstance(destination, Path) and callable(recheck_claim),
           "DISSOLVE_SCOPE", "An active private dissolve Render is required.")
    _check(destination.name == "output.mp4" and destination.parent.name.startswith("node-")
           and destination.parent.is_dir() and destination.parent.resolve() == destination.parent
           and destination.parent.parent == context.assets.private_directory("work"),
           "DISSOLVE_CUSTODY", "The dissolve needs the exact private worker spool.")
    try:
        devices = {place.stat().st_dev for place in (destination.parent, destination.parent.parent,
                                                    context.assets.directory)}
    except OSError:
        raise MediaError("DISSOLVE_CUSTODY", "The private dissolve storage cannot be measured.") from None
    _check(len(devices) == 1, "DISSOLVE_CUSTODY", "The private dissolve spool and retained assets must share storage.")
    doc = context.revision.manifest
    return _rehearse(doc["measured_edit"]["revision_id"], edit_sha256=doc["measured_edit"]["sha256"],
                     expected_recipe_sha256=doc["recipe_sha256"], asset_store=context.assets,
                     limits=DEFAULT_LIMITS, cancelled=context.cancelled, destination=destination,
                     recheck_claim=recheck_claim)


def _rehearse(edit_revision_id, *, edit_sha256, expected_recipe_sha256, asset_store, limits,
              cancelled, destination=None, recheck_claim=None):
    _check(type(asset_store) is AssetStore and (cancelled is None or callable(cancelled)),
           "DISSOLVE_SCOPE", "A trusted retained local asset scope is required.")
    if cancelled is not None and cancelled():
        raise MediaError("MEDIA_CANCELLED", "The private dissolve rehearsal was cancelled.")
    edit = reopen_measured_edit(edit_revision_id, edit_sha256, asset_store=asset_store)
    with _open_normalized_attempt(edit, asset_store=asset_store, expected_recipe_sha256=expected_recipe_sha256,
                                  limits=limits, cancelled=cancelled, private_dissolve=True) as attempt:
        recipe, runner = attempt.recipe, attempt.runner
        if destination is not None:
            _claimed_spool_preflight(recipe, attempt.cwd)
        audio = _write_silence(attempt)
        command = recipe.mux
        candidate = attempt.cwd / command.output_name

        def sources():
            attempt.recheck_retained_bytes()
            _check(_sealed_bytes(attempt.cwd / recipe.mix_output_name, recipe.mix_output_limit_bytes, runner) == audio,
                   "DISSOLVE_CUSTODY", "The private silent PCM wrapper changed during the native rehearsal.")

        sources()
        disk_preflight(attempt.cwd, required_bytes=command.file_limit_bytes + recipe.verification_pcm_limit_bytes,
                       limits=recipe.media_limits)
        runner.run("ffmpeg", command.argv, cwd=attempt.cwd, timeout=command.timeout_seconds,
                   file_limit=command.file_limit_bytes)
        sealed, frames, end, decoded, pcm = _inspect_candidate(attempt, candidate, silent=True)

        def custody():
            sources()
            _check(_sealed_bytes(candidate, command.file_limit_bytes, runner) == sealed,
                   "DISSOLVE_CUSTODY", "The final candidate changed around native dissolve inspection.")

        custody()
        gray = _witness(attempt, custody)
        version = runner.run("ffmpeg", ["-version"], cwd=attempt.cwd, timeout=10).splitlines()[0]
        _check(len(version) <= 512 and version.startswith(b"ffmpeg version "),
               "TOOL_CAPABILITY", "The native dissolve tool version is unavailable.")
        # The caller can compare immutable source pins and measurements,
        # never open a temp path after this context or infer publication.
        for pinned in recipe.inputs:
            live = asset_store.get(pinned.revision_id)
            asset_store.path(live, verify=True)
            _check((live.sha256, live.size_bytes) == (pinned.sha256, pinned.size_bytes),
                   "DISSOLVE_CUSTODY", "A retained source no longer matches its exact admitted bytes.")
        custody()
        if destination is not None:
            recheck_claim()
            _claimed_spool_preflight(recipe, destination.parent, candidate_bytes=sealed.size_bytes)
            _check(_sealed_bytes(candidate, command.file_limit_bytes, runner, copy_to=destination) == sealed,
                   "DISSOLVE_CUSTODY", "The claimed worker spool did not receive the validated candidate.")
            recheck_claim()
            custody()
        return RehearsedPrivateDissolve(recipe.profile, edit.digest, recipe.sha256, attempt.slots, sealed,
            frames, end, _SAMPLES, decoded, pcm.sha256, _SILENT_VTT, hashlib.sha256(_SILENT_VTT).hexdigest(),
            version.decode("ascii", errors="replace"), tuple(frame * 512 for frame in _POINTS), gray)
