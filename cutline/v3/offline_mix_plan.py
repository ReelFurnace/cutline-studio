"""Pure sample-envelope planning for an offline, narration-only soundtrack."""
from .audio import SAMPLE_RATE, SAMPLES_PER_FRAME
from .execution import digest_json
from .media_probe import MediaError
from .timeline import validate_timeline


SCHEMA_VERSION = "cutline.offline-mix-plan.v1"
# Matches the historical attenuation-only s16 ceiling; no loudness target.
_NARRATION_PEAK_CEILING = 27_852


def _speech_window(entry, timeline, start, end):
    name = entry["asset_id"]
    mea = timeline["source_metadata"][name]
    src_rate, source_samples = entry["sample_rate"], entry["sample_count"]
    if not 8_000 <= src_rate <= 192_000 or mea["channels"] not in (1, 2) or mea["sample_width"] not in (1, 2, 3, 4):
        raise MediaError("MIX_PLAN_SOURCE_PROFILE", "The measured narration does not have an admitted PCM profile.")
    lower, remainder = divmod(source_samples * SAMPLE_RATE, src_rate)
    upper = lower + bool(remainder)
    if not 0 < lower <= upper <= end - start or end - start - lower > SAMPLES_PER_FRAME:
        raise MediaError("MIX_PLAN_SPEECH_WINDOW", "The complete measured narration cannot fit its pinned output window.")
    return {
        "placement_id": entry["id"], "kind": "narration", "output_samples": [start, end],
        "source": {"asset_id": name, "revision_id": entry["asset_revision_id"],
                   "sha256": timeline["source_hashes"][name], "sample_rate": src_rate,
                   "channels": mea["channels"], "sample_width_bytes": mea["sample_width"],
                   "samples": [0, source_samples]},
        "resampled_count_min": lower, "resampled_count_max": upper,
        "tail_fill": "exact_zero_from_observed_resampled_end",
    }


def compile_offline_mix_plan(timeline, *, optional_tracks=()):
    """Describe full-take and zero-fill windows. Never read files or grant rights."""
    # Existing reviewed rights in this repository apply to visual references,
    # not mixing audio. Do not infer audio rights from flags, URLs or visual approvals.
    if type(optional_tracks) is not tuple or optional_tracks:
        raise MediaError("MIX_PLAN_AUDIO_RIGHTS_HOLD",
                         "Optional music and sound effects require a supported audio-specific grant.")
    timeline = validate_timeline(timeline)
    windows = []
    for entry in timeline["audio"]:
        start = entry["start_frame"] * SAMPLES_PER_FRAME
        end = start + entry["duration_frames"] * SAMPLES_PER_FRAME
        if entry["kind"] == "silence":
            windows.append({"placement_id": entry["id"], "kind": "intentional_silence",
                            "output_samples": [start, end], "source": None, "fill": "exact_zero"})
        else:
            windows.append(_speech_window(entry, timeline, start, end))
    body = {
        "schema_version": SCHEMA_VERSION,
        "timeline_sha256": digest_json(timeline),
        "sample_rate": SAMPLE_RATE, "channels": 2, "sample_width_bytes": 2,
        "program_samples_per_channel": timeline["duration_frames"] * SAMPLES_PER_FRAME,
        "native_audio_policy": "mute_all", "audio_policy": timeline["audio_policy"],
        "optional_audio_policy": "blocked_no_audio_grant_verifier", "optional_tracks": [],
        "gain_policy": {"kind": "attenuate_only", "maximum_gain_ratio": [1, 1],
                        "sample_peak_ceiling_s16": _NARRATION_PEAK_CEILING},
        "windows": windows,
    }
    return {**body, "plan_sha256": digest_json(body)}
