"""Authenticated readback of one server-selected offline native-export receipt."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import fcntl
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat
from threading import BoundedSemaphore

from .. import budget_contract
from ..db import Conflict
from ..media import MediaError as LegacyMediaError
from .api import APIError, API_VERSION, Artifact, _RUN
from .assets import AssetRevision, AssetStore, MAX_ASSET_BYTES, _EXTENSIONS
from .execution import TrustedScope, digest_json
from .media_probe import MediaError as NativeMediaError
from .store import V3Store

SCHEMA = "cutline.private-native-readback.v1"
URL = "/api/v3/private-native-export"
_DOWNLOAD = re.compile(rf"{URL}/([0-9a-f]{{64}})/(mp4|vtt)")
_UUID = re.compile(_RUN)
_ASSET = re.compile(r"asset_[a-f0-9]{32}")
_MAX_MEDIA = 64 * 1024 * 1024
_MAX_VTT = 1024 * 1024
_MAX_DATABASE = 32 * 1024 * 1024
_CUSTODY_SLOT = BoundedSemaphore(1)
_DOWNLOAD_SLOT = BoundedSemaphore(1)
_STREAM_CUSTODY = ContextVar("private_native_download_custody", default=None)
_PROFILES = {"silent", "narrated", "dissolve"}


def available_path(path):
    return path == URL or _DOWNLOAD.fullmatch(path) is not None


def unavailable():
    return APIError(404, "PRIVATE_NATIVE_EXPORT_UNAVAILABLE", "The private native export is unavailable.")


def _require(condition):
    if not condition:
        raise Conflict("The configured private native export is unavailable.")


def _pin_directory(path):
    info = path.lstat()
    _require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
             and stat.S_IMODE(info.st_mode) == 0o700 and path.resolve(strict=True) == path)
    return info.st_dev, info.st_ino


def _database_fingerprint(info):
    _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
             and stat.S_IMODE(info.st_mode) & 0o077 == 0 and info.st_nlink == 1
             and 100 <= info.st_size <= _MAX_DATABASE)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _pin_database(path):
    _require(path.resolve(strict=True) == path)
    return _database_fingerprint(path.lstat())


def _quiescent(path):
    # The configured vault is a sealed copy, not a live worker database.
    # WAL or rollback state cannot be reconstructed safely from the main fd.
    for suffix in ("-wal", "-shm", "-journal"):
        _require(not os.path.lexists(str(path) + suffix))


@dataclass(frozen=True)
class PrivateNativeReadback:
    root: Path
    root_pin: tuple[int, int]
    database_pin: tuple[int, int, int, int, int] | None
    v3_pin: tuple[int, int] | None
    assets_pin: tuple[int, int] | None
    profile: str
    run_id: str
    verify_attempt_id: str
    gain_packet: object = None
    narrated_dissolve_packet: object = None

    @classmethod
    def from_startup(cls, environment, app_root):
        root_text = environment.get("CUTLINE_V3_PRIVATE_EXPORT_VAULT", "")
        profile = environment.get("CUTLINE_V3_PRIVATE_EXPORT_PROFILE", "")
        run_id = environment.get("CUTLINE_V3_PRIVATE_EXPORT_RUN", "")
        attempt = environment.get("CUTLINE_V3_PRIVATE_EXPORT_VERIFY_ATTEMPT", "")
        try:
            gain_packet_config = any(environment.get(key) for key in (
                "CUTLINE_V3_PRIVATE_GAIN_REVIEW_PACKET", "CUTLINE_V3_PRIVATE_GAIN_REVIEW_SHA256"))
            narrated_packet_config = any(environment.get(key) for key in (
                "CUTLINE_V3_PRIVATE_NARRATED_DISSOLVE_REVIEW_PACKET",
                "CUTLINE_V3_PRIVATE_NARRATED_DISSOLVE_REVIEW_SHA256"))
            if profile == "gain":
                from .private_gain_review_bundle import GainReviewBundle

                _require(not root_text and not narrated_packet_config)
                packet = GainReviewBundle.from_startup(environment, app_root, run_id, attempt)
                return cls(packet.root, packet.root_pin, None, None, None, profile, run_id, attempt, packet)
            if profile == "narrated_dissolve":
                from .private_narrated_dissolve_review_bundle import NarratedDissolveReviewBundle

                _require(not root_text and not gain_packet_config)
                packet = NarratedDissolveReviewBundle.from_startup(environment, app_root, run_id, attempt)
                return cls(packet.root, packet.root_pin, None, None, None, profile, run_id, attempt,
                           narrated_dissolve_packet=packet)
            _require(not gain_packet_config and not narrated_packet_config)
            root = Path(root_text)
            _require(root.is_absolute() and not root.is_relative_to(app_root) and not app_root.is_relative_to(root)
                     and profile in _PROFILES and bool(_UUID.fullmatch(run_id)) and bool(_UUID.fullmatch(attempt)))
            db = root / "studio.sqlite3"
            app_db = (app_root / "studio.sqlite3").stat()
            db_pin = _pin_database(db)
            _require(db_pin[:2] != (app_db.st_dev, app_db.st_ino))
            _quiescent(db)
            return cls(root, _pin_directory(root), db_pin, _pin_directory(root / "v3"),
                       _pin_directory(root / "v3" / "assets"), profile, run_id, attempt)
        except (Conflict, OSError, RuntimeError, ValueError, TypeError, KeyError, RecursionError):
            return None

    def read(self, path):
        if not _CUSTODY_SLOT.acquire(blocking=False):
            raise unavailable()
        try:
            return self._read(path)
        finally:
            _CUSTODY_SLOT.release()

    def _read(self, path):
        download = _DOWNLOAD.fullmatch(path)
        if path != URL and not download:
            raise unavailable()
        try:
            if self.profile == "gain":
                from .private_gain_review_bundle import GainReviewBundle

                _require(type(self.gain_packet) is GainReviewBundle)
                return self.gain_packet.read(path)
            if self.profile == "narrated_dissolve":
                from .private_narrated_dissolve_review_bundle import NarratedDissolveReviewBundle

                _require(type(self.narrated_dissolve_packet) is NarratedDissolveReviewBundle)
                return self.narrated_dissolve_packet.read(path)
            from .private_claimed_export import reopen_completed_private_export_snapshot

            standalone = _ExistingVault(self)
            store = V3Store(standalone, TrustedScope("owner", "default"), initialize=False,
                            private_claimed_worker=self.profile == "silent",
                            private_narrated_worker=self.profile == "narrated",
                            private_dissolve_worker=self.profile == "dissolve")
            with store.tx(False, share_reads=True, timeout=.25) as cx:
                sizes = {row["kind"]: row["size_bytes"] for row in cx.execute(
                    "SELECT n.kind,a.size_bytes FROM v3_nodes n JOIN v3_assets a ON n.asset_revision_id=a.revision_id "
                    "WHERE n.run_id=? AND n.kind IN ('render','captions') AND n.state='done'", (self.run_id,))}
                _require(0 < sizes.get("render", 0) <= _MAX_MEDIA and 0 < sizes.get("captions", 0) <= _MAX_VTT)
                with _ExistingVaultAssets(store) as assets:
                    receipt = reopen_completed_private_export_snapshot(store, cx, self.run_id, self.verify_attempt_id, assets=assets)
                    _require(receipt is not None and receipt["scope"] == {"account_id": "owner", "workspace_id": "default"}
                             and receipt["run_id"] == self.run_id and receipt["attempt_id"] == self.verify_attempt_id
                             and receipt["technical_verdict"] == "pass" and receipt["native_same_attempt_verified"] is True
                             and receipt["publication_authorized"] is False)
                    if self.profile == "dissolve":
                        _require(receipt["technical_scope"] == "fixed_synthetic_silent_native_dissolve"
                                 and receipt["measurements"]["video_frames"] == 450
                                 and receipt["measurements"]["caption_clock"] ==
                                     {"coverage": "not_applicable", "cue_count": 0, "last_cue_end_ms": 0})
                    digest = digest_json(receipt)
                    video, vtt = (_asset(assets, receipt["assets"][key], kind, ceiling) for key, kind, ceiling in
                                  (("_render", "video", _MAX_MEDIA), ("_captions", "captions", _MAX_VTT)))
                    standalone.assert_identity()
                    if download:
                        expected, kind = download.groups()
                        _require(expected == digest)
                        asset, content, filename, ceiling = ((video, "video/mp4", "private-native-export.mp4", _MAX_MEDIA)
                            if kind == "mp4" else (vtt, "text/vtt; charset=utf-8", "private-native-captions.vtt", _MAX_VTT))
                        body = _seal(assets, asset, ceiling)
                        try:
                            standalone.assert_identity()
                            custody = _STREAM_CUSTODY.get()
                            if custody is not None:
                                custody.append(body)
                            return Artifact(body, content, filename, asset.sha256, asset.size_bytes)
                        except BaseException:
                            body.close()
                            raise
                    return {"api_version": API_VERSION, "schema_version": SCHEMA, "profile": self.profile,
                            "scope": receipt["scope"], "run_id": self.run_id,
                            "execution_revision_id": receipt["execution_revision_id"],
                            "verify_attempt_id": self.verify_attempt_id, "receipt_sha256": digest,
                            "technical_status": "pass", "creative_status": "not_assessed",
                            "measured_frames": receipt["measurements"]["video_frames"],
                            "native_same_attempt_verified": True, "publication_authorized": False,
                            "production_qualified": False, "provider_dispatch_authorized": False,
                            "downloads": {
                                "mp4": {"path": f"{URL}/{digest}/mp4", "revision_id": video.revision_id,
                                        "sha256": video.sha256, "bytes": video.size_bytes},
                                "vtt": {"path": f"{URL}/{digest}/vtt", "revision_id": vtt.revision_id,
                                        "sha256": vtt.sha256, "bytes": vtt.size_bytes}}}
        except (LegacyMediaError, NativeMediaError):
            # Media errors can include diagnostics about inaccessible saved
            # inputs; no private receipt, path, or custody reason is disclosed.
            raise unavailable() from None
        except (Conflict, OSError, sqlite3.Error, ValueError, KeyError, AttributeError, TypeError, RecursionError, RuntimeError):
            # Hide profile, paths, run existence, and structural failure details.
            raise unavailable() from None


class _ExistingVault:
    """The private reader receives a literal existing, no-write V3 backing store."""
    allow_legacy_key = False
    account_budget = None

    def __init__(self, settings):
        self.settings = settings
        self.root = settings.root
        self.db = self.root / "studio.sqlite3"
        self.assert_identity()
        fd = os.open(self.db, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            _require(_database_fingerprint(os.fstat(source.fileno())) == settings.database_pin)
            # SQLite connects to these bytes, never to the named file. The
            # worker is stopped and the copy checkpointed in DELETE mode;
            # a WAL-mode header or a sidecar cannot qualify for readback.
            length = settings.database_pin[2]
            self.image = source.read(length + 1)
            _require(len(self.image) == length and self.image[:16] == b"SQLite format 3\0"
                     and self.image[18:20] == b"\x01\x01"
                     and _database_fingerprint(os.fstat(source.fileno())) == settings.database_pin)
        self.assert_identity()

    def assert_identity(self):
        _require(_pin_directory(self.root) == self.settings.root_pin
                 and _pin_database(self.db) == self.settings.database_pin
                 and _pin_directory(self.root / "v3") == self.settings.v3_pin
                 and _pin_directory(self.root / "v3" / "assets") == self.settings.assets_pin)
        _quiescent(self.db)

    @contextmanager
    def tx(self, write=True, *, timeout=.25):
        _require(write is False)
        self.assert_identity()
        connection = sqlite3.connect(":memory:", isolation_level=None, timeout=timeout)
        try:
            connection.deserialize(self.image)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA trusted_schema=OFF")
            connection.execute("BEGIN")
            budget_contract.validate(connection, self.root)
            yield connection
            self.assert_identity()
        except budget_contract.BudgetContractError:
            raise Conflict("The isolated workspace history is unavailable.") from None
        finally:
            connection.close()


class _ExistingVaultAssets(AssetStore):
    def __init__(self, store):
        super().__init__(store)
        self._directory_fd = None

    def private_directory(self, name):
        _require(name == "assets" and type(self.store.legacy) is _ExistingVault)
        self.store.legacy.assert_identity()
        return self.root / "v3" / "assets"

    def __enter__(self):
        settings = self.store.legacy.settings
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        parent = None
        try:
            for piece, expected in ((self.root, settings.root_pin), ("v3", settings.v3_pin),
                                    ("assets", settings.assets_pin)):
                child = os.open(piece, flags, dir_fd=parent)
                if parent is not None:
                    os.close(parent)
                parent = child
                info = os.fstat(parent)
                _require(stat.S_ISDIR(info.st_mode) and (info.st_dev, info.st_ino) == expected
                         and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)
            self._directory_fd, parent = parent, None
            return self
        finally:
            if parent is not None:
                os.close(parent)

    def __exit__(self, *_):
        if self._directory_fd is not None:
            fd, self._directory_fd = self._directory_fd, None
            os.close(fd)

    def ingest(self, *_args, **_kwargs):
        raise Conflict("The configured vault may only read existing assets.")

    def path(self, asset, *, verify=True):
        self.store.legacy.assert_identity()
        _require(self._directory_fd is not None and isinstance(asset, AssetRevision)
                 and _ASSET.fullmatch(asset.revision_id) and self.get(asset.revision_id) == asset
                 and asset.kind in _EXTENSIONS and type(asset.size_bytes) is int
                 and 0 < asset.size_bytes <= MAX_ASSET_BYTES)
        name = asset.revision_id + _EXTENSIONS[asset.kind]
        _require(asset.relative_path == "v3/assets/" + name)
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                     dir_fd=self._directory_fd)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            _require(stat.S_ISREG(info.st_mode) and info.st_size == asset.size_bytes)
            if verify:
                digest, observed = hashlib.sha256(), 0
                while block := source.read(min(1024 * 1024, asset.size_bytes - observed + 1)):
                    observed += len(block)
                    _require(observed <= asset.size_bytes)
                    digest.update(block)
                _require(observed == asset.size_bytes and digest.hexdigest() == asset.sha256)
        # All consumers use O_NOFOLLOW on the final component. The parent
        # reference is the original verified directory fd, not a mutable path.
        return Path(f"/proc/self/fd/{self._directory_fd}") / name


def _asset(assets, entry, kind, ceiling):
    asset = assets.get(entry["asset_revision_id"])
    _require(asset.kind == kind and (asset.sha256, asset.size_bytes) == (entry["sha256"], entry["size_bytes"])
             and 0 < asset.size_bytes <= ceiling)
    return asset


class _SealedDownload:
    """Single-response custody: the HTTP Range reader opens only sealed bytes."""
    def __init__(self, fd):
        self.fd = fd

    def open(self, mode):
        _require(mode == "rb" and self.fd is not None)
        # A separate file description has an independent seek offset.
        return open(f"/proc/self/fd/{self.fd}", "rb")

    def close(self):
        if getattr(self, "fd", None) is not None:
            fd, self.fd = self.fd, None
            try:
                os.close(fd)
            finally:
                _DOWNLOAD_SLOT.release()

    def __del__(self):
        self.close()


class _PrivateDownloadResponse:
    """Own the sealed original and its ordinary FilePart iterator until close."""
    def __init__(self, part, body):
        self.part, self.body, self.remaining = part, body, part.size
        self._iterator = None

    def __iter__(self):
        return self

    def __next__(self):
        if self.body is None:
            raise StopIteration
        try:
            if self._iterator is None:
                self._iterator = iter(self.part)
            chunk = next(self._iterator)
            self.remaining -= len(chunk)
            if self.remaining <= 0:
                # The final returned chunk is already a byte copy; release
                # even if a consumer retains the body without another next().
                self.close()
            return chunk
        except BaseException:
            self.close()
            raise

    def close(self):
        body, self.body = self.body, None
        if body is None:
            return
        iterator, self._iterator = self._iterator, None
        self.part = None
        try:
            if iterator is not None:
                iterator.close()
        finally:
            body.close()


def install_private_stream_lifetime(studio):
    """Wrap only opted-in sealed download responses, not ordinary WSGI or FilePart."""
    dispatch = studio._dispatch

    def dispatch_with_private_custody(environ, start):
        method, path = environ["REQUEST_METHOD"], environ["PATH_INFO"]
        if method not in ("GET", "HEAD"):
            return dispatch(environ, start)
        if not _DOWNLOAD.fullmatch(path):
            if getattr(studio, "v3_offline_normalization", None) is None:
                return dispatch(environ, start)
            from .offline_normalization_review import DOWNLOAD
            if not DOWNLOAD.fullmatch(path):
                return dispatch(environ, start)
        custody, transferred = [], None
        token = _STREAM_CUSTODY.set(custody)
        try:
            result = dispatch(environ, start)
            # Pinned Studio owns authentication, status, HEAD and Range.
            # Only the actual FilePart with the exact sealed path receives
            # an iterable lifecycle adapter; not arbitrary response data.
            if len(custody) == 1 and getattr(result, "path", None) is custody[0]:
                wrapped = _PrivateDownloadResponse(result, custody[0])
                transferred = custody[0]
                return wrapped
            return result
        finally:
            _STREAM_CUSTODY.reset(token)
            for body in custody:
                if body is not transferred:
                    body.close()

    studio._dispatch = dispatch_with_private_custody


def _seal(assets, asset, ceiling):
    _require(0 < asset.size_bytes <= ceiling and _DOWNLOAD_SLOT.acquire(blocking=False))
    fd = None
    try:
        fd = os.memfd_create("cutline-private-native-download", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
        path = assets.path(asset, verify=False)
        src = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        with os.fdopen(src, "rb") as source, os.fdopen(os.dup(fd), "wb") as target:
            first = os.fstat(source.fileno())
            _require(stat.S_ISREG(first.st_mode) and first.st_size == asset.size_bytes)
            digest, copied = hashlib.sha256(), 0
            while block := source.read(min(1024 * 1024, asset.size_bytes - copied + 1)):
                copied += len(block)
                _require(copied <= asset.size_bytes)
                digest.update(block)
                target.write(block)
            target.flush()
            last = os.fstat(source.fileno())
            _require(copied == asset.size_bytes and digest.hexdigest() == asset.sha256
                     and (first.st_dev, first.st_ino, first.st_mtime_ns, first.st_ctime_ns) ==
                         (last.st_dev, last.st_ino, last.st_mtime_ns, last.st_ctime_ns))
        seals = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, seals)
        _require(fcntl.fcntl(fd, fcntl.F_GET_SEALS) == seals and os.fstat(fd).st_size == asset.size_bytes)
        result = _SealedDownload(fd)
    except BaseException:
        if fd is not None:
            os.close(fd)
        _DOWNLOAD_SLOT.release()
        raise
    return result
