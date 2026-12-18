"""Opt-in native synthetic-slot rehearsal; no output publication or worker integration."""
from collections import Counter
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import time

from ..db import Conflict
from .assets import AssetStore
from .hard_cut_commands import HardCutRecipe, _plan_private_long_silent_hard_cuts, plan_hard_cuts, plan_private_dissolve
from .hard_cut_normalized_evidence import (
    CheckedNormalizedSlot, NormalizedVideoObservation, SealedIntermediate,
    _verify_private_dissolve_slot, _verify_private_long_silent_slot, verify_normalized_slot,
)
from .measured_edit import MAX_AUDIO, MAX_DOCUMENT_BYTES, MAX_SHOTS, MeasuredEdit
from .media_probe import DEFAULT_LIMITS, MediaError, ToolRunner, disk_preflight, preflight_tools


def _check(condition, code, summary):
    if not condition:
        raise MediaError(code, summary, "Use the exact retained synthetic inputs and the reviewed local media profile.")


def _live(runner):
    _check(not runner.cancelled(), "MEDIA_CANCELLED", "The local normalization rehearsal was cancelled.")
    _check(time.monotonic() < runner.deadline, "MEDIA_TIMEOUT", "The local normalization rehearsal timed out.")


def _sealed_bytes(source, limit, runner, *, copy_to=None, seal_private_source=False):
    """Hash one bounded no-follow descriptor; optionally copy those very bytes."""
    _live(runner)
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as stream:
            meta = os.fstat(stream.fileno())
            _check(stat.S_ISREG(meta.st_mode) and 0 < meta.st_size <= limit,
                   "NORMALIZE_BYTES", "A local media stage is empty, nonregular or exceeds its byte limit.")
            checksum, remaining = hashlib.sha256(), meta.st_size
            with copy_to.open("xb") if copy_to is not None else nullcontext() as saved:
                while remaining:
                    _live(runner)
                    block = stream.read(min(1_048_576, remaining))
                    _check(bool(block), "NORMALIZE_BYTES", "A local media file ended before its sealed extent.")
                    checksum.update(block)
                    if saved is not None:
                        saved.write(block)
                    remaining -= len(block)
                _check(not stream.read(1), "NORMALIZE_BYTES", "A local media file grew beyond its sealed extent.")
                if saved is not None:
                    saved.flush()
                    os.fchmod(saved.fileno(), 0o400)
                if seal_private_source:
                    # Only the owned derivative, never a retained source.
                    os.fchmod(stream.fileno(), 0o400)
        return SealedIntermediate(source.name, checksum.hexdigest(), meta.st_size)
    except OSError:
        raise MediaError("NORMALIZE_BYTES", "The local media bytes cannot be sealed safely.") from None


def _times(value, separator):
    # ffprobe reports exact ratios as decimal digit pairs. Reject missing or
    # malformed fields rather than filling in an assumed output clock.
    allowed = type(value) is str and len(value) <= 40
    parts = value.split(separator) if allowed else ()
    if len(parts) != 2 or any(not p.isascii() or not p.isdigit() for p in parts):
        return ()
    return tuple(map(int, parts))


def _tick(value):
    if type(value) is int and abs(value) < 2**53:
        return value
    if type(value) is str and 1 <= len(value) <= 16:
        digits = value[1:] if value.startswith("-") else value
        if digits and digits.isascii() and digits.isdigit():
            candidate = int(value)
            if abs(candidate) < 2**53:
                return candidate
    raise ValueError("native tick is not an exact bounded integer")


def _observation(path, runner, stage_limit):
    threads = str(runner.limits.threads)
    demux = ("-v", "error", "-threads", threads, "-protocol_whitelist", "file", "-f", "mov",
             "-enable_drefs", "0", "-use_absolute_path", "0")
    name = path.name
    first = _sealed_bytes(path, stage_limit, runner)
    runner.run("ffmpeg", ["-nostdin", "-xerror", "-err_detect", "explode", *demux, "-i", name,
                         "-map", "0:v:0", "-an", "-f", "null", "-"], cwd=path.parent, timeout=30)
    raw = runner.run("ffprobe", [*demux, "-show_entries",
        "stream=codec_type,codec_name,pix_fmt,width,height,time_base,sample_aspect_ratio:"
        "frame=best_effort_timestamp,duration,pkt_duration", "-of", "json", name],
        cwd=path.parent, timeout=30)
    final = _sealed_bytes(path, stage_limit, runner)
    _check(first == final, "NORMALIZED_SLOT_BYTES", "Normalization bytes changed during native verification.")
    try:
        data = json.loads(raw)
        streams, frames = data["streams"], data["frames"]
        counts = Counter(row["codec_type"] for row in streams)
        video, = (row for row in streams if row["codec_type"] == "video")
        observed = (frames[-1].get("duration"), frames[-1].get("pkt_duration")) if frames else (None, None)
        last, alternate = (None if raw is None else _tick(raw) for raw in observed)
        if last is not None and alternate is not None and last != alternate:
            raise ValueError("native frame-duration fields disagree")
        return NormalizedVideoObservation(
            final, True, video["codec_name"], video["pix_fmt"], (video["width"], video["height"]),
            (counts["video"], counts["audio"], len(streams) - counts["video"] - counts["audio"]),
            _times(video["sample_aspect_ratio"], ":"), _times(video["time_base"], "/"),
            tuple(_tick(frame["best_effort_timestamp"]) for frame in frames), last if last is not None else alternate)
    except (AttributeError, KeyError, TypeError, ValueError, IndexError, RecursionError):
        raise MediaError("NORMALIZED_SLOT_UNVERIFIED", "Native frame records are unavailable or inconsistent.") from None


def _resolve_rehearsal(edit, asset_store, expected_recipe_sha256, limits, *, long_silent=False, private_dissolve=False):
    """Recompute the admitted recipe from the trusted reopened fixture edit."""
    _check(type(asset_store) is AssetStore and type(edit) is MeasuredEdit,
           "NORMALIZE_SCOPE", "A freshly reopened scoped edit is required.")
    _check(type(edit._json) is str and 0 < len(edit._json) <= MAX_DOCUMENT_BYTES,
           "NORMALIZE_SCOPE", "A bounded measured edit is required.")
    try:
        data = edit.to_dict()
        _check(data["scope"] == asset_store.store.scope.to_dict() and type(data["sources"]) is dict
               and 1 <= len(data["sources"]) <= MAX_SHOTS + MAX_AUDIO,
               "NORMALIZE_SCOPE", "The measured sources are not in this workspace.")
        bound = {s["revision_id"]: asset_store.get(s["revision_id"]) for s in data["sources"].values()}
        _check(all(asset.provenance == "synthetic_offline" for asset in bound.values()),
               "NORMALIZE_SCOPE", "This rehearsal only consumes retained synthetic inputs.")
    except (Conflict, AttributeError, TypeError, ValueError, KeyError, RecursionError) as exc:
        if isinstance(exc, MediaError):
            raise
        raise MediaError("NORMALIZE_SCOPE", "The retained synthetic sources are unavailable.") from None

    _check(type(private_dissolve) is bool and not (long_silent and private_dissolve),
           "NORMALIZE_RECIPE", "The private normalization profiles may not be combined.")
    if private_dissolve:
        planner = plan_private_dissolve
    else:
        planner = _plan_private_long_silent_hard_cuts if long_silent else plan_hard_cuts
    recipe = planner(edit, revision_sizes={key: asset.size_bytes for key, asset in bound.items()}, limits=limits)
    _check(type(expected_recipe_sha256) is str and expected_recipe_sha256 == recipe.sha256,
           "NORMALIZE_RECIPE", "The normalization recipe digest is not the admitted one.")
    return data, bound, recipe


@dataclass(frozen=True)
class _NormalizedAttempt:
    """Valid only while its owning private context is open."""

    cwd: Path
    recipe: HardCutRecipe
    runner: ToolRunner
    slots: tuple[CheckedNormalizedSlot, ...]

    def recheck_retained_bytes(self):
        """Re-bind exact verified video slots immediately before a future mux."""
        _live(self.runner)
        for checked in self.slots:
            stage = self.recipe.normalize[checked.ordinal]
            cap = min(stage.file_limit_bytes, self.recipe.media_limits.max_input_bytes)
            actual = _sealed_bytes(self.cwd / stage.output_name, cap, self.runner)
            _check(actual == checked.sealed, "NORMALIZED_SLOT_BYTES",
                   "Retained normalization bytes differ from the verified slot.")


@contextmanager
def _open_normalized_attempt(edit, *, asset_store, expected_recipe_sha256, ordinals=None,
                              limits=DEFAULT_LIMITS, cancelled=None, long_silent=False, private_dissolve=False):
    """One private process budget and spool for a trusted synthetic rehearsal.

    None selects all contiguous planned slots. A restricted tuple exists for
    the existing single-slot rehearsal; it must never be treated as a
    complete mux input. This context does not run a mux or admit a render.
    """
    if private_dissolve:
        data, bound, recipe = _resolve_rehearsal(edit, asset_store, expected_recipe_sha256, limits,
                                                  long_silent=long_silent, private_dissolve=private_dissolve)
    elif long_silent:
        data, bound, recipe = _resolve_rehearsal(edit, asset_store, expected_recipe_sha256, limits, long_silent=True)
    else:
        data, bound, recipe = _resolve_rehearsal(edit, asset_store, expected_recipe_sha256, limits)
    count = len(recipe.normalize)
    selected = tuple(range(count)) if ordinals is None else ordinals
    _check(type(selected) is tuple and 1 <= len(selected) <= count
           and all(type(i) is int and 0 <= i < count for i in selected)
           and selected == tuple(sorted(set(selected))),
           "NORMALIZE_RECIPE", "Select exact ordered normalization slots without duplicates.")
    planned_by_revision = {slot.revision_id: slot for slot in recipe.inputs}
    needed = {}
    work_items = []
    for ordinal in selected:
        placement = data["video"][ordinal]
        revision = data["sources"][placement["source_id"]]["revision_id"]
        source, planned = bound[revision], planned_by_revision[revision]
        _check(source.kind == "video" and planned.sha256 == source.sha256 and planned.name.endswith(".mp4"),
               "NORMALIZE_SCOPE", "A retained visual source disagrees with its admitted slot.")
        needed[planned.name] = (source, planned)
        stage = recipe.normalize[ordinal]
        cap = min(stage.file_limit_bytes, recipe.media_limits.max_input_bytes, recipe.media_limits.max_output_bytes)
        work_items.append((ordinal, stage, cap, planned.name))

    runner = ToolRunner(limits=recipe.media_limits, cancelled=cancelled)
    _live(runner)
    required = sum(planned.size_bytes for _, planned in needed.values()) + sum(row[2] for row in work_items)
    _check(required <= min(recipe.total_scratch_bytes, recipe.media_limits.max_temporary_bytes),
           "NORMALIZE_BYTES", "The retained normalization spool exceeds its resource envelope.")
    work = asset_store.private_directory("work")
    disk_preflight(work, required_bytes=required, limits=recipe.media_limits)
    with tempfile.TemporaryDirectory(prefix="hard-cut-normalize-", dir=work) as temporary:
        cwd = Path(temporary)
        snapshots = {}
        for name, (source, planned) in needed.items():
            disk_preflight(cwd, required_bytes=planned.size_bytes, limits=recipe.media_limits)
            path = cwd / name
            try:
                source_path = asset_store.path(source, verify=False)
            except Conflict:
                raise MediaError("NORMALIZE_SCOPE", "The retained visual source is unavailable.") from None
            observed = _sealed_bytes(source_path, planned.size_bytes, runner, copy_to=path)
            staged = _sealed_bytes(path, planned.size_bytes, runner)
            expected = (planned.sha256, planned.size_bytes)
            _check((observed.sha256, observed.size_bytes) == expected and (staged.sha256, staged.size_bytes) == expected,
                   "NORMALIZE_SOURCE_HASH", "The same descriptor did not provide the pinned source bytes.")
            snapshots[name] = staged
        preflight_tools(runner, cwd)
        if private_dissolve:
            filters = runner.run("ffmpeg", ["-v", "error", "-filters"], cwd=cwd, timeout=10)
            _check(any(len(row) >= 2 and row[1] == b"xfade" for line in filters.splitlines() if (row := line.split())),
                   "TOOL_CAPABILITY", "The installed FFmpeg lacks the required private xfade filter.")
        if long_silent:
            # Probe support up front, before encoding any normalized slot.
            demuxers = runner.run("ffmpeg", ["-v", "error", "-demuxers"], cwd=cwd, timeout=10)
            _check(any(parts[:2] == [b"D", b"concat"] for line in demuxers.splitlines() if (parts := line.split())),
                   "TOOL_CAPABILITY", "The installed FFmpeg lacks the private serial concat demuxer.")
        checked = []
        verify_slot = (_verify_private_dissolve_slot if private_dissolve else
                       (_verify_private_long_silent_slot if long_silent else verify_normalized_slot))
        for ordinal, stage, cap, input_name in work_items:
            disk_preflight(cwd, required_bytes=cap, limits=recipe.media_limits)
            original = snapshots[input_name]
            input_path = cwd / input_name
            _check(_sealed_bytes(input_path, original.size_bytes, runner) == original,
                   "NORMALIZE_SOURCE_HASH", "The private source snapshot changed before normalization.")
            runner.run("ffmpeg", stage.argv, cwd=cwd, timeout=stage.timeout_seconds, file_limit=cap)
            _check(_sealed_bytes(input_path, original.size_bytes, runner) == original,
                   "NORMALIZE_SOURCE_HASH", "The private source snapshot changed during normalization.")
            normalized = cwd / stage.output_name
            sealed = _sealed_bytes(normalized, cap, runner, seal_private_source=True)
            observation = _observation(normalized, runner, cap)
            checked.append(verify_slot(recipe, ordinal, sealed=sealed, observation=observation))
        attempt = _NormalizedAttempt(cwd, recipe, runner, tuple(checked))
        attempt.recheck_retained_bytes()
        yield attempt


def rehearse_normalize_slot(edit, *, asset_store, expected_recipe_sha256, ordinal,
                             limits=DEFAULT_LIMITS, cancelled=None):
    """Return only temporary native normalization evidence for one fixture slot."""
    with _open_normalized_attempt(edit, asset_store=asset_store, expected_recipe_sha256=expected_recipe_sha256,
                                  ordinals=(ordinal,), limits=limits, cancelled=cancelled) as attempt:
        return attempt.slots[0]
