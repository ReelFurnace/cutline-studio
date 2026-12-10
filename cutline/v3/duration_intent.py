"""Fresh-run authoring intent only; never an execution or historical duration policy."""
from dataclasses import dataclass

from .manifest import Limits


VERSION = "cutline.duration-intent.v1"  # frame units at exactly 30 fps
_MAX_EXACT_JSON_INTEGER = (1 << 53) - 1  # Shared browser/Python wire precision, not a media limit.


class DurationIntentError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _check_frames(value):
    if type(value) is not int or not 1 <= value <= _MAX_EXACT_JSON_INTEGER:
        raise DurationIntentError("INVALID_FRAMES", "Use a positive exact JSON frame integer at 30 fps.")


@dataclass(frozen=True)
class DurationAssessment:
    """Two independent questions; neither result means a plan may execute."""
    # None means the creative brief has no floor, not that the floor is zero.
    shortfall_frames: int | None
    # Only a numerical capability check, not a validation of a saved V3 manifest.
    planned_frames_in_legacy_range: bool


@dataclass(frozen=True)
class DurationIntent:
    minimum_frames: int | None
    preferred_frames: int | None

    def __post_init__(self):
        for value in (self.minimum_frames, self.preferred_frames):
            if value is not None:
                _check_frames(value)

    @classmethod
    def from_document(cls, document):
        """Consume a strictly decoded object (use the existing duplicate-key rejecting reader)."""
        if type(document) is not dict or document.keys() != {"schema_version", "minimum_frames", "preferred_frames"}:
            raise DurationIntentError("INTENT_FIELDS", "Use a new-run duration intent, not a saved execution policy.")
        if document["schema_version"] != VERSION:
            raise DurationIntentError("INTENT_VERSION", "This duration intent requires another reader.")
        return cls(document["minimum_frames"], document["preferred_frames"])

    def to_document(self):
        return {"schema_version": VERSION, "minimum_frames": self.minimum_frames,
                "preferred_frames": self.preferred_frames}

    def assess(self, planned_frames: int) -> DurationAssessment:
        """Compare the natural cut length without mutating the edit or treating preference as a bound."""
        _check_frames(planned_frames)
        legacy = Limits()
        return DurationAssessment(
            None if self.minimum_frames is None else max(0, self.minimum_frames - planned_frames),
            legacy.minimum_product_frames <= planned_frames <= legacy.maximum_product_frames,
        )
