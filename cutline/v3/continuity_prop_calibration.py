"""Synthetic-only calibration of one prop's custody across a fixed shot sequence."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import re

from ..db import Conflict
from .assets import AssetStore
from .continuity_geography_calibration import FPS, SHOT_FRAMES, WIDTH, HEIGHT, _decode
from .execution import TrustedScope, digest_json
from .media_probe import MediaError, ToolRunner


PROFILE = "cutline.synthetic-prop-calibration.v1"
FIXTURE_SCOPE = TrustedScope("prop_fixture", "default")
_FRAME_BYTES = WIDTH * HEIGHT * 3
_ID = re.compile(r"[a-z][a-z0-9_]{0,39}")
_ASSET = re.compile(r"asset_[a-f0-9]{32}")
_SHA = re.compile(r"[a-f0-9]{64}")
# Positive two-sided witnesses. Neither a flat/occluded image nor the absence
# of a colored prop is evidence that a hand is empty.
_HAND_CODES = (
    {"held": (224, 32, 52), "empty": (30, 230, 65)},
    {"held": (242, 206, 30), "empty": (28, 66, 230)},
)
_SAMPLE_POSITIONS = tuple(
    tuple((y * WIDTH + x) * 3 for y in range(13, 16) for x in range(cx - 1, cx + 2))
    for cx in (7, 24)
)
_STATES = ("left", "right", "not_held")


@dataclass(frozen=True)
class PropShot:
    shot_id: str
    requirement_id: str
    start_frame: int
    entry: str
    initial_custody: str
    final_custody: str
    transfer_frame: int | None
    footage_revision_id: str | None
    footage_sha256: str | None


def _matches(value, pattern):
    return type(value) is str and pattern.fullmatch(value) is not None


def prop_binding_digest(prop_id, shots):
    """Independently authored custody plan and source-revision identity, not authority."""
    if not _matches(prop_id, _ID) or type(shots) is not tuple or not 2 <= len(shots) <= 4:
        raise ValueError("Expected a synthetic prop and two to four shot requirements.")
    shot_ids, requirement_ids, previous = set(), set(), None
    for index, shot in enumerate(shots):
        if (type(shot) is not PropShot or not _matches(shot.shot_id, _ID) or shot.shot_id in shot_ids
                or not _matches(shot.requirement_id, _ID) or shot.requirement_id in requirement_ids
                or type(shot.start_frame) is not int or shot.start_frame != index * SHOT_FRAMES
                or type(shot.entry) is not str or shot.entry not in ("establish", "match_cut", "declared_offscreen")
                or (index == 0) != (shot.entry == "establish")
                or type(shot.initial_custody) is not str or shot.initial_custody not in _STATES
                or type(shot.final_custody) is not str or shot.final_custody not in _STATES
                or not ((shot.footage_revision_id is None and shot.footage_sha256 is None)
                        or (_matches(shot.footage_revision_id, _ASSET) and _matches(shot.footage_sha256, _SHA)))):
            raise ValueError("The fixed prop fixture binding is invalid.")
        if (previous is not None
                and (shot.initial_custody == previous.final_custody) != (shot.entry == "match_cut")):
            raise ValueError("Changed custody across a cut requires a declared offscreen change.")
        if shot.initial_custody == shot.final_custody:
            if shot.transfer_frame is not None:
                raise ValueError("An unchanged prop cannot declare a transfer.")
        elif (type(shot.transfer_frame) is not int or not 1 <= shot.transfer_frame < SHOT_FRAMES
                or {shot.initial_custody, shot.final_custody} != {"left", "right"}):
            raise ValueError("An in-shot transfer must be between named hands at an interior frame.")
        previous = shot
        shot_ids.add(shot.shot_id)
        requirement_ids.add(shot.requirement_id)
    return digest_json({"profile": PROFILE, "scope": FIXTURE_SCOPE.to_dict(), "prop_id": prop_id,
                        "fps": FPS, "shot_frames": SHOT_FRAMES, "shots": [asdict(shot) for shot in shots]})


def _observe(frame):
    states = []
    for positions, codes in zip(_SAMPLE_POSITIONS, _HAND_CODES, strict=True):
        states.append(next((name for name, target in codes.items()
                            if all(abs(frame[p + c] - target[c]) <= 8
                                   for p in positions for c in range(3))), None))
    return {("held", "empty"): "left", ("empty", "held"): "right",
            ("empty", "empty"): "not_held"}.get(tuple(states))


def _intervals(labels, start):
    result = []
    for index, label in enumerate(labels, start):
        if result and result[-1]["custody"] == label:
            result[-1]["frames"][1] = index + 1
        else:
            result.append({"custody": label, "frames": [index, index + 1]})
    return result


def assess_synthetic_prop(prop_id, shots, *, assets, expected_binding_sha256):
    """Assess declared custody in synthetic RGB witnesses only, never ordinary footage.

    The fixed private scope and exact fixture binding are prerequisites, not
    grants. Shared decode checks the same sealed asset, full video and native
    clock as geography. This does not claim a real prop was recognized.
    """
    result = {"profile": PROFILE, "status": "inconclusive", "creative_status": "not_assessed",
              "production_qualified": False, "repair_authorized": False, "binding_sha256": None, "findings": []}
    if type(assets) is not AssetStore or assets.store.scope != FIXTURE_SCOPE:
        return {**result, "reason": "fixture_scope_unavailable"}
    try:
        identity = prop_binding_digest(prop_id, shots)
    except (TypeError, ValueError, AttributeError):
        return {**result, "reason": "unsupported_fixture_binding"}
    if not _matches(expected_binding_sha256, _SHA) or expected_binding_sha256 != identity:
        return {**result, "reason": "stale_fixture_binding"}
    runner = ToolRunner()
    output = []
    previous = None
    for shot in shots:
        start = shot.start_frame
        split = SHOT_FRAMES if shot.transfer_frame is None else shot.transfer_frame
        expected = (shot.initial_custody,) * split + (shot.final_custody,) * (SHOT_FRAMES - split)
        labels = (None,) * SHOT_FRAMES
        item = {**asdict(shot), "prop_id": prop_id, "requested_interval": [start, start + SHOT_FRAMES],
                "expected": _intervals(expected, start), "status": "inconclusive",
                "decoded_rgb_sha256": None, "evidence": [], "conflicting_intervals": [], "cut": None}
        if shot.footage_revision_id is None:
            item["reason"] = "footage_missing"
        else:
            try:
                rgb = _decode(assets, shot, runner)
                labels = tuple(_observe(rgb[i:i + _FRAME_BYTES]) for i in range(0, len(rgb), _FRAME_BYTES))
                item["decoded_rgb_sha256"] = sha256(rgb).hexdigest()
                item["evidence"] = _intervals(labels, start)
                comparisons = zip(labels, expected, strict=True)
                conflicts = _intervals(tuple(obs if obs is not None and obs != target else None
                                             for obs, target in comparisons), start)
                item["conflicting_intervals"] = [r for r in conflicts if r["custody"] is not None]
                if shot.entry == "match_cut":
                    previous_shot, previous_last = previous
                    cut_states = [previous_last, labels[0]]
                    item["cut"] = {"from_shot_id": previous_shot.shot_id, "to_shot_id": shot.shot_id,
                                   "frames": [start - 1, start], "observed_custody": cut_states}
                if (item["cut"] is not None and previous_last == previous_shot.final_custody
                        and {previous_last, labels[0]} == {"left", "right"}):
                    item.update(status="fail", reason="undeclared_cross_cut_handoff")
                elif item["conflicting_intervals"]:
                    reason = ("required_prop_not_held" if any(r["custody"] == "not_held"
                              for r in item["conflicting_intervals"]) else "observed_custody_conflicts")
                    item.update(status="fail", reason=reason)
                elif None in labels:
                    item["reason"] = "complete_custody_view_unavailable"
                elif item["cut"] is not None and previous_last != previous_shot.final_custody:
                    item["reason"] = "cut_anchor_unresolved"
                else:
                    item.update(status="pass", reason="observed_declared_custody")
            except Conflict:
                item["reason"] = "fixture_custody_changed"
            except (MediaError, OSError, ValueError, KeyError, TypeError):
                item["reason"] = "complete_decode_unavailable"
        output.append(item)
        previous = (shot, labels[-1])
    states = {item["status"] for item in output}
    verdict = "fail" if "fail" in states else "inconclusive" if "inconclusive" in states else "pass"
    return {**result, "status": verdict, "reason": "synthetic_prop_only", "fps": FPS,
            "binding_sha256": identity, "findings": output}
