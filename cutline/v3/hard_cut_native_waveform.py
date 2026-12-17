"""Bind #265 waveform comparison to the exact trusted private mux attempt."""
from .hard_cut_final_audio_clock import _MAX_PCM_BYTES
from .hard_cut_final_waveform import observe_private_waveform
from .hard_cut_native_audio_observer import _PCM_NAME, _read_pcm
from .hard_cut_native_normalize import _check, _live
from .media_probe import MediaError
from .offline_pcm_assembly import AssembledFixturePCM


def _collect_retained_waveform(attempt, report, strict_pcm, audio, reference, *, policy):
    # The pre-AAC reference is the immutable buffer already written and
    # independently sealed by the mux owner. The comparison never obtains
    # its reference from the candidate or from a caller's rendered artifact.
    recipe, runner = attempt.recipe, attempt.runner
    limits = recipe.media_limits
    program = recipe.planned_audio_samples
    _check(type(reference) is AssembledFixturePCM and type(reference.pcm_s16le) is bytes
           and (reference.samples_per_channel, len(reference.pcm_s16le), reference.pcm_sha256) ==
               (program, program * 4, report.mixed_pcm_sha256),
           "FINAL_WAVEFORM_INPUT", "The reference samples do not match the owned pre-AAC mix.")
    cap = min(recipe.verification_pcm_limit_bytes, limits.max_input_bytes, limits.max_output_bytes,
              limits.max_temporary_bytes, _MAX_PCM_BYTES)
    _check(program * 4 <= strict_pcm.size_bytes <= cap
           and (strict_pcm.sha256, strict_pcm.size_bytes) ==
               (audio.decoded_pcm_sha256, audio.audio_samples * 4)
           and (program, audio.audio_samples) ==
               (report.audio_program_samples_per_channel, report.decoded_audio_samples_per_channel),
           "FINAL_WAVEFORM_INPUT", "The strict decoded clock and sealed sample extent do not match the owned candidate.")
    # The bounded descriptor reader has a transient mutable byte array plus
    # immutable output; the mix is still live. Stay inside the same inherited
    # assembly and absolute deadline limits, without a new decode or scratch.
    memory = program * 4 + 2 * strict_pcm.size_bytes + 8 * 1024 * 1024
    _check(memory <= limits.max_memory_bytes // 2, "FINAL_WAVEFORM_INPUT",
           "The waveform comparison exceeds its private assembly envelope.")
    decoded = _read_pcm(attempt.cwd / _PCM_NAME, strict_pcm.size_bytes, runner)
    facts = observe_private_waveform(reference.pcm_s16le, decoded,
        reference_pcm_sha256=reference.pcm_sha256, audio_clock=audio,
        planned_samples=program, policy=policy, live=lambda: _live(runner))
    expected = "declared_silence_verified" if policy == "fully_silent" else "pinned_waveform_verified"
    if facts.outcome != expected:
        raise MediaError("FINAL_WAVEFORM_HELD", f"The waveform was not verified ({facts.reason}).",
                         "Keep the saved edit; no private paired witness was returned.")
    _live(runner)
    return facts
