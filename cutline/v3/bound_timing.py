"""Reject impossible V1 placements using retained, scoped source measurements.

A matching window is not proof of media integrity, signal quality or actual
timing. The worker and timeline compiler still verify and probe the bytes.
"""
from .manifest import ValidationIssue


def bound_timing_issues(manifest, sources):
    """`manifest` is validated; `sources` are resolved from the scoped store."""
    issues = []
    for track, logical_id, fields in (("video", "shot_id", ("duration_num", "duration_den")),
                                      ("audio", "audio_id", ("sample_count", "sample_rate"))):
        for index, placement in enumerate(manifest["timeline"][track]):
            source = sources.get(placement[logical_id])
            if source is None:
                continue  # Uncreated sources will be measured by the real worker.
            path = f"$.timeline.{track}[{index}]"
            try:
                metadata = source.metadata
                numerator, denominator = (metadata[k] for k in fields)
                if any(type(n) is not int or not 0 < n <= 10**12 for n in (numerator, denominator)):
                    raise ValueError()
            except (KeyError, TypeError, ValueError, RecursionError):
                issues.append(ValidationIssue("BOUND_MEASUREMENT_UNAVAILABLE", path,
                    "The selected source lacks usable duration evidence.",
                    "Restore its original measured revision or select a measured source.", placement["id"]))
                continue
            window = placement["duration_frames"]
            # Integer comparisons at the fixed V1 edit rate; never round a
            # short video up, silently clip speech or time-stretch to fit.
            if track == "video" and (placement["source_in_frame"] + window) * denominator > 30 * numerator:
                issues.append(ValidationIssue("VIDEO_SHORT", path + ".duration_frames",
                    "The selected video ends before this trim finishes.",
                    "Shorten or move the trim, or select a longer source revision.", placement["id"]))
            if track == "audio" and not 0 <= window * denominator - 30 * numerator <= denominator:
                issues.append(ValidationIssue("SPEECH_TIMING_HOLD", path + ".duration_frames",
                    "The selected whole narration does not fit its planned window.",
                    "Revise the edit using the measured narration; do not stretch or repurchase speech.", placement["id"]))
    return issues
