"""Trusted write-once gain review packets and an owner-only cold reader.

A packet preserves one already completed offline run. It is not a live vault,
a Review session, a provider result, or a publication decision.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from ..db import Conflict
from .execution import canonical, digest_json
from .private_gain_execution import (_SUCCESS, _VERIFY, _event_doc, _producer, _render_evidence,
                                      reopen_private_gain_execution)
from .private_gain_execution_revision import GAIN_EXEC_COMPILER, require_parked_gain_predecessor
from .private_gain_vault import existing_private_gain_assets
from .store import V3Store


_SCHEMA = "cutline.private-gain-review-packet.v1"
_SCOPE = {"account_id": "owner", "workspace_id": "default"}
_MANIFEST = "manifest.json"
_MEDIA = {"mp4": ("candidate.mp4", "video", 64 * 1024 * 1024),
          "vtt": ("captions.vtt", "captions", 1024 * 1024)}
_MANIFEST_MAX = 32 * 1024
_RECEIPT_MAX = 16 * 1024
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
_EXECUTION = re.compile(r"execution_[a-f0-9]{64}\Z")
_ASSET = re.compile(r"asset_[a-f0-9]{32}\Z")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_NEW_FILE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


def _require(ok):
    if not ok:
        raise Conflict("The selected private gain review packet is unavailable.")


def _match(value, pattern):
    return type(value) is str and pattern.fullmatch(value) is not None


def _wire(value):
    return canonical(value).encode("utf-8")


def _media_pin(value, ceiling):
    _require(type(value) is dict and set(value) == {"asset_revision_id", "sha256", "size_bytes"}
             and _match(value["asset_revision_id"], _ASSET) and _match(value["sha256"], _SHA)
             and type(value["size_bytes"]) is int and 0 < value["size_bytes"] <= ceiling)
    return value


def _pin(asset):
    return {"asset_revision_id": asset.revision_id, "sha256": asset.sha256, "size_bytes": asset.size_bytes}


def _manifest(raw, expected, run_id, verify_attempt):
    _require(type(raw) is bytes and 0 < len(raw) <= _MANIFEST_MAX and sha256(raw).hexdigest() == expected)
    data = json.loads(raw)
    _require(type(data) is dict and set(data) == {"schema_version", "scope", "execution_revision_id",
            "run_id", "render_attempt_id", "verify_attempt_id", "receipt_sha256", "verification", "receipt",
            "mp4", "vtt"} and _wire(data) == raw and data["schema_version"] == _SCHEMA and data["scope"] == _SCOPE
             and data["run_id"] == run_id and _match(run_id, _UUID) and data["verify_attempt_id"] == verify_attempt
             and _match(verify_attempt, _UUID) and _match(data["render_attempt_id"], _UUID)
             and data["render_attempt_id"] != verify_attempt and _match(data["execution_revision_id"], _EXECUTION)
             and _match(data["receipt_sha256"], _SHA))
    receipt = data["receipt"]
    rbytes = _wire(receipt)
    _require(type(receipt) is dict and 0 < len(rbytes) <= _RECEIPT_MAX
             and digest_json(receipt) == data["receipt_sha256"]
             and receipt["scope"] == _SCOPE and receipt["run_id"] == run_id and receipt["attempt_id"] == verify_attempt
             and receipt["schema_version"] == "cutline.private-gain-verification.v1"
             and receipt["execution_sha256"] == data["execution_revision_id"].removeprefix("execution_")
             and _match(receipt["parent_receipt_sha256"], _SHA)
             and receipt["publication_authorized"] is False and receipt["creative_verdict"] == "not_assessed")
    verification = _media_pin(data["verification"], _RECEIPT_MAX)
    _require((verification["sha256"], verification["size_bytes"]) == (sha256(rbytes).hexdigest(), len(rbytes))
             and receipt["render"]["attempt_id"] == data["render_attempt_id"])
    measured = receipt["measurements"]
    frames, samples, gain = measured["video_frames"], measured["program_samples"], measured["gain"]
    _require(type(frames) is int and 450 <= frames <= 1800 and type(samples) is int and samples == frames * 1600
             and type(measured["decoded_samples"]) is int and samples <= measured["decoded_samples"] <= samples + 1024
             and gain["outcome"] == "gain_verified" and gain["reason"] == "fixed_offline_attenuation_only"
             and _match(gain["original_pcm_sha256"], _SHA) and _match(gain["adjusted_pcm_sha256"], _SHA)
             and gain["original_pcm_sha256"] != gain["adjusted_pcm_sha256"]
             and _match(gain["decoded_pcm_sha256"], _SHA))
    child, captions = (_media_pin(data[key], _MEDIA[key][2]) for key in ("mp4", "vtt"))
    _require(child == {key: receipt["render"][key] for key in child} and captions == receipt["caption"]
             and len({child["asset_revision_id"], captions["asset_revision_id"], verification["asset_revision_id"]}) == 3)
    return data


def _directory_pin(info):
    _require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)
    return info.st_dev, info.st_ino


def _file_pin(info, ceiling):
    _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o400
             and info.st_nlink == 1 and 0 < info.st_size <= ceiling)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _root_pin(path):
    _require(path.is_absolute() and path.resolve(strict=True) == path)
    return _directory_pin(path.lstat())


def _separate(left, right):
    return not left.is_relative_to(right) and not right.is_relative_to(left)


@contextmanager
def _verified_directory(path, expected):
    _require(_root_pin(path) == expected)
    fd = os.open(path, _DIR_FLAGS)
    try:
        _require(_directory_pin(os.fstat(fd)) == expected and _root_pin(path) == expected)
        yield fd
        _require(_root_pin(path) == expected)
    finally:
        os.close(fd)


def _inventory(fd):
    limits = {_MANIFEST: _MANIFEST_MAX, **{alias: limit for alias, _, limit in _MEDIA.values()}}
    _require(set(os.listdir(fd)) == set(limits))
    return {name: _file_pin(os.stat(name, dir_fd=fd, follow_symlinks=False), limit) for name, limit in limits.items()}


def _read_manifest(fd, expected):
    source = os.open(_MANIFEST, _READ_FLAGS, dir_fd=fd)
    with os.fdopen(source, "rb") as opened:
        _require(_file_pin(os.fstat(opened.fileno()), _MANIFEST_MAX) == expected)
        raw = opened.read(expected[2] + 1)
        _require(len(raw) == expected[2] and _file_pin(os.fstat(opened.fileno()), _MANIFEST_MAX) == expected)
    return raw


@dataclass(frozen=True)
class _PacketAsset:
    revision_id: str
    sha256: str
    size_bytes: int
    alias: str


class _PacketAssets:
    """Only the closed, scoped packet's known file names can be returned."""
    def __init__(self, fd, inventory, files):
        self.fd, self.inventory, self.files = fd, inventory, files

    def path(self, asset, *, verify=False):
        kind = next((key for key, value in self.files.items() if value is asset), None)
        _require(kind is not None and verify is False)
        alias, _, maximum = _MEDIA[kind]
        _require(alias == asset.alias and _file_pin(os.stat(alias, dir_fd=self.fd, follow_symlinks=False), maximum)
                 == self.inventory[alias])
        return Path(f"/proc/self/fd/{self.fd}") / alias

    def check_bytes(self, asset):
        alias = asset.alias
        fd = os.open(self.path(asset), _READ_FLAGS)
        with os.fdopen(fd, "rb") as opened:
            expected = self.inventory[alias]
            _require(_file_pin(os.fstat(opened.fileno()), asset.size_bytes) == expected and expected[2] == asset.size_bytes)
            digest, count = sha256(), 0
            while block := opened.read(min(1024 * 1024, asset.size_bytes - count + 1)):
                count += len(block)
                _require(count <= asset.size_bytes)
                digest.update(block)
            _require(count == asset.size_bytes and digest.hexdigest() == asset.sha256
                     and _file_pin(os.fstat(opened.fileno()), asset.size_bytes) == expected)


@dataclass(frozen=True)
class GainReviewBundle:
    root: Path
    root_pin: tuple[int, int]
    files: tuple
    manifest_sha256: str
    run_id: str
    verify_attempt: str

    _profile = "gain"
    _root_env = "CUTLINE_V3_PRIVATE_GAIN_REVIEW_PACKET"
    _digest_env = "CUTLINE_V3_PRIVATE_GAIN_REVIEW_SHA256"
    _validate_manifest = staticmethod(_manifest)

    def _extra_status(self, data):
        return {}

    @classmethod
    def from_startup(cls, environment, app_root, run_id, verify_attempt):
        root_text = environment.get(cls._root_env, "")
        expected = environment.get(cls._digest_env, "")
        root = Path(root_text)
        _require(root_text and _separate(root, app_root) and _match(expected, _SHA))
        pin = _root_pin(root)
        with _verified_directory(root, pin) as directory:
            inventory = _inventory(directory)
            cls._validate_manifest(_read_manifest(directory, inventory[_MANIFEST]), expected, run_id, verify_attempt)
        return cls(root, pin, tuple(sorted(inventory.items())), expected, run_id, verify_attempt)

    def read(self, path):
        from .api import API_VERSION, Artifact
        from .private_native_readback import (SCHEMA, URL, _DOWNLOAD, _STREAM_CUSTODY, _seal)

        body = None
        try:
            value, body = self._read_bound(path, API_VERSION, Artifact, SCHEMA, URL, _DOWNLOAD, _seal)
            if body is not None:
                custody = _STREAM_CUSTODY.get()
                if custody is not None:
                    custody.append(body)
            return value
        except BaseException:
            if body is not None:
                body.close()
            raise

    def _read_bound(self, path, api_version, artifact, schema, url, pattern, seal):
        body = None
        try:
            with _verified_directory(self.root, self.root_pin) as directory:
                value, body = self._read_in(directory, path, api_version, artifact, schema, url, pattern, seal)
            return value, body
        except BaseException:
            if body is not None:
                body.close()
            raise

    def _read_in(self, directory, path, api_version, artifact, schema, url, pattern, seal):
        download = pattern.fullmatch(path)
        _require(path == url or download is not None)
        inventory = _inventory(directory)
        _require(tuple(sorted(inventory.items())) == self.files)
        data = self._validate_manifest(_read_manifest(directory, inventory[_MANIFEST]), self.manifest_sha256,
                                       self.run_id, self.verify_attempt)
        receipt_digest = data["receipt_sha256"]
        if download:
            wanted, target = download.groups()
            # Reject a stale/wrong artifact pin before opening either media file.
            _require(wanted == receipt_digest)
        files = {kind: _PacketAsset(data[kind]["asset_revision_id"], data[kind]["sha256"],
                                   data[kind]["size_bytes"], spec[0]) for kind, spec in _MEDIA.items()}
        scope = _PacketAssets(directory, inventory, files)
        body = None
        try:
            if download:
                other = "vtt" if target == "mp4" else "mp4"
                scope.check_bytes(files[other])
                asset = files[target]
                content = "video/mp4" if target == "mp4" else "text/vtt; charset=utf-8"
                body = seal(scope, asset, _MEDIA[target][2])
            else:
                for asset in files.values():
                    scope.check_bytes(asset)
            _require(_inventory(directory) == inventory and _root_pin(self.root) == self.root_pin)
            if body is not None:
                filename = "private-native-" + self._profile.replace("_", "-") + "." + target
                return artifact(body, content, filename, asset.sha256, asset.size_bytes), body
            return {"api_version": api_version, "schema_version": schema, "profile": self._profile,
                    **self._extra_status(data),
                    "scope": _SCOPE, "run_id": self.run_id, "execution_revision_id": data["execution_revision_id"],
                    "render_attempt_id": data["render_attempt_id"], "verify_attempt_id": self.verify_attempt,
                    "receipt_sha256": receipt_digest, "technical_status": "pass", "creative_status": "not_assessed",
                    "measured_frames": data["receipt"]["measurements"]["video_frames"],
                    "native_committed_render_verified": True, "retained_snapshot": True,
                    "production_qualified": False, "publication_authorized": False,
                    "provider_dispatch_authorized": False,
                    "downloads": {kind: {"path": f"{url}/{receipt_digest}/{kind}", "revision_id": asset.revision_id,
                                         "sha256": asset.sha256, "bytes": asset.size_bytes}
                                  for kind, asset in files.items()}}, None
        except BaseException:
            if body is not None:
                body.close()
            raise


def _pinned_gain(store, run_id, verify_attempt):
    _require(type(store) is V3Store and store._private_compiler == GAIN_EXEC_COMPILER
             and store.scope.to_dict() == _SCOPE and _match(run_id, _UUID) and _match(verify_attempt, _UUID))
    receipt = reopen_private_gain_execution(store, run_id)
    _require(receipt["attempt_id"] == verify_attempt)
    assets = existing_private_gain_assets(store)
    with store.tx(False, share_reads=True) as cx:
        revision = store._read_revision(cx, run_id)
        parked = require_parked_gain_predecessor(cx, store.root, revision)
        row = cx.execute("SELECT state,cancel_requested FROM v3_runs WHERE id=?", (run_id,)).fetchone()
        _require(row is not None and tuple(row) == ("review", 0))
        verified = _producer(cx, run_id, revision.nodes[1].node_id)
        render, render_stage = _render_evidence(cx, store, run_id, revision)
        artifact = assets.get(verified["asset_revision_id"])
        terminal = _event_doc(cx, run_id, revision.nodes[1].node_id, _SUCCESS)
        _require(_confirmed_receipt(cx, run_id, revision, receipt, render, render_stage, parked, verified,
                                   artifact, terminal))
        video = assets.get(render["asset_revision_id"])
        captions = assets.get(receipt["caption"]["asset_revision_id"])
        _require(video.kind == _MEDIA["mp4"][1] and captions.kind == _MEDIA["vtt"][1]
                 and _pin(video) == {key: render[key] for key in _pin(video)} and _pin(captions) == receipt["caption"])
        body = {"schema_version": _SCHEMA, "scope": _SCOPE, "run_id": run_id,
                "execution_revision_id": revision.revision_id, "render_attempt_id": render["attempt_id"],
                "verify_attempt_id": verify_attempt, "receipt_sha256": digest_json(receipt),
                "verification": _pin(artifact), "receipt": receipt, "mp4": _pin(video), "vtt": _pin(captions)}
        raw = _wire(body)
        _manifest(raw, sha256(raw).hexdigest(), run_id, verify_attempt)
        return raw, assets, (video, captions)


def _confirmed_receipt(cx, run_id, revision, receipt, render, render_stage, parked, verified, artifact, terminal):
    return (receipt == _event_doc(cx, run_id, revision.nodes[1].node_id, _VERIFY)
            and receipt["attempt_id"] == verified["attempt_id"] and receipt["request_sha256"] == verified["request_digest"]
            and receipt["render"] == render and receipt["render_stage_sha256"] == digest_json(render_stage)
            and receipt["parent_receipt_sha256"] == parked.manifest["parent"]["receipt_sha256"]
            and receipt["parked_sha256"] == parked.digest
            and terminal == {"verification": _pin(artifact), "verify_attempt_id": verified["attempt_id"],
                             "basis_sha256": digest_json(receipt)})


def _copy(asset_store, asset, target, directory, maximum):
    _require(0 < asset.size_bytes <= maximum)
    # The immutable row and exact hash grant no authority to choose another file.
    fd = os.open(asset_store.path(asset, verify=False), _READ_FLAGS)
    with os.fdopen(fd, "rb") as source:
        first = os.fstat(source.fileno())
        _require(stat.S_ISREG(first.st_mode) and first.st_size == asset.size_bytes)
        output = os.open(target, _NEW_FILE, 0o400, dir_fd=directory)
        with os.fdopen(output, "wb") as saved:
            digest, count = sha256(), 0
            while block := source.read(min(1024 * 1024, asset.size_bytes - count + 1)):
                count += len(block)
                _require(count <= asset.size_bytes)
                digest.update(block)
                saved.write(block)
            last = os.fstat(source.fileno())
            _require(count == asset.size_bytes and digest.hexdigest() == asset.sha256
                     and (first.st_dev, first.st_ino, first.st_mtime_ns, first.st_ctime_ns) ==
                         (last.st_dev, last.st_ino, last.st_mtime_ns, last.st_ctime_ns))
            os.fchmod(saved.fileno(), 0o400)
            saved.flush()
            os.fsync(saved.fileno())


def write_private_gain_review_packet(store, run_id, verify_attempt, destination):
    """Trusted local authoring from actual completed evidence; returns startup digest.

    Configure only the digest returned after both directory fsyncs succeed.
    An incomplete package fails the reader's inventory. A failure after the
    final manifest is installed may leave a structurally complete directory;
    it is unvouched, not safe to configure, and must not be removed or
    overwritten automatically. This is not a SQLite or filesystem rollback.
    """
    return _write_review_packet(store, run_id, verify_attempt, destination, _pinned_gain)


def _write_review_packet(store, run_id, verify_attempt, destination, pin_source):
    raw, assets, pinned = pin_source(store, run_id, verify_attempt)
    _require(isinstance(destination, Path) and destination.is_absolute() and _separate(destination, store.root)
             and destination.name not in ("", ".", ".."))
    parent_pin = _root_pin(destination.parent)
    with _verified_directory(destination.parent, parent_pin) as parent:
        os.mkdir(destination.name, mode=0o700, dir_fd=parent)
        directory = os.open(destination.name, _DIR_FLAGS, dir_fd=parent)
        try:
            pin = _directory_pin(os.fstat(directory))
            _require(_root_pin(destination) == pin)
            for (alias, _, limit), asset in zip(_MEDIA.values(), pinned, strict=True):
                _copy(assets, asset, alias, directory, limit)
            after, _, _ = pin_source(store, run_id, verify_attempt)
            _require(after == raw and _root_pin(destination) == pin)
            # Installing the complete manifest name, then removing the
            # staging name, makes the on-disk inventory recognizable. The
            # operator gets a startup pin only after both directory fsyncs.
            # An error after the link is ambiguous: keep all files unchanged.
            staging = ".manifest-pending"
            fd = os.open(staging, _NEW_FILE, 0o400, dir_fd=directory)
            with os.fdopen(fd, "wb") as output:
                os.fchmod(output.fileno(), 0o400)
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            os.link(staging, _MANIFEST, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            os.unlink(staging, dir_fd=directory)
            _inventory(directory)
            os.fsync(directory)
            os.fsync(parent)
        finally:
            os.close(directory)
    return sha256(raw).hexdigest()
