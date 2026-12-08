"""Pure planning for opt-in runs with a minimum final duration."""
from dataclasses import asdict, dataclass

OMNI_MIN_SECONDS = 3
OMNI_MAX_SECONDS = 15


@dataclass(frozen=True)
class DurationPlan:
    version: int
    minimum_seconds: int
    beats: int
    target_seconds: int
    minimum_exposure_cents: int

    def snapshot(self):
        return asdict(self)


def ceil_div(number, divisor):
    return (number + divisor - 1) // divisor


def plan_duration(minimum_seconds, available_cents, *, script_cents, voice_cents, video_cents_per_second):
    if type(minimum_seconds) is not int or minimum_seconds < 1:
        raise ValueError("Enter a minimum duration in whole seconds.")
    if minimum_seconds > available_cents // video_cents_per_second:
        raise ValueError("The requested minimum cannot fit within the authorized budget.")
    beats = max(4, ceil_div(minimum_seconds, 8))
    fixed = script_cents + beats * voice_cents
    attainable = (available_cents - fixed) // video_cents_per_second
    billable_minimum = max(minimum_seconds, beats * OMNI_MIN_SECONDS)
    if attainable < billable_minimum:
        raise ValueError("The requested minimum plus narration cannot fit within the authorized budget.")
    headroom = max(0, attainable - billable_minimum - beats + 1)
    # Do not attempt to compress the four opening beats to only a few seconds.
    target = max(minimum_seconds, min(30, attainable))
    target += min(ceil_div(minimum_seconds, 10), max(0, headroom - (target - minimum_seconds)))
    return DurationPlan(1, minimum_seconds, beats, target, fixed + billable_minimum * video_cents_per_second)


def load_plan(raw):
    import json
    try:
        data = json.loads(raw)
        result = DurationPlan(**data)
        if (not all(type(v) is int and v > 0 for v in data.values()) or result.version != 1
                or result.beats != max(4, ceil_div(result.minimum_seconds, 8))
                or result.target_seconds < result.minimum_seconds):
            raise ValueError()
        return result
    except (TypeError, ValueError, RecursionError):
        raise ValueError("The saved duration plan is unavailable or unsupported.") from None


def measured_shot_seconds(plan, frames, *, fps):
    if len(frames) != plan.beats or any(type(n) is not int or not 1 <= n <= OMNI_MAX_SECONDS * fps for n in frames):
        raise ValueError("The measured narration does not fit the saved full-motion shot plan.")
    if sum(frames) < plan.minimum_seconds * fps:
        raise ValueError(f"Narration measured {sum(frames)/fps:.2f}s, below the {plan.minimum_seconds}s minimum. Saved narration was kept; no video shots were purchased.")
    return tuple(max(OMNI_MIN_SECONDS, ceil_div(n, fps)) for n in frames)
