"""Private synthetic #87 crop interpretation, no probe, I/O or authority."""
from dataclasses import dataclass
import hashlib
import re

from .hard_cut_final_evidence import BoundaryMarker, _boundary_expectations
from .hard_cut_normalized_evidence import SealedIntermediate
from .media_probe import DEFAULT_LIMITS, MediaError


_CROP_SIDE = 16
_CROP_BYTES = _CROP_SIDE ** 2
_MAX_CROPS = 10
_MAX_FRAMES = 1_800
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_REVISION = re.compile(r"asset_[a-f0-9]{32}\Z")
_SENTINELS = (1, 0, 1, 1, 0, 0)


@dataclass(frozen=True)
class SyntheticMarkerSource:
    # Trusted fixture collector verifies the actual retained scoped bytes.
    revision_id: str
    sha256: str
    size_bytes: int
    provenance: str


@dataclass(frozen=True)
class SyntheticSourceCalibration:
    # Independent source decode. No claimed marker ID or slot number.
    before: SyntheticMarkerSource
    after: SyntheticMarkerSource
    crop_sha256: str
    pixels: bytes


@dataclass(frozen=True)
class CandidateMarkerCrops:
    # One trusted owner's strict observations, *actual* decoded PTS in order.
    before: SealedIntermediate
    after: SealedIntermediate
    pts: tuple[int, ...]
    pixels_sha256: str
    pixels: bytes


@dataclass(frozen=True)
class PrivateBoundaryCropFacts:
    candidate_sha256: str
    candidate_bytes: int
    samples: tuple[BoundaryMarker, ...]
    missing_ticks: tuple[int, ...]
    unknown_ticks: tuple[int, ...]
    wrong_ticks: tuple[int, ...]
    status: str


def _hold(code, summary):
    raise MediaError(code, summary,
                     "Obtain complete calibrated synthetic crops from the same sealed private attempt.")


def _sha(value):
    return type(value) is str and len(value) == 64 and _SHA.fullmatch(value) is not None


def _valid_source(pin):
    return (type(pin) is SyntheticMarkerSource and type(pin.revision_id) is str and len(pin.revision_id) == 38
            and _REVISION.fullmatch(pin.revision_id) is not None and _sha(pin.sha256)
            and type(pin.size_bytes) is int and 0 < pin.size_bytes <= DEFAULT_LIMITS.max_input_bytes
            and type(pin.provenance) is str and pin.provenance == "synthetic_offline")


def _valid_candidate(seal):
    return (type(seal) is SealedIntermediate and type(seal.alias) is str and seal.alias == "candidate.mp4"
            and _sha(seal.sha256) and type(seal.size_bytes) is int
            and 0 < seal.size_bytes <= DEFAULT_LIMITS.max_input_bytes)


def _cell(pixels, index):
    x, y = (index % 4) * 4, (index // 4) * 4
    # Only check the center of each authored cell. A damaged/ambiguous center
    # is unknown; there is no nearest-label vote or wildcard.
    values = tuple(pixels[row * _CROP_SIDE + column]
                   for row in (y + 1, y + 2) for column in (x + 1, x + 2))
    if all(v <= 64 for v in values):
        return 0
    if all(v >= 192 for v in values):
        return 1
    return None


def _marker(pixels):
    bits = tuple(_cell(pixels, index) for index in range(16))
    if None in bits or bits[:6] != _SENTINELS:
        return None
    ones, inverted = bits[6:11], bits[11:16]
    if sum(ones) != 1 or any(a + b != 1 for a, b in zip(ones, inverted, strict=True)):
        return None
    return ones.index(1)


def _codebook(slot_sources, calibrations):
    if (type(slot_sources) is not tuple or not 2 <= len(slot_sources) <= 5
            or not all(_valid_source(pin) for pin in slot_sources)
            or type(calibrations) is not tuple or len(calibrations) != len(slot_sources)):
        _hold("FINAL_MARKER_CALIBRATION", "The supported profile requires all exact scoped synthetic source pins.")
    by_revision = {pin.revision_id: (i, pin) for i, pin in enumerate(slot_sources)}
    if (len(by_revision) != len(slot_sources)
            or len({pin.sha256 for pin in slot_sources}) != len(slot_sources)):
        _hold("FINAL_MARKER_CALIBRATION", "Repeated or byte-identical visual sources cannot prove separate slot markers.")
    marker_slots, seen = {}, set()
    for calibration in calibrations:
        if (type(calibration) is not SyntheticSourceCalibration or not _valid_source(calibration.before)
                or not _valid_source(calibration.after) or calibration.before != calibration.after
                or type(calibration.pixels) is not bytes or len(calibration.pixels) != _CROP_BYTES
                or not _sha(calibration.crop_sha256)
                or hashlib.sha256(calibration.pixels).hexdigest() != calibration.crop_sha256):
            _hold("FINAL_MARKER_CALIBRATION", "The exact independently decoded source crop could not be verified.")
        revision = calibration.before.revision_id
        scoped = by_revision.get(revision)
        if (scoped is None or revision in seen or scoped[1] != calibration.before):
            _hold("FINAL_MARKER_CALIBRATION", "A marker calibration does not bind to its exact retained source revision.")
        marker = _marker(calibration.pixels)
        if marker is None or marker in marker_slots:
            _hold("FINAL_MARKER_CALIBRATION", "Each supported sealed source must reveal one distinct calibrated marker.")
        marker_slots[marker] = scoped[0]
        seen.add(revision)
    return marker_slots


def classify_private_boundary_crops(slot_frames, slot_sources, calibrations, observed, *, crop_limit_bytes):
    """Decode only authored marker codes in exact 16x16 gray8 crops.

    The future private collector must establish actual strict decoding, legal
    scope, current producer and same-file custody. Matching records/digests
    passed to this parser cannot establish any of those facts themselves.
    """
    if (type(slot_frames) is not tuple or not 2 <= len(slot_frames) <= 5
            or not all(type(n) is int and 0 < n <= _MAX_FRAMES for n in slot_frames)
            or sum(slot_frames) > _MAX_FRAMES or type(slot_sources) is not tuple
            or len(slot_frames) != len(slot_sources)):
        _hold("FINAL_MARKER_RECIPE", "The bounded hard-cut placement inventory is unavailable.")
    if type(crop_limit_bytes) is not int or not 0 < crop_limit_bytes <= _MAX_CROPS * _CROP_BYTES:
        _hold("FINAL_MARKER_CROP_SIZE", "The private crop resource envelope is invalid.")
    if (type(observed) is not CandidateMarkerCrops or not _valid_candidate(observed.before)
            or not _valid_candidate(observed.after) or observed.before != observed.after):
        _hold("FINAL_MARKER_CANDIDATE", "The independently measured candidate seals do not match.")
    if (type(observed.pts) is not tuple or len(observed.pts) > _MAX_CROPS
            or type(observed.pixels) is not bytes or len(observed.pixels) > crop_limit_bytes
            or len(observed.pixels) != len(observed.pts) * _CROP_BYTES):
        _hold("FINAL_MARKER_CROP_SIZE", "The exact observed crop extent does not cover its recorded frames.")
    if not _sha(observed.pixels_sha256) or hashlib.sha256(observed.pixels).hexdigest() != observed.pixels_sha256:
        _hold("FINAL_MARKER_CROP_BINDING", "The strict crop bytes do not match their separate decode hash.")
    expected = {row.presentation_tick: row.slot_ordinal for row in _boundary_expectations(slot_frames)}
    if (not all(type(t) is int and t in expected for t in observed.pts)
            or any(a >= b for a, b in zip(observed.pts, observed.pts[1:]))):
        _hold("FINAL_MARKER_PTS", "Observed crop PTS must be distinct, ordered exact cut anchors.")
    marker_slots = _codebook(slot_sources, calibrations)
    missing = tuple(t for t in expected if t not in observed.pts)
    known, unknown, wrong = [], [], []
    view = memoryview(observed.pixels)
    for index, pts in enumerate(observed.pts):
        start = index * _CROP_BYTES
        ordinal = marker_slots.get(_marker(view[start:start + _CROP_BYTES]))
        if ordinal is None:
            unknown.append(pts)
            continue
        known.append(BoundaryMarker(pts, ordinal))
        if ordinal != expected[pts]:
            wrong.append(pts)
    status = "wrong_known_marker" if wrong else "unavailable" if missing or unknown else "classified"
    return PrivateBoundaryCropFacts(observed.before.sha256, observed.before.size_bytes, tuple(known),
                                   missing, tuple(unknown), tuple(wrong), status)
