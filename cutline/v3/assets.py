"""Tenant-local immutable measured artifact revisions.

Only trusted handlers/ingestion services call ingest. Public APIs resolve opaque
revision IDs; they never pass user-selected paths or alleged media measurements.
"""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import uuid

from ..db import Conflict
from .execution import canonical

MAX_ASSET_BYTES = 256 * 1024 * 1024
_REVISION = re.compile(r"asset_[a-f0-9]{32}\Z")
_ASSET_ID = re.compile(r"_?[a-z][a-z0-9_-]{0,63}\Z")
_EXTENSIONS = {"video": ".mp4", "audio": ".wav", "image": ".img", "json": ".json", "captions": ".vtt"}
_PROVENANCE = frozenset(("synthetic_offline", "owned_import", "provider_capture", "derived_offline"))


@dataclass(frozen=True)
class AssetRevision:
    asset_id: str
    revision_id: str
    kind: str
    sha256: str
    size_bytes: int
    relative_path: str
    metadata_json: str
    provenance: str
    producer_node_id: str | None = None

    @property
    def metadata(self):
        return json.loads(self.metadata_json)

    def to_dict(self):
        return {"asset_id": self.asset_id, "revision_id": self.revision_id, "kind": self.kind,
                "sha256": self.sha256, "size_bytes": self.size_bytes, "metadata": self.metadata,
                "provenance": self.provenance, "producer_node_id": self.producer_node_id}


class AssetStore:
    def __init__(self, store, *, read_only=False):
        from .store import V3Store
        if type(store) is not V3Store:
            raise Conflict("A trusted scoped execution store is required for artifacts.")
        self.store, self.root = store, store.root
        with self.store.tx(False):
            pass
        # The existing private-media adapters initialize only store, root
        # and directory. Keep the read-only mode in that same contract.
        # Reads use path(); they do not provision a work or asset directory.
        self.directory = None if read_only else self.root / "v3" / "assets"
        if self.directory is not None:
            self.directory = self.private_directory("assets")

    def private_directory(self, name):
        if self.directory is None:
            raise Conflict("This saved asset reader cannot create private directories.")
        if name not in ("assets", "work"):
            raise ValueError("Unknown private artifact directory.")
        current = self.root
        if current.resolve() != current:
            raise Conflict("The workspace asset directory is unavailable.")
        for part in ("v3", name):
            current = current / part
            if current.is_symlink():
                raise Conflict("The workspace asset directory is unavailable.")
            current.mkdir(mode=0o700, exist_ok=True)
            if not current.is_dir() or current.resolve() != current:
                raise Conflict("The workspace asset directory is unavailable.")
        return current

    @staticmethod
    def _metadata(kind, metadata):
        if not isinstance(metadata, dict):
            raise ValueError("Measured artifact metadata must be an object.")
        required = {"video": ("width", "height", "fps_num", "fps_den", "frame_count", "duration_num", "duration_den"),
                    "audio": ("sample_rate", "sample_count", "channels", "sample_width"),
                    "image": ("width", "height")}.get(kind, ())
        if any(type(metadata.get(field)) is not int or not 0 < metadata[field] <= 10**12 for field in required):
            raise ValueError("Measured media metadata is incomplete or invalid.")
        if kind == "audio" and (not 8000 <= metadata["sample_rate"] <= 192000
                                or metadata["channels"] not in (1, 2) or metadata["sample_width"] not in (1, 2, 3, 4)):
            raise ValueError("The measured audio layout is unsupported.")
        if kind == "json" and (not isinstance(metadata.get("schema_version"), str)
                               or not 1 <= len(metadata["schema_version"]) <= 100):
            raise ValueError("A JSON artifact must declare its schema version.")
        encoded = canonical(metadata)
        if len(encoded.encode("utf-8")) > 262144:
            raise ValueError("Measured metadata exceeds its resource limit.")
        return encoded

    def ingest(self, source: Path, *, asset_id, kind, metadata, provenance,
               producer_node_id=None, producer_attempt_id=None) -> AssetRevision:
        if self.directory is None:
            raise Conflict("This saved asset reader cannot ingest media.")
        # A retained AssetStore instance must also respect a later schema hold
        # before reading or copying new artifact bytes.
        with self.store.tx(False):
            pass
        if (not isinstance(asset_id, str) or not _ASSET_ID.fullmatch(asset_id)
                or kind not in _EXTENSIONS or provenance not in _PROVENANCE):
            raise ValueError("Invalid artifact identity, type or provenance.")
        metadata_json = self._metadata(kind, metadata)
        source = Path(source)
        if source.is_symlink():
            raise Conflict("The artifact source is unavailable.")
        revision_id = "asset_" + uuid.uuid4().hex
        relative = "v3/assets/" + revision_id + _EXTENSIONS[kind]
        destination = self.root / relative
        hasher, size = hashlib.sha256(), 0
        temporary = None
        linked = False
        try:
            # Open must itself be nonblocking: a substituted pipe/device cannot
            # be allowed to wait for a peer before its regular-file check.
            source_fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
            with os.fdopen(source_fd, "rb") as incoming:
                info = os.fstat(incoming.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_ASSET_BYTES:
                    raise Conflict("The artifact is empty, oversized or not a regular file.")
                fd, temp_name = tempfile.mkstemp(prefix="pending-", dir=self.directory)
                temporary = Path(temp_name)
                with os.fdopen(fd, "wb") as output:
                    while chunk := incoming.read(1024 * 1024):
                        size += len(chunk)
                        if size > MAX_ASSET_BYTES:
                            raise Conflict("The artifact exceeds the permitted size.")
                        hasher.update(chunk)
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                if size != info.st_size:
                    raise Conflict("The artifact changed while it was being saved.")
            digest = hasher.hexdigest()
            if producer_attempt_id is not None:
                with self.store.tx(False) as cx:
                    previous = cx.execute("SELECT revision_id,sha256,metadata_json,asset_id,kind FROM v3_assets WHERE producer_attempt_id=?",
                                          (producer_attempt_id,)).fetchone()
                if previous:
                    if (previous["sha256"], previous["metadata_json"], previous["asset_id"], previous["kind"]) != (digest, metadata_json, asset_id, kind):
                        raise Conflict("An attempt already saved a different immutable output.")
                    saved = self.get(previous["revision_id"])
                    self.path(saved, verify=True)
                    return saved
            # Hard-link publishes a new name without replacing any prior asset.
            # Temporary and final path share a directory/filesystem.
            os.link(temporary, destination, follow_symlinks=False)
            linked = True
            directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            with self.store.tx() as cx:
                cx.execute("INSERT INTO v3_assets(revision_id,asset_id,kind,sha256,size_bytes,relative_path,metadata_json,provenance,producer_node_id,producer_attempt_id) "
                           "VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (revision_id, asset_id, kind, digest, size, relative, metadata_json, provenance, producer_node_id, producer_attempt_id))
            return self.get(revision_id)
        except (OSError, ValueError) as error:
            raise Conflict("The artifact could not be saved safely. Existing revisions were preserved.") from error
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            if linked:
                with self.store.tx(False) as cx:
                    registered = cx.execute("SELECT 1 FROM v3_assets WHERE revision_id=?", (revision_id,)).fetchone()
                if registered is None:
                    destination.unlink(missing_ok=True)

    def get(self, revision_id) -> AssetRevision:
        if not isinstance(revision_id, str) or not _REVISION.fullmatch(revision_id):
            raise Conflict("The asset is unavailable in this workspace.")
        with self.store.tx(False) as cx:
            row = cx.execute("SELECT asset_id,revision_id,kind,sha256,size_bytes,relative_path,metadata_json,provenance,producer_node_id "
                             "FROM v3_assets WHERE revision_id=?", (revision_id,)).fetchone()
        if row is None:
            raise Conflict("The asset is unavailable in this workspace.")
        return AssetRevision(**dict(row))

    def path(self, asset: AssetRevision, *, verify=True) -> Path:
        if not isinstance(asset, AssetRevision) or self.get(asset.revision_id) != asset:
            raise Conflict("The asset is unavailable in this workspace.")
        if type(asset.size_bytes) is not int or not 0 < asset.size_bytes <= MAX_ASSET_BYTES:
            raise Conflict("The saved asset size is outside the bounded media policy.")
        expected = "v3/assets/" + asset.revision_id + _EXTENSIONS.get(asset.kind, "")
        if asset.relative_path != expected:
            raise Conflict("The saved asset path is invalid.")
        path = self.root / expected
        try:
            if path.resolve() != path or path.is_symlink():
                raise OSError()
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size != asset.size_bytes:
                    raise OSError()
                if verify:
                    digest, observed = hashlib.sha256(), 0
                    while chunk := file.read(min(1024 * 1024, asset.size_bytes - observed + 1)):
                        observed += len(chunk)
                        if observed > asset.size_bytes:
                            raise OSError()
                        digest.update(chunk)
                    if observed != asset.size_bytes or digest.hexdigest() != asset.sha256:
                        raise OSError()
            return path
        except (OSError, RuntimeError):
            raise Conflict("A saved asset is missing or changed. Restore its original bytes; it will not be repurchased.") from None
