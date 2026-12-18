"""Private bounded file custody for factual diagnostics only.

This does not replace AssetStore or affect normal Review/streaming. No
authorization is minted here, and a returned observation is not a path grant.
"""
import hashlib
import os
import stat

from ..db import Conflict
from .assets import AssetRevision, MAX_ASSET_BYTES, _EXTENSIONS


def _sealed_revision(assets, asset, *, capture_limit=None):
    """Verify and optionally consume one bounded opened asset descriptor."""
    if not isinstance(asset, AssetRevision) or assets.get(asset.revision_id) != asset:
        raise Conflict("The asset is unavailable in this workspace.")
    limit = MAX_ASSET_BYTES if capture_limit is None else min(capture_limit, MAX_ASSET_BYTES)
    extension = _EXTENSIONS.get(asset.kind)
    if (type(asset.size_bytes) is not int or not 0 < asset.size_bytes <= limit or not extension
            or asset.relative_path != "v3/assets/" + asset.revision_id + extension
            or not assets.root.is_absolute() or assets.root.anchor != "/" or ".." in assets.root.parts):
        raise Conflict("The asset does not fit the sealed read contract.")
    leaf = asset.revision_id + extension
    directory = assets.root / "v3" / "assets"
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    parent = None

    def key(info):
        return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    try:
        # Anchor each component with a descriptor. A path validated earlier
        # cannot redirect a later open through a substituted ancestor.
        parent = os.open("/", flags)
        for component in (*assets.root.parts[1:], "v3", "assets"):
            child = os.open(component, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        folder = os.fstat(parent)
        fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            observed = os.fstat(stream.fileno())
            if not stat.S_ISREG(observed.st_mode) or observed.st_size != asset.size_bytes:
                raise OSError()
            digest, length = hashlib.sha256(), 0
            captured = bytearray() if capture_limit is not None else None
            while chunk := stream.read(min(1024 * 1024, asset.size_bytes - length + 1)):
                length += len(chunk)
                if length > asset.size_bytes:
                    raise OSError()
                digest.update(chunk)
                if captured is not None:
                    captured.extend(chunk)
            live_folder = os.stat(directory, follow_symlinks=False)
            if (length != asset.size_bytes or digest.hexdigest() != asset.sha256
                    or key(os.fstat(stream.fileno())) != key(observed)
                    or key(os.stat(leaf, dir_fd=parent, follow_symlinks=False)) != key(observed)
                    or not stat.S_ISDIR(live_folder.st_mode)
                    or (live_folder.st_dev, live_folder.st_ino) != (folder.st_dev, folder.st_ino)):
                raise OSError()
            return bytes(captured) if captured is not None else None
    except (OSError, RuntimeError):
        raise Conflict("A saved asset is missing or changed. Restore its original bytes; it will not be repurchased.") from None
    finally:
        if parent is not None:
            os.close(parent)

def read_sealed_bytes(assets, asset: AssetRevision, *, limit):
    if type(limit) is not int or not 0 < limit <= MAX_ASSET_BYTES:
        raise ValueError("A bounded retained asset read is required.")
    return _sealed_revision(assets, asset, capture_limit=limit)

def verify_sealed_bytes(assets, asset: AssetRevision):
    _sealed_revision(assets, asset)
