"""Serve only explicitly selected private offline Library artifacts."""

import hashlib
import os
import re
import shutil
import stat
from pathlib import Path
from tempfile import SpooledTemporaryFile, TemporaryDirectory
from threading import BoundedSemaphore

from .api import APIError
from .assets import AssetStore
from .compiled_storyboard import _ExistingOwnerReads
from .library_export_selection import current_library_export_binding
from .media_probe import DEFAULT_LIMITS, MediaError, ToolRunner
from .store import V3Store

ROLES = ("video", "captions", "timeline", "verify")
ASSET = r"asset_[a-f0-9]{32}"
SUFFIX = r"/(" + ASSET + r")/(" + ASSET + r")/(" + ASSET + r")/(" + ASSET + r")/(poster|video|captions|download-video|download-captions)"


def urls(selection):
    prefix = "/api/v3/runs/" + selection["run_id"] + "/library-export-media/"
    prefix += "/".join(selection["artifacts"][role]["revision_id"] for role in ROLES)
    return {action: prefix + "/" + action
            for action in ("poster", "video", "captions", "download-video", "download-captions")}


def filename_for(run, revision, role):
    suffix = {"video": "mp4", "captions": "vtt"}[role]
    return f"reelfurnace-{run}-{revision}.{suffix}"


def _asset(legacy, scope, selection, role):
    pin = selection["artifacts"][role]
    reader = AssetStore(V3Store(_ExistingOwnerReads(legacy), scope, initialize=False), read_only=True)
    asset = reader.get(pin["revision_id"])
    if asset.kind != role or asset.sha256 != pin["sha256"]:
        raise APIError(409, "LIBRARY_EXPORT_SELECTION_STALE", "Choose the current saved export in the Library.")
    return asset, reader


def export_details(legacy, scope, selected):
    # The exact verifier already checked render metadata against the retained
    # measured report. Read only the immutable registration with its checksum.
    asset, _ = _asset(legacy, scope, selected, "video")
    observed = asset.metadata
    clean = {"width": observed.get("width"), "height": observed.get("height"),
             "frame_count": observed.get("frame_count")}
    if (any(type(number) is not int or number <= 0 for number in clean.values())
            or clean["frame_count"] != selected["duration_frames"]):
        raise APIError(409, "LIBRARY_EXPORT_SELECTION_STALE", "Choose the current saved export in the Library.")
    rid = selected["run_id"]
    return {**clean, "fps": selected["fps"], "video_filename": filename_for(rid, asset.revision_id, "video"),
            "captions_filename": filename_for(rid, selected["artifacts"]["captions"]["revision_id"], "captions"),
            "video_format": "MP4", "captions_format": "WebVTT"}


def asset_for(legacy, scope, run_id, revisions, action):
    # Revision IDs describe which bundle to serve; they are not credentials.
    # The HTTP adapter has already authenticated and fixed the workspace.
    current = current_library_export_binding(legacy, scope, run_id)
    expected = tuple(current["artifacts"][role]["revision_id"] for role in ROLES)
    if revisions != expected:
        raise APIError(409, "LIBRARY_EXPORT_SELECTION_STALE", "Choose the current saved export in the Library.")
    role = "video" if action == "poster" else action.removeprefix("download-")
    asset, reader = _asset(legacy, scope, current, role)
    return asset, reader.path(asset, verify=False)


def byte_window(size, header):
    if not header:
        return 0, size - 1
    match = re.fullmatch(r"bytes=(\d{0,16})-(\d{0,16})", header)
    if not match or not any(match.groups()):
        return None
    first, last = match.groups()
    if not first:
        return (max(0, size - int(last)), size - 1) if int(last) else None
    begin, end = int(first), min(int(last), size - 1) if last else size - 1
    return (begin, end) if 0 <= begin <= end < size else None


class VerifiedWindow:
    """Retain only the verified response window, never reopen the media after hashing."""

    def __init__(self, asset, path, begin, end):
        self.size = end - begin + 1
        self.file = SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b")
        try:
            _copy_window(asset, path, begin, end, self.file)
            if self.file.tell() != self.size:
                raise OSError("Saved media changed.")
            self.file.seek(0)
        except BaseException:
            self.close()
            raise

    def __iter__(self):
        try:
            while part := self.file.read(128 * 1024):
                yield part
        finally:
            self.close()

    def close(self):
        self.file.close()

def _copy_window(asset, path, begin, end, output):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != asset.size_bytes:
            raise OSError("Saved media changed.")
        seen, digest = 0, hashlib.sha256()
        while part := source.read(min(1024 * 1024, asset.size_bytes - seen + 1)):
            next_offset = seen + len(part)
            if next_offset > asset.size_bytes:
                raise OSError("Saved media changed.")
            digest.update(part)
            lo, hi = max(begin, seen), min(end + 1, next_offset)
            if hi > lo:
                output.write(part[lo - seen:hi - seen])
            seen = next_offset
        if seen != asset.size_bytes or digest.hexdigest() != asset.sha256:
            raise OSError("Saved media changed.")


_POSTER_GATE = BoundedSemaphore(1)
_POSTER_LIMIT = 256 * 1024


def render_poster(asset, path):
    """Decode frame zero from a private verified byte snapshot, never its path.

    Do not retain derivatives or add codec/server writes to Library listing.
    The pixel source is deterministic for the same saved MP4 and local toolchain.
    """
    unavailable = APIError(503, "LIBRARY_POSTER_UNAVAILABLE", "The saved preview is temporarily unavailable.")
    # A blocked poster must not invalidate the saved video or its captions.
    if not _POSTER_GATE.acquire(blocking=False):
        raise unavailable
    try:
        with TemporaryDirectory(prefix="cutline-library-preview-") as work:
            directory = Path(work)
            if shutil.disk_usage(directory).free < asset.size_bytes + DEFAULT_LIMITS.min_free_bytes:
                raise unavailable
            snapshot = directory / "verified-export.mp4"
            with snapshot.open("xb") as output:
                _copy_window(asset, path, 0, asset.size_bytes - 1, output)
            runner = ToolRunner()
            png = runner.run("ffmpeg", [
                "-v", "error", "-nostdin", "-threads", "1", "-filter_threads", "1",
                "-protocol_whitelist", "file,pipe", "-f", "mov", "-enable_drefs", "0",
                "-use_absolute_path", "0", "-noautorotate", "-i", "verified-export.mp4",
                "-map", "0:v:0", "-frames:v", "1", "-vf",
                "scale=240:240:force_original_aspect_ratio=decrease,setsar=1",
                "-c:v", "png", "-threads", "1", "-pix_fmt", "rgb24", "-f", "image2pipe", "pipe:1",
            ], cwd=directory, timeout=8, output_limit=_POSTER_LIMIT)
            if not png.startswith(b"\x89PNG\r\n\x1a\n") or not 33 <= len(png) <= _POSTER_LIMIT:
                raise unavailable
            return png
    except MediaError:
        raise unavailable from None
    finally:
        _POSTER_GATE.release()
