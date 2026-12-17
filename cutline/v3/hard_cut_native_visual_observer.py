"""Actual #87 synthetic visual crops, inside an owning private hard-cut attempt."""
import hashlib
import os
import re
import stat

from .hard_cut_final_evidence import _boundary_expectations
from .hard_cut_final_markers import (
    CandidateMarkerCrops, SyntheticMarkerSource, SyntheticSourceCalibration, classify_private_boundary_crops,
)
from .hard_cut_native_normalize import _check, _live, _sealed_bytes
from .media_probe import MediaError, disk_preflight


_SIDE = 16
_CROP_BYTES = _SIDE ** 2
_MAX_CROPS = 10
_CONTROL_LIMIT = 4_096  # One ephemeral framehash at a time; below planner control reserve.
_FRAMEHASH = "observed-marker.framehash"
_TIME_BASE = 15_360
_TICKS_PER_FRAME = 512
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_UINT = re.compile(r"(?:0|[1-9][0-9]{0,8})\Z")
_MOV = ("-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0")


def _crop_args(name, frames, threads):
    # Selection locates actual frames; framehash observes the preserved native
    # PTS and independently hashes each ordered raw crop from the same decode.
    expr = "+".join(f"eq(n\\,{frame})" for frame in frames)
    filters = f"[0:v:0]select={expr},crop=16:16:352:632,format=gray,split=2[pixels][clock]"
    output = ("-c:v", "rawvideo", "-pix_fmt", "gray", "-threads:v", "1",
              "-fps_mode:v", "passthrough", "-enc_time_base:v", "1:15360", "-frames:v", str(len(frames)))
    return ["-nostdin", "-n", "-v", "error", "-xerror", "-err_detect", "explode", "-copyts",
            "-threads", str(threads), "-filter_complex_threads", "1", *_MOV, "-i", name,
            "-filter_complex", filters, "-map", "[pixels]", *output, "-f", "rawvideo", "-",
            "-map", "[clock]", *output, "-f", "framehash", "-hash", "sha256", _FRAMEHASH]


def _read_control(path, runner):
    _live(runner)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            _check(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= _CONTROL_LIMIT, "FINAL_MARKER_NATIVE_CLOCK",
                   "The independent marker framehash is not complete bounded evidence.")
            data = source.read(info.st_size + 1)
            _check(len(data) == info.st_size, "FINAL_MARKER_NATIVE_CLOCK",
                   "The marker framehash changed while it was read.")
            return data
    except OSError:
        raise MediaError("FINAL_MARKER_NATIVE_CLOCK", "The private native framehash could not be opened safely.") from None


def _native_ticks(lines, pixels, requested):
    """Do not derive timestamps from the recipe or ordinal-only crop data."""
    try:
        raw = lines.decode("ascii", errors="strict").splitlines()
        headers = (
            "#format: frame checksums", "#hash: SHA256",
            "#tb 0: 1/15360", "#media_type 0: video",
            "#codec_id 0: rawvideo", "#dimensions 0: 16x16",
        )
        _check(all(raw.count(header) == 1 for header in headers), "FINAL_MARKER_NATIVE_CLOCK",
               "The observed crop packet clock, hash and format are not the exact native profile.")
        rows = [line for line in raw if line and not line.startswith("#")]
        _check(len(rows) == len(requested) and len(pixels) == len(rows) * _CROP_BYTES,
               "FINAL_MARKER_NATIVE_CLOCK", "The independent crop and presentation row counts disagree.")
        actual = []
        for index, line in enumerate(rows):
            stream, _dts, pts, _duration, size, digest = (val.strip() for val in line.split(","))
            start = index * _CROP_BYTES
            _check(stream == "0" and size == str(_CROP_BYTES) and _UINT.fullmatch(pts)
                   and _SHA.fullmatch(digest)
                   and digest == hashlib.sha256(pixels[start:start + _CROP_BYTES]).hexdigest(),
                   "FINAL_MARKER_NATIVE_CLOCK", "The observed crop bytes do not bind to a genuine native PTS row.")
            actual.append(int(pts))
        _check(tuple(actual) == tuple(frame * _TICKS_PER_FRAME for frame in requested),
               "FINAL_MARKER_NATIVE_CLOCK", "Actual decoded marker timestamps disagree with the requested anchors.")
        return tuple(actual)
    except MediaError:
        raise
    except (ValueError, UnicodeError):
        raise MediaError("FINAL_MARKER_NATIVE_CLOCK", "Decoded marker framehash records are malformed or missing.") from None


def _capture(attempt, name, frames):
    runner, cwd = attempt.runner, attempt.cwd
    limits = attempt.recipe.media_limits
    required = len(frames) * _CROP_BYTES
    _check(type(frames) is tuple and 0 < len(frames) <= _MAX_CROPS
           and all(type(i) is int and 0 <= i < 1800 for i in frames)
           and all(a < b for a, b in zip(frames, frames[1:]))
           and required <= limits.max_tool_output_bytes and _CONTROL_LIMIT <= limits.max_output_bytes,
           "FINAL_MARKER_NATIVE_LIMITS", "The exact sparse crop inventory exceeds its bounded local limits.")
    sidecar = cwd / _FRAMEHASH
    # A single fixed private alias, never overwrite even after a failed attempt.
    _check(not os.path.lexists(sidecar), "FINAL_MARKER_NATIVE_CLOCK", "The ephemeral marker control alias is already occupied.")
    disk_preflight(cwd, required_bytes=_CONTROL_LIMIT, limits=limits)
    try:
        pixels = runner.run("ffmpeg", _crop_args(name, frames, limits.threads),
                            cwd=cwd, timeout=45, output_limit=required, file_limit=_CONTROL_LIMIT)
        actual = _native_ticks(_read_control(sidecar, runner), pixels, frames)
        _live(runner)
        return actual, pixels
    finally:
        sidecar.unlink(missing_ok=True)


def _collect_retained_visual_boundaries(edit, attempt, candidate_seal):
    """Open only the original private recipe aliases and candidate; return no paths."""
    recipe, runner = attempt.recipe, attempt.runner
    data = edit.to_dict()
    stages = tuple(stage.expected_video_frames for stage in recipe.normalize)
    planned = {pin.revision_id: pin for pin in recipe.inputs}
    names, sources = [], []
    for row in data["video"]:
        source = data["sources"][row["source_id"]]
        measure = source["measurements"]
        pin = planned[source["revision_id"]]
        _check(measure["width"] == 720 and measure["height"] == 1280 and measure["fps_num"] == 30
               and measure["fps_den"] == 1 and not row["source_in_frame"]
               and pin.name.endswith(".mp4") and source["sha256"] == pin.sha256
               and source["provenance"] == "synthetic_offline",
               "FINAL_MARKER_NATIVE_PROFILE",
               "This marker rehearsal needs pre-calibrated synthetic 720×1280/30 fps sources from frame zero.")
        names.append(pin.name)
        sources.append(SyntheticMarkerSource(pin.revision_id, pin.sha256, pin.size_bytes, "synthetic_offline"))
    _check(2 <= len(stages) == len(sources) <= 5
           and len({pin.revision_id for pin in sources}) == len(sources)
           and len({pin.sha256 for pin in sources}) == len(sources),
           "FINAL_MARKER_CALIBRATION", "Each supported retained source must be distinct to calibrate its slot.")
    candidate_path = attempt.cwd / recipe.mux.output_name

    def recheck_candidate():
        _check(_sealed_bytes(candidate_path, recipe.mux.file_limit_bytes, runner) == candidate_seal,
               "FINAL_MARKER_CANDIDATE", "The private candidate changed around strict marker observations.")

    def verify_source(name, pin):
        sealed = _sealed_bytes(attempt.cwd / name, pin.size_bytes, runner)
        _check((sealed.sha256, sealed.size_bytes) == (pin.sha256, pin.size_bytes),
               "FINAL_MARKER_CALIBRATION", "The private original source changed around its marker calibration.")

    recheck_candidate()
    observations = []
    for name, pin in zip(names, sources, strict=True):
        verify_source(name, pin)
        _, pixels = _capture(attempt, name, (0,))
        verify_source(name, pin)
        observations.append(SyntheticSourceCalibration(pin, pin, hashlib.sha256(pixels).hexdigest(), pixels))
    recheck_candidate()
    frames = tuple(mark.presentation_tick // _TICKS_PER_FRAME for mark in _boundary_expectations(stages))
    pts, pixels = _capture(attempt, candidate_path.name, frames)
    final_seal = _sealed_bytes(candidate_path, recipe.mux.file_limit_bytes, runner)
    for name, pin in zip(names, sources, strict=True):
        verify_source(name, pin)
    facts = classify_private_boundary_crops(stages, tuple(sources), tuple(observations),
        CandidateMarkerCrops(candidate_seal, final_seal, pts, hashlib.sha256(pixels).hexdigest(), pixels),
        crop_limit_bytes=min(recipe.media_limits.max_tool_output_bytes, _MAX_CROPS * _CROP_BYTES))
    _live(runner)
    return facts
