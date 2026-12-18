"""Opt-in Studio bridge to one separately enrolled, owner-controlled media vault.

The app/database remains independent of the vault; neither an HTTP payload
nor a normal workspace budget/catalog can choose or authorize a media source.
"""
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import os
import re
import sqlite3
import stat
from threading import BoundedSemaphore

from ..db import Conflict, Store
from ..media import MediaError as LegacyMediaError
from .api import APIError, API_VERSION, Artifact, _RUN, fields
from .execution import TrustedScope, digest_json
from .media_probe import MediaError
from .private_claimed_export import reopen_completed_private_export_snapshot
from .private_gain_execution import reopen_private_normalization_execution
from .private_gain_execution_revision import compile_private_normalization_revision
from .private_gain_revision import compile_private_gain_execution
from .private_gain_vault import existing_private_gain_assets, require_separate_gain_vault
from .private_gain_worker import PrivateGainWorker
from .private_native_readback import _seal, _STREAM_CUSTODY
from .store import V3Store

URL = "/api/v3/offline-narration-normalization"
DOWNLOAD = re.compile(rf"{URL}/(original|normalized)/([0-9a-f]{{64}})/(mp4|vtt)")
_SCHEMA = "cutline.offline-normalization-review.v1"
_SCOPE = TrustedScope("owner", "default")
_UUID = re.compile(_RUN)
_SHA = re.compile("[a-f0-9]{64}")
_ERRORS = (Conflict, OSError, sqlite3.Error, RuntimeError, ValueError, KeyError, TypeError, AttributeError,
           LegacyMediaError, MediaError)
_CEILINGS = {"mp4": 64 * 1024 * 1024, "vtt": 1024 * 1024}
_READ_SLOT = BoundedSemaphore(1)


def unavailable():
    return APIError(404, "OFFLINE_NORMALIZATION_UNAVAILABLE", "This offline narration check is unavailable.")


def _require(ok):
    if not ok:
        raise Conflict("The exact offline narration source or result could not be verified.")


def _pin(root):
    db = root / "studio.sqlite3"
    rd, info = root.lstat(), db.lstat()
    _require(root.resolve(strict=True) == root and db.resolve(strict=True) == db
             and stat.S_ISDIR(rd.st_mode) and stat.S_ISREG(info.st_mode)
             and rd.st_uid == info.st_uid == os.geteuid()
             and not (rd.st_mode & 0o077) and not (info.st_mode & 0o022) and info.st_nlink == 1)
    return rd.st_dev, rd.st_ino, info.st_dev, info.st_ino


@dataclass(frozen=True)
class OfflineNormalizationReview:
    """One server-selected parent and one deterministic, durable derivative."""
    legacy: Store
    identity: tuple
    parent: str
    parent_verify: str
    parent_sha: str

    @classmethod
    def from_startup(cls, environment, app_root):
        try:
            root = Path(environment.get("CUTLINE_V3_NORMALIZATION_VAULT", ""))
            parent = environment.get("CUTLINE_V3_NORMALIZATION_PARENT_RUN", "")
            verify = environment.get("CUTLINE_V3_NORMALIZATION_PARENT_VERIFY_ATTEMPT", "")
            receipt = environment.get("CUTLINE_V3_NORMALIZATION_PARENT_SHA256", "")
            _require(root.is_absolute() and not root.is_relative_to(app_root) and not app_root.is_relative_to(root)
                     and _UUID.fullmatch(parent) and _UUID.fullmatch(verify) and _SHA.fullmatch(receipt))
            identity = _pin(root)
            app_db = (app_root / "studio.sqlite3").stat()
            _require(identity[2:] != (app_db.st_dev, app_db.st_ino))
            # Refuse app authority, wrong physical marker or vault replacement
            # before constructing the existing local Store (which opens WAL).
            database = root / "studio.sqlite3"
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.25)) as cx:
                require_separate_gain_vault(cx, root)
            _require(_pin(root) == identity)
            instance = cls(Store(root, allow_legacy_key=False, require_existing=True), identity, parent, verify, receipt)
            instance._store(private_gain_admission=True)
            return instance
        except _ERRORS:
            return None

    @property
    def parked_request(self):
        return "studio-normalization-source-v1-" + self.parent_sha

    @property
    def normalization_request(self):
        return "studio-normalization-result-v1-" + self.parent_sha

    def _store(self, **flags):
        _require(_pin(self.legacy.root) == self.identity)
        return V3Store(self.legacy, _SCOPE, initialize=False, **flags)

    def _parent(self):
        parent = self._store(private_narrated_worker=True)
        assets = existing_private_gain_assets(parent)
        with parent.tx(False, share_reads=True, timeout=.25) as cx:
            require_separate_gain_vault(cx, parent.root)
            receipt = reopen_completed_private_export_snapshot(parent, cx, self.parent, self.parent_verify, assets=assets)
            _require(receipt is not None and digest_json(receipt) == self.parent_sha
                     and receipt["technical_scope"] == "fixed_synthetic_narrated_native_profile"
                     and receipt["run_id"] == self.parent and receipt["attempt_id"] == self.parent_verify
                     and receipt["technical_verdict"] == "pass" and receipt["publication_authorized"] is False)
            pins = receipt["assets"]
            tracks = {}
            for key, media in (("mp4", "_render"), ("vtt", "_captions")):
                document = pins[media]
                asset = assets.get(document["asset_revision_id"])
                _require((asset.sha256, asset.size_bytes) == (document["sha256"], document["size_bytes"])
                         and self._accepted_asset(key, asset))
                assets.path(asset, verify=True)
                tracks[key] = asset
        return assets, tracks

    @staticmethod
    def _accepted_asset(kind, asset):
        return (asset.kind == {"mp4": "video", "vtt": "captions"}[kind]
                and asset.provenance == "synthetic_offline"
                and 0 < asset.size_bytes <= _CEILINGS[kind])

    @staticmethod
    def _files(side, sha, tracks):
        return {kind: {"path": f"{URL}/{side}/{sha}/{kind}", "sha256": asset.sha256,
                       "bytes": asset.size_bytes} for kind, asset in tracks.items()}

    def _existing(self, execution):
        request = execution.lookup_request(self.normalization_request)
        if request is None:
            return None
        parked = self._store(private_gain_admission=True)
        precursor = parked.lookup_request(self.parked_request)
        _require(precursor is not None)
        parked_revision = parked.load_revision(precursor["id"])
        parent = parked_revision.manifest["parent"]
        revision = execution.load_revision(request["id"])
        _require((parent["run_id"], parent["attempt_id"], parent["receipt_sha256"]) ==
                 (self.parent, self.parent_verify, self.parent_sha)
                 and (parked_revision.revision_id, parked_revision.digest) ==
                     (precursor["revision_id"], precursor["request_digest"])
                 and (revision.revision_id, revision.digest) ==
                     (request["revision_id"], request["request_digest"])
                 and revision.manifest["parked_run_id"] == precursor["id"]
                 and revision.manifest["parked_execution_sha256"] == parked_revision.digest)
        return request

    def _result(self, execution, run_id, original):
        proof = reopen_private_normalization_execution(execution, run_id)
        _require(proof["parent_receipt_sha256"] == self.parent_sha and proof["publication_authorized"] is False
                 and proof["creative_verdict"] == "not_assessed")
        assets = existing_private_gain_assets(execution)
        render = assets.get(proof["render"]["asset_revision_id"])
        captions = assets.get(proof["caption"]["asset_revision_id"])
        _require(self._accepted_asset("mp4", render) and self._accepted_asset("vtt", captions)
                 and (render.sha256, render.size_bytes) == (proof["render"]["sha256"], proof["render"]["size_bytes"])
                 and captions == original["vtt"]
                 and (captions.sha256, captions.size_bytes) == (proof["caption"]["sha256"], proof["caption"]["size_bytes"]))
        gain = proof["measurements"]["normalization"]["gain_q15"]
        _require(type(gain) is int and 16423 <= gain <= 32768)
        return assets, {"mp4": render, "vtt": captions}, digest_json(proof), gain

    def read(self, path):
        download = DOWNLOAD.fullmatch(path)
        if path != URL and download is None:
            raise unavailable()
        if not _READ_SLOT.acquire(blocking=False):
            raise APIError(503, "OFFLINE_NORMALIZATION_BUSY", "The offline media is being checked. Try again shortly.")
        try:
            if download and download[1] == "original" and download[2] != self.parent_sha:
                raise unavailable()
            original_assets, original = self._parent()
            execution = self._store(private_normalization=True)
            request = None
            state = "ready"
            if not download or download[1] != "original":
                try:
                    request = self._existing(execution)
                    state = "ready" if request is None else request["state"]
                except _ERRORS:
                    state = "incompatible"
            response = {"api_version": API_VERSION, "schema_version": _SCHEMA,
                        "scope": _SCOPE.to_dict(), "source_run_id": self.parent, "source_sha256": self.parent_sha,
                        "provider_dispatch_authorized": False, "publication_authorized": False,
                        "original": self._files("original", self.parent_sha, original), "normalized": None,
                        "status": state if state in {"ready", "queued", "running"} else "held"}
            selected = None
            if download and download[1] == "original":
                selected = (original_assets, original, self.parent_sha)
            elif state == "review":
                try:
                    assets, tracks, digest, gain = self._result(execution, request["id"], original)
                except _ERRORS:
                    response["hold_reason"] = "could_not_verify"
                else:
                    selected = assets, tracks, digest
                    response.update(status="verified", normalized=self._files("normalized", digest, tracks),
                                    result_sha256=digest, level_change="unchanged" if gain == 32768 else "reduced")
            elif state == "hold":
                # No raw worker message, stack, path or meter data on HTTP.
                run = execution.get_run(request["id"])
                reason = (run or {}).get("public_error") or ""
                response["hold_reason"] = ("too_quiet" if reason.startswith("MIX_NORMALIZATION_TOO_QUIET:")
                                           else "outside_trial" if reason.startswith(("MIX_NORMALIZATION_RANGE:",
                                                     "MIX_NORMALIZATION_LEVELS:", "MIX_NORMALIZATION_NO_SIGNAL:"))
                                           else "could_not_verify")
            _require(_pin(self.legacy.root) == self.identity)
            if not download:
                return response
            _require(selected is not None and download[2] == selected[2])
            kind = download[3]
            asset = selected[1][kind]
            sealed = _seal(selected[0], asset, _CEILINGS[kind])
            try:
                _require(_pin(self.legacy.root) == self.identity)
                custody = _STREAM_CUSTODY.get()
                if custody is not None:
                    custody.append(sealed)
                filename = f"cutline-narration-{download[1]}.{kind}"
                return Artifact(sealed, "video/mp4" if kind == "mp4" else "text/vtt; charset=utf-8",
                                filename, asset.sha256, asset.size_bytes)
            except BaseException:
                sealed.close()
                raise
        except _ERRORS:
            raise unavailable() from None
        finally:
            _READ_SLOT.release()

    def start(self, data):
        fields(data, {"api_version", "source_sha256", "confirmed_offline"})
        if data["api_version"] != API_VERSION or data["confirmed_offline"] is not True:
            raise APIError(400, "REQUEST_FIELDS", "Confirm the exact saved narration for offline processing.")
        if data["source_sha256"] != self.parent_sha:
            raise APIError(409, "OFFLINE_NORMALIZATION_STALE", "The saved source changed. Refresh Video reviews.")
        if not _READ_SLOT.acquire(blocking=False):
            raise APIError(503, "OFFLINE_NORMALIZATION_BUSY", "The offline source is being checked. Refresh before trying again.")
        try:
            self._parent()
            execution = self._store(private_normalization=True)
            previous = self._existing(execution)
            if previous is None:
                parked = self._store(private_gain_admission=True)
                revision = compile_private_gain_execution(parent_run_id=self.parent, parent_verify_attempt_id=self.parent_verify,
                    parent_receipt_sha256=self.parent_sha, asset_store=existing_private_gain_assets(parked))
                predecessor = parked.create(revision, request_id=self.parked_request)
                child = compile_private_normalization_revision(predecessor, execution_store=execution)
                execution.create(child, request_id=self.normalization_request)
        except _ERRORS:
            raise APIError(409, "OFFLINE_NORMALIZATION_HELD",
                           "The exact saved narration could not be queued. No new narration was requested.") from None
        finally:
            _READ_SLOT.release()
        return (202, {"api_version": API_VERSION, "schema_version": _SCHEMA, "scope": _SCOPE.to_dict(),
                      "source_sha256": self.parent_sha, "status": "submitted"})

    def tick(self):
        """One local node; the normal paid/store/admission worker never opens this vault."""
        try:
            store = self._store(private_normalization=True)
            request = self._existing(store)
            if request is None or request["state"] not in {"queued", "running"}:
                return False
            return PrivateGainWorker(store).tick(request["id"])
        except _ERRORS:
            # Unavailable isolated storage must not stall unrelated app work.
            return False
