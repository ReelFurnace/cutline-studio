"""Private offline calibration of coded synthetic characters, not face recognition."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import re

from ..db import Conflict
from .assets import AssetStore
from .continuity_geography_calibration import FPS, HEIGHT, SHOT_FRAMES, WIDTH, _decode
from .execution import TrustedScope, digest_json
from .media_probe import MediaError, ToolRunner


PROFILE = "cutline.synthetic-character-calibration.v1"
FIXTURE_SCOPE = TrustedScope("character_fixture", "default")
_FRAME_BYTES = WIDTH * HEIGHT * 3
_ID = re.compile(r"[a-z][a-z0-9_]{0,39}")
_SHA = re.compile(r"[a-f0-9]{64}")
_ASSET = re.compile(r"asset_[a-f0-9]{32}")
# Paired affirmative witnesses within the face and garment independently.
_FACE = {"amber": ((224, 73, 28), (30, 190, 219)), "violet": ((177, 54, 220), (76, 202, 30))}
_COAT = {"green": ((24, 208, 92), (238, 54, 165)), "blue": ((28, 72, 236), (231, 178, 35))}


@dataclass(frozen=True)
class CharacterShot:
    shot_id: str
    requirement_id: str
    start_frame: int
    coat: str
    entry: str
    footage_revision_id: str | None
    footage_sha256: str | None


def _matches(value, pattern):
    return type(value) is str and pattern.fullmatch(value) is not None


def character_binding_digest(entity_id, expected_face, shots):
    """Hash the authored requirements and source versions, never grant authority."""
    if (not _matches(entity_id, _ID) or type(expected_face) is not str or expected_face not in _FACE
            or type(shots) is not tuple or not 2 <= len(shots) <= 4):
        raise ValueError("Expected one known fixture face and two to four shot requirements.")
    ids, requirements = set(), set()
    for i, shot in enumerate(shots):
        if (type(shot) is not CharacterShot or not _matches(shot.shot_id, _ID) or shot.shot_id in ids
                or not _matches(shot.requirement_id, _ID) or shot.requirement_id in requirements
                or type(shot.start_frame) is not int or shot.start_frame != i * SHOT_FRAMES
                or type(shot.coat) is not str or shot.coat not in _COAT
                or not ((shot.footage_revision_id is None and shot.footage_sha256 is None)
                        or (_matches(shot.footage_revision_id, _ASSET) and _matches(shot.footage_sha256, _SHA)))):
            raise ValueError("Invalid synthetic character fixture.")
        entry = ("establish" if not i else
                 "declared_wardrobe_change" if shot.coat != shots[i - 1].coat else "match_cut")
        if type(shot.entry) is not str or shot.entry != entry:
            raise ValueError("A wardrobe change must be declared at its cut.")
        ids.add(shot.shot_id)
        requirements.add(shot.requirement_id)
    return digest_json({"profile": PROFILE, "scope": FIXTURE_SCOPE.to_dict(), "entity_id": entity_id,
                        "expected_face": expected_face, "fps": FPS, "shot_frames": SHOT_FRAMES,
                        "shots": [asdict(shot) for shot in shots]})


def _positions(y):
    return tuple(tuple((row * WIDTH + x) * 3 for row in range(y, y + 3)
                       for x in range(cx - 1, cx + 2)) for cx in (12, 19))


_FACE_POSITIONS, _COAT_POSITIONS = _positions(7), _positions(19)


def _read_code(frame, positions, palette):
    return next((name for name, values in palette.items()
                 if all(abs(frame[p + c] - rgb[c]) <= 8
                        for block, rgb in zip(positions, values, strict=True)
                        for p in block for c in range(3))), None)


def _intervals(values, start):
    out = []
    for i, value in enumerate(values, start):
        if out and out[-1]["observed"] == value:
            out[-1]["frames"][1] = i + 1
        else:
            out.append({"observed": value, "frames": [i, i + 1]})
    return out


def _dimension(observations, expected, start, *, no_decode=None, anchor_unknown=False):
    intervals = _intervals(observations, start) if no_decode is None else []
    if no_decode:
        verdict, reason = "inconclusive", no_decode
    elif any(entry["observed"] not in (None, expected) for entry in intervals):
        verdict, reason = "fail", "affirmative_code_conflicts"
    elif None in observations:
        verdict, reason = "inconclusive", "complete_observation_unavailable"
    elif anchor_unknown:
        verdict, reason = "inconclusive", "cut_anchor_unresolved"
    else:
        verdict, reason = "pass", "observed_declared_code"
    return {"status": verdict, "reason": reason, "expected": expected, "evidence": intervals}


def assess_synthetic_character(entity_id, expected_face, shots, *, assets, expected_binding_sha256):
    """Review the exact private synthetic fixture, not arbitrary media or people."""
    result = {"profile": PROFILE, "status": "inconclusive", "creative_status": "not_assessed",
              "production_qualified": False, "repair_authorized": False, "binding_sha256": None,
              "findings": []}
    if type(assets) is not AssetStore or assets.store.scope != FIXTURE_SCOPE:
        return {**result, "reason": "fixture_scope_unavailable"}
    try:
        binding = character_binding_digest(entity_id, expected_face, shots)
    except (TypeError, ValueError, AttributeError):
        return {**result, "reason": "unsupported_fixture_binding"}
    if not _matches(expected_binding_sha256, _SHA) or expected_binding_sha256 != binding:
        return {**result, "reason": "stale_fixture_binding"}
    runner = ToolRunner()
    previous = None
    output = []
    for shot in shots:
        start = shot.start_frame
        identities, coats, rgb_digest = (), (), None
        if shot.footage_revision_id is None:
            failure = "footage_missing"
        else:
            try:
                rgb = _decode(assets, shot, runner)
                frames = [rgb[i:i + _FRAME_BYTES] for i in range(0, len(rgb), _FRAME_BYTES)]
                identities = tuple(_read_code(frame, _FACE_POSITIONS, _FACE) for frame in frames)
                # A garment is attributable to this character only with matching face evidence.
                coats = tuple(_read_code(frame, _COAT_POSITIONS, _COAT) if face == expected_face else None
                              for frame, face in zip(frames, identities, strict=True))
                rgb_digest = sha256(rgb).hexdigest()
                failure = None
            except Conflict:
                failure = "fixture_custody_changed"
            except (MediaError, OSError, ValueError, KeyError, TypeError):
                failure = "complete_decode_unavailable"
        first = (identities[0], coats[0]) if rgb_digest else (None, None)
        last = (identities[-1], coats[-1]) if rgb_digest else (None, None)
        previous_unknown = (False, False) if previous is None else (
            previous[1][0] != expected_face, previous[1][1] != previous[0].coat)
        dimensions = {
            "coded_identity": _dimension(identities, expected_face, start, no_decode=failure,
                                         anchor_unknown=previous_unknown[0]),
            "coded_wardrobe": _dimension(coats, shot.coat, start, no_decode=failure,
                                         anchor_unknown=previous_unknown[1]),
        }
        cut = None if previous is None else {
            "frames": [start - 1, start], "from_shot_id": previous[0].shot_id, "to_shot_id": shot.shot_id,
            "entry": shot.entry, "observed_identity": [previous[1][0], first[0]],
            "observed_wardrobe": [previous[1][1], first[1]],
        }
        output.append({**asdict(shot), "entity_id": entity_id, "decoded_rgb_sha256": rgb_digest,
                       "requested_interval": [start, start + SHOT_FRAMES], "cut": cut,
                       "dimensions": dimensions})
        previous = shot, last
    states = {item["status"] for shot in output for item in shot["dimensions"].values()}
    verdict = "fail" if "fail" in states else "inconclusive" if "inconclusive" in states else "pass"
    return {**result, "status": verdict, "reason": "synthetic_character_only", "fps": FPS,
            "binding_sha256": binding, "findings": output}
