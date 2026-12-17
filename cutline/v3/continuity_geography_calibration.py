"""Offline geography calibration for a fixed, authored synthetic RGB profile."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from ..db import Conflict
from .assets import AssetStore
from .execution import TrustedScope, digest_json
from .hard_cut_native_normalize import _sealed_bytes
from .media_probe import MediaError, ToolRunner


PROFILE = "cutline.synthetic-geography-calibration.v1"
FIXTURE_SCOPE = TrustedScope("geography_fixture", "default")
WIDTH, HEIGHT, FPS, SHOT_FRAMES = 32, 32, 30, 24
_FRAME_BYTES = WIDTH * HEIGHT * 3
_RGB_BYTES = SHOT_FRAMES * _FRAME_BYTES
_MAX_MP4 = 512 * 1024
_MOV = ("-v", "error", "-threads", "1", "-protocol_whitelist", "file", "-f", "mov",
        "-enable_drefs", "0", "-use_absolute_path", "0")
_COLORS = {"workshop": (225, 35, 45), "station": (35, 70, 225)}
_SAMPLES = tuple(tuple((y * WIDTH + x) * 3 for y in range(y0, y0 + 3) for x in range(x0, x0 + 3))
                 for x0, y0 in ((3, 3), (25, 18)))
_ID = re.compile(r"[a-z][a-z0-9_]{0,39}")
_SHA = re.compile(r"[a-f0-9]{64}")
_ASSET = re.compile(r"asset_[a-f0-9]{32}")


@dataclass(frozen=True)
class GeographyShot:
    shot_id: str
    requirement_id: str
    start_frame: int
    location: str
    transition: str
    returns_to: str | None
    footage_revision_id: str | None
    footage_sha256: str | None


def _identifier(value, pattern):
    return type(value) is str and pattern.fullmatch(value) is not None


def _plan(shots):
    if type(shots) is not tuple or not 2 <= len(shots) <= 4:
        raise ValueError("Expected two to four shot requirements.")
    previous, seen, requirements = None, {}, set()
    for index, shot in enumerate(shots):
        if (type(shot) is not GeographyShot or not _identifier(shot.shot_id, _ID) or shot.shot_id in seen
                or not _identifier(shot.requirement_id, _ID) or shot.requirement_id in requirements
                or type(shot.start_frame) is not int or shot.start_frame != index * SHOT_FRAMES
                or type(shot.location) is not str or shot.location not in _COLORS
                or type(shot.transition) is not str or shot.transition not in ("establish", "stay", "move", "return")
                or not ((shot.footage_revision_id is None and shot.footage_sha256 is None)
                        or (_identifier(shot.footage_revision_id, _ASSET) and _identifier(shot.footage_sha256, _SHA)))):
            raise ValueError("The fixed geography fixture binding is invalid.")
        if shot.transition == "return":
            if (not _identifier(shot.returns_to, _ID) or shot.returns_to not in seen
                    or previous is None or previous.shot_id == shot.returns_to or previous.location == shot.location
                    or seen[shot.returns_to].location != shot.location):
                raise ValueError("A return must name an earlier nonadjacent shot in the same location.")
        elif (shot.returns_to is not None or ((index == 0) != (shot.transition == "establish"))
                or (index and (shot.transition == "stay") != (previous.location == shot.location))):
            raise ValueError("The declared geography transition does not match the shot plan.")
        seen[shot.shot_id], previous = shot, shot
        requirements.add(shot.requirement_id)
    return {"profile": PROFILE, "fps": FPS, "shot_frames": SHOT_FRAMES, "scope": FIXTURE_SCOPE.to_dict(),
            "shots": [asdict(shot) for shot in shots]}


def geography_binding_digest(shots):
    """Identity of an independently authored fixture plan; not authorization."""
    return digest_json(_plan(shots))


def _observe_frame(rgb):
    for name, target in _COLORS.items():
        blocks = zip(_SAMPLES, (target, tuple(255 - c for c in target)), strict=True)
        if all(all(abs(rgb[pos + chan] - colors[chan]) <= 8 for pos in positions for chan in range(3))
               for positions, colors in blocks):
            return name
    return None


def _full_rgb(runner, directory):
    raw = runner.run("ffprobe", [*_MOV, "-show_entries",
        "stream=codec_type,codec_name,width,height,time_base:frame=best_effort_timestamp", "-of", "json",
        "clip.mp4"], cwd=directory, timeout=12, output_limit=65_536)
    measured = json.loads(raw)
    if (type(measured) is not dict or measured.get("streams") != [
            {"codec_type": "video", "codec_name": "h264", "width": WIDTH, "height": HEIGHT, "time_base": "1/15360"}]
            or type(measured.get("frames")) is not list
            or len(measured["frames"]) != SHOT_FRAMES
            or any(type(row) is not dict or type(row.get("best_effort_timestamp")) is not int
                   or row["best_effort_timestamp"] != frame * 512 for frame, row in enumerate(measured["frames"]))):
        raise ValueError("Native clock or stream profile changed.")
    rgb = runner.run("ffmpeg", ["-nostdin", "-xerror", "-err_detect", "explode", *_MOV, "-i", "clip.mp4",
        "-map", "0:v:0", "-an", "-sn", "-dn", "-fps_mode", "passthrough", "-c:v", "rawvideo", "-threads:v", "1",
        "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
        cwd=directory, timeout=12, output_limit=_RGB_BYTES + 1)
    if len(rgb) != _RGB_BYTES:
        raise ValueError("Full RGB decode did not match the native clock.")
    return rgb


def _decode(assets, shot, runner):
    asset = assets.get(shot.footage_revision_id)
    if (asset.sha256 != shot.footage_sha256 or asset.kind != "video" or asset.provenance != "synthetic_offline"
            or asset.asset_id != shot.shot_id or type(asset.size_bytes) is not int or not 0 < asset.size_bytes <= _MAX_MP4):
        raise Conflict("Scoped fixture custody changed.")
    # The decoder sees only an exact bounded copy from a no-follow regular
    # descriptor. Scratch never changes retained workspace or approval state.
    path = assets.path(asset, verify=False)
    with TemporaryDirectory(prefix="geography-fixture-") as directory:
        directory = Path(directory)
        staged = directory / "clip.mp4"
        first = _sealed_bytes(path, _MAX_MP4, runner, copy_to=staged)
        if (first.size_bytes, first.sha256) != (asset.size_bytes, asset.sha256):
            raise Conflict("Scoped fixture bytes changed.")
        rgb = _full_rgb(runner, directory)
        after = _sealed_bytes(staged, _MAX_MP4, runner)
        if (after.size_bytes, after.sha256) != (first.size_bytes, first.sha256):
            raise Conflict("Decoded fixture copy changed.")
    assets.path(asset, verify=True)
    return rgb


def assess_synthetic_geography(shots, *, assets, expected_binding_sha256):
    """Private calibration only, for a trusted, independently pinned authored fixture.

    No ordinary store, arbitrary path/URL, model critic, repaired export,
    creative verdict or grant. Expected colors are labels in a test codebook,
    not visual entity/reference IDs and not a general geography recognition claim.
    """
    result = {"profile": PROFILE, "status": "inconclusive", "creative_status": "not_assessed",
              "production_qualified": False, "repair_authorized": False, "binding_sha256": None, "findings": []}
    if type(assets) is not AssetStore or assets.store.scope != FIXTURE_SCOPE:
        return {**result, "reason": "fixture_scope_unavailable"}
    try:
        identity = geography_binding_digest(shots)
    except (ValueError, TypeError, AttributeError):
        return {**result, "reason": "unsupported_fixture_binding"}
    if not _identifier(expected_binding_sha256, _SHA) or identity != expected_binding_sha256:
        return {**result, "reason": "stale_fixture_binding"}
    runner, findings, observations = ToolRunner(), [], {}
    for shot in shots:
        item = {**asdict(shot), "requested_interval": [shot.start_frame, shot.start_frame + SHOT_FRAMES],
                "status": "inconclusive", "observed_location": None, "decoded_rgb_sha256": None, "evidence": []}
        if shot.footage_revision_id is None:
            item["reason"] = "footage_missing"
        else:
            try:
                rgb = _decode(assets, shot, runner)
                labels = tuple(_observe_frame(rgb[at:at + _FRAME_BYTES]) for at in range(0, len(rgb), _FRAME_BYTES))
                item["decoded_rgb_sha256"] = sha256(rgb).hexdigest()
                # Require temporal coverage over the entire shot rather than
                # accepting matching thumbnails at the selected endpoints.
                item["evidence"] = _intervals(labels, shot.start_frame)
                distinct = set(labels)
                if None in distinct or len(distinct) != 1:
                    item["reason"] = "establishing_view_unavailable"
                else:
                    location, = distinct
                    item["observed_location"] = location
                    anchor = observations.get(shot.returns_to)
                    if location != shot.location:
                        item.update(status="fail", reason="observed_location_conflicts")
                    elif shot.returns_to is not None and (anchor is None or anchor["status"] != "pass"):
                        item["reason"] = "return_anchor_unresolved"
                    else:
                        item.update(status="pass", reason="observed_declared_location")
            except Conflict:
                item["reason"] = "fixture_custody_changed"
            except (MediaError, OSError, ValueError, KeyError, TypeError):
                item["reason"] = "complete_decode_unavailable"
        observations[shot.shot_id] = item
        findings.append(item)
    states = {item["status"] for item in findings}
    verdict = "fail" if "fail" in states else "inconclusive" if "inconclusive" in states else "pass"
    return {**result, "status": verdict, "reason": "synthetic_location_only",
            "binding_sha256": identity, "findings": findings, "fps": FPS}


def _intervals(labels, start):
    # Include unknown intervals (location null); contiguous exact half-open
    # frame times let independent reviewers inspect any ambiguous segment.
    result = []
    for index, label in enumerate(labels, start):
        if result and result[-1]["location"] == label:
            result[-1]["frames"][1] = index + 1
        else:
            result.append({"location": label, "frames": [index, index + 1]})
    return result
