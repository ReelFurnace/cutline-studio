"""Service-owned capability snapshots; client fields cannot enable a provider.

The documented profile is a dated source-backed envelope, not proof of account
access, a complete tariff, or actual model quality. Only the separately named
synthetic local profile is executable by this development worker.
"""
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType

from .manifest import CapabilityProfile, ModeCapability
from .motion_capabilities import (
    MODES, PROJECT_FPS, VIDEO_OUTPUT_MICROUSD_PER_SECOND, snapshot as motion_snapshot,
)

REGISTRY_VERSION = "cutline.registry.2026-12-09.1"
EVIDENCE_URL = "https://aistudio.google.com/docs/omni"


@dataclass(frozen=True)
class Evidence:
    documentation: str
    checked_date: str
    offline_contract: bool
    account_access: bool
    live_quality: bool
    complete_pricing: bool


OFFLINE = CapabilityProfile(
    "fixture-video", "offline-motion-1", "fixture", "moving-test-pattern",
    (ModeCapability("text_to_video", 90, 450, 30, 0, 0),),
    output_usd_per_second=Decimal("0"),
)

DOCUMENTED_OMNI = CapabilityProfile(
    "google-omni-720p", "google-public-docs-2026-12-09", "google", "gemini-omni-1.2-flash",
    (ModeCapability("text_to_video", MODES["text_to_video"].minimum_seconds * PROJECT_FPS,
                    MODES["text_to_video"].maximum_seconds * PROJECT_FPS, PROJECT_FPS, 0, 0),
     ModeCapability("reference_to_video", 90, 450, 30, 1, 6),
     ModeCapability("first_last_frame", 90, 300, 30, 2, 2)),
    sizes=((720, 1280), (1280, 720)),
    output_usd_per_second=Decimal(f"{VIDEO_OUTPUT_MICROUSD_PER_SECOND}e-6"),
)


def offline_profiles():
    return MappingProxyType({OFFLINE.profile_id: OFFLINE})


def documented_profiles():
    """Legacy planning/review shape. The real route rechecks motion and price separately."""
    return MappingProxyType({DOCUMENTED_OMNI.profile_id: DOCUMENTED_OMNI})


def public_registry():
    return {
        "schema_version": "cutline.capabilities.v1", "revision": REGISTRY_VERSION,
        "profiles": [
            {"id": OFFLINE.profile_id, "revision": OFFLINE.revision,
             "purpose": "Synthetic local execution tests", "native_fps": 24,
             "output_fps": 30, "sizes": [[720, 1280]],
             "modes": ["text_to_video"], "minimum_seconds": 3, "maximum_seconds": 15,
             "dispatch": "local_only", "real_ai_generation": False,
             "conditioning": False, "creative_quality": "inconclusive"},
            {"id": DOCUMENTED_OMNI.profile_id, "revision": DOCUMENTED_OMNI.revision,
             "model": DOCUMENTED_OMNI.model, "purpose": "Documented planning envelope",
             "native_fps": 24, "output_fps": 30, "dispatch": "disabled",
             "evidence": {"source": EVIDENCE_URL, "checked_date": "2026-12-09",
                          "documentation": True, "offline_adapter": False,
                          "account_access": False, "live_quality": False,
                          "complete_pricing": False},
             "holds": ["ACCOUNT_EVIDENCE_REQUIRED", "ADAPTER_CONTRACT_REQUIRED",
                       "COMPLETE_QUOTE_REQUIRED", "LIVE_REVIEW_REQUIRED"],
             "unsupported_or_unqualified": ["seed", "voice_editing", "audio_reference",
                 "prepend_extension", "middle_extension", "extension_adapter", "editing_adapter"]},
        ],
        "production_qualified": False, "motion_contract": motion_snapshot(),
    }
