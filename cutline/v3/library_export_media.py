"""Serve only explicitly selected private offline Library artifacts."""

import hashlib
import os
import re
import stat
from tempfile import SpooledTemporaryFile

from .api import APIError
from .assets import AssetStore
from .compiled_storyboard import _ExistingOwnerReads
from .library_export_selection import current_library_export_binding
from .store import V3Store

ROLES = ("video", "captions", "timeline", "verify")
ASSET = r"asset_[a-f0-9]{32}"
SUFFIX = r"/(" + ASSET + r")/(" + ASSET + r")/(" + ASSET + r")/(" + ASSET + r")/(video|captions|download-video|download-captions)"


def urls(selection):
    prefix = "/api/v3/runs/" + selection["run_id"] + "/library-export-media/"
    prefix += "/".join(selection["artifacts"][role]["revision_id"] for role in ROLES)
    return {action: prefix + "/" + action
            for action in ("video", "captions", "download-video", "download-captions")}


def asset_for(legacy, scope, run_id, revisions, action):
    # Revision IDs describe which bundle to serve; they are not credentials.
    # The HTTP adapter has already authenticated and fixed the workspace.
    current = current_library_export_binding(legacy, scope, run_id)
    expected = tuple(current["artifacts"][role]["revision_id"] for role in ROLES)
    if revisions != expected:
        raise APIError(409, "LIBRARY_EXPORT_SELECTION_STALE", "Choose the current saved export in the Library.")
    role = action.removeprefix("download-")
    pin = current["artifacts"][role]
    reader = AssetStore(V3Store(_ExistingOwnerReads(legacy), scope, initialize=False), read_only=True)
    asset = reader.get(pin["revision_id"])
    if asset.kind != role or asset.sha256 != pin["sha256"]:
        raise APIError(409, "LIBRARY_EXPORT_SELECTION_STALE", "Choose the current saved export in the Library.")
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
                        self.file.write(part[lo - seen:hi - seen])
                    seen = next_offset
                if seen != asset.size_bytes or digest.hexdigest() != asset.sha256 or self.file.tell() != self.size:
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
