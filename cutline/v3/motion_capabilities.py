"""Dated motion capability evidence, separate from the historical wire pins.

All decisions describe shape or documentation. Neither a matching shape nor
a known price component authorizes an account, changes a request or sends it.
"""
from dataclasses import asdict, dataclass
from types import MappingProxyType

SCHEMA = "cutline.motion-capabilities.v2"
REVISION = "cutline.motion.2026-12-16.1"
PROFILE_ID = "google-omni-720p"
MODEL = "gemini-omni-1.2-flash"
WIRE_CAPABILITY_REVISION = "google-public-docs-2026-12-09"
ADAPTER_REVISION = "cutline.omni-rest.2026-12-09.1"
API_REVISION = "2026-05-20"
ORIGIN = "https://generativelanguage.googleapis.com"
INTERACTIONS = ORIGIN + "/v1beta/interactions"
SIZE = (720, 1280)
PROJECT_FPS = 30
MAX_PROMPT_CHARS = 8192
MAX_PROMPT_UTF8_BYTES = 32768
VIDEO_OUTPUT_TOKENS_PER_SECOND = 5792
VIDEO_INPUT_MICROUSD_PER_MILLION = 1_500_000
TEXT_OUTPUT_MICROUSD_PER_MILLION = 9_000_000
VIDEO_OUTPUT_USD_PER_MILLION = 12
VIDEO_OUTPUT_MICROUSD_PER_MILLION = VIDEO_OUTPUT_USD_PER_MILLION * 1_000_000
PURCHASED_UNIT = "generated_source_second"
VIDEO_OUTPUT_MICROUSD_PER_SECOND = VIDEO_OUTPUT_TOKENS_PER_SECOND * VIDEO_OUTPUT_USD_PER_MILLION
DOCS = "https://aistudio.google.com/docs/omni"
MODEL_DOCS = "https://aistudio.google.com/docs/models/gemini-omni-flash#gemini-omni-1.2-flash"
PRICING = "https://ai.google.dev/gemini-api/docs/pricing#gemini-omni-1.2-flash"
HOLDS = ("ACCOUNT_EVIDENCE_REQUIRED", "COMPLETE_QUOTE_REQUIRED", "LIVE_REVIEW_REQUIRED")
UNPRICED = ("input_token_bound", "output_text_bound", "invoice_rounding",
            "interaction_read_charges", "async_failure_billing", "cancellation_billing",
            "invoice_minimum", "effective_account_terms", "applicable_tax_and_fx")


@dataclass(frozen=True)
class Mode:
    minimum_seconds: int | None
    maximum_seconds: int | None
    input_kind: str
    offline_adapter: bool = False


MODES = MappingProxyType({
    "text_to_video": Mode(3, 15, "text", True),
    "image_to_video": Mode(3, 15, "one_start_image"),
    "reference_to_video": Mode(3, 15, "reference_image_or_video"),
    "first_last_frame": Mode(3, 10, "two_ordered_frame_images"),
    "edit": Mode(None, None, "video_or_previous_interaction"),
    "extend": Mode(3, 10, "video_or_previous_interaction"),
})


@dataclass(frozen=True)
class Rejection:
    code: str
    message: str
    action: str


def source_seconds(frames):
    """Convert only exact whole source seconds, never round or use placement."""
    if type(frames) is int and frames > 0 and frames % PROJECT_FPS == 0:
        return frames // PROJECT_FPS
    return None


def prompt_rejection(value):
    try:
        valid = (isinstance(value, str) and bool(value.strip()) and len(value) <= MAX_PROMPT_CHARS
                 and len(value.encode("utf-8")) <= MAX_PROMPT_UTF8_BYTES
                 and all(ord(c) >= 32 or c in "\n\t" for c in value))
    except UnicodeError:
        valid = False
    if not valid:
        return Rejection("INVALID_PROMPT", "This motion prompt is not valid bounded text.",
                         "Remove hidden control characters or shorten the prompt, then review the change.")


def offline_rejection(*, mode, duration_seconds, width, height, references=0):
    """Current portrait offline adapter/price shape, not a live permit."""
    entry = MODES.get(mode) if isinstance(mode, str) else None
    if entry is None or not entry.offline_adapter:
        return Rejection("MODE_UNIMPLEMENTED",
                         "This motion mode has no tested executable adapter.",
                         "Choose a supported mode explicitly. No fallback was selected.")
    if (type(duration_seconds) is not int
            or not entry.minimum_seconds <= duration_seconds <= entry.maximum_seconds):
        return Rejection("UNSUPPORTED_DURATION", "New generation needs whole seconds from 3 through 15.",
                         "Change the purchased shot duration explicitly.")
    if type(width) is not int or type(height) is not int or (width, height) != SIZE:
        return Rejection("UNSUPPORTED_SIZE", "This adapter contract is limited to portrait 720p.",
                         "Choose 720 by 1280 explicitly.")
    if type(references) is not int or references != 0:
        return Rejection("UNSUPPORTED_REFERENCES", "This adapter contract does not accept references.",
                         "Keep the reference plan on hold or explicitly choose a different supported plan.")
    return None


def snapshot():
    modes = {name: {**asdict(mode), "dispatch_authorized": False}
             for name, mode in MODES.items()}
    modes["text_to_video"].update({"duration_step_seconds": 1, "size": list(SIZE), "references": 0,
                                    "max_prompt_chars": MAX_PROMPT_CHARS,
                                    "max_prompt_utf8_bytes": MAX_PROMPT_UTF8_BYTES})
    # Documentation limits, not an acceptance function for mixed references or
    # an entitlement assertion. Do not silently translate between input types.
    modes["image_to_video"]["starting_images"] = 1
    modes["reference_to_video"].update({"reference_images_max": 6,
        "character_image_limits": {"maximum_characters": 2, "maximum_images_per_character": 3},
        "reference_videos_by_output_length": [
            {"min_seconds": 3, "max_seconds": 10, "maximum_videos": 3, "maximum_each_input_seconds": 3},
            {"min_seconds": 11, "max_seconds": 15, "maximum_videos": 1, "maximum_each_input_seconds": 3}],
        "video_reference_audio_used": False, "combination_and_account_constraints": "unverified"})
    modes["first_last_frame"]["ordered_frame_inputs"] = 2
    modes["edit"].update({"maximum_input_seconds": 15, "uploaded_video_region_restrictions": True})
    modes["extend"].update({"append_only": True, "maximum_total_seconds": 30, "uploaded_talking_clip_add_dialogue": False,
                             "context_tail_seconds": 10, "uploaded_video_region_restrictions": True})
    return {"schema_version": SCHEMA, "revision": REVISION, "profile_id": PROFILE_ID,
            "wire_capability_revision": WIRE_CAPABILITY_REVISION,
            "provider": "google", "model": MODEL, "endpoint": INTERACTIONS,
            "method": "POST", "api_version": "v1beta", "api_revision": API_REVISION,
            "adapter_revision": ADAPTER_REVISION, "auth": "server_bound_gemini_api_key",
            "evidence": {"checked_date": "2026-12-16", "documentation": DOCS, "pricing": PRICING, "model_card": MODEL_DOCS,
                         "offline_text_adapter": True, "account_entitlement": "unverified",
                         "live_quality": "unverified", "complete_price": False},
            "modes": modes, "documented_model_limits": {"input_tokens": 131072, "output_tokens": 65536,
                                        "resolutions": ["360p", "720p", "1080p", "4K"]},
            "unsupported_inputs": ["audio_reference", "voice_editing", "system_instruction",
                "temperature", "top_p", "stop_sequences", "negative_prompt", "youtube_source"],
            "unverified_controls": ["seed"],
            "native_fps": 24, "project_fps": PROJECT_FPS,
            "pricing": {"tier": "public_standard", "currency": "USD", "purchase_unit": PURCHASED_UNIT,
                        "video_output_tokens_per_generated_second_720p": VIDEO_OUTPUT_TOKENS_PER_SECOND,
                        "video_output_microusd_per_generated_second_720p": VIDEO_OUTPUT_MICROUSD_PER_SECOND,
                        "input_microusd_per_million_tokens": VIDEO_INPUT_MICROUSD_PER_MILLION,
                        "output_text_microusd_per_million_tokens": TEXT_OUTPUT_MICROUSD_PER_MILLION,
                        "invoice_minimum": None, "invoice_rounding": None, "maximum_microusd": None,
                        "trim_is_billing_basis": False, "missing": list(UNPRICED)},
            "holds": list(HOLDS), "dispatch_authorized": False}
