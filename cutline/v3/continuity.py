"""Scoped entity/reference planning; no provider conditioning or spending authority.

Only authenticated application services create ReviewPrincipal values and issue
bibles/reviews. Model drafts name entities and state variants, never rights,
paths, measured hashes, or approved media. Human attestations are retained audit
evidence; they do not establish legal ownership or prove visual identity.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
import binascii
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import tempfile
from types import MappingProxyType
import zlib

from ..db import Conflict
from .api import APIError, read_json
from .assets import AssetRevision, AssetStore
from .execution import TrustedScope, canonical, digest_json
from .manifest import CapabilityProfile, parse_and_validate_manifest
from .registry import documented_profiles, offline_profiles
from .store import V3Store

POLICY = "cutline.continuity.2"
SCHEMAS = {kind: "cutline.continuity." + kind + ".v1" for kind in ("bible", "reference", "binding", "lineage", "repair")}
MAX_RECORD = 262144
MAX_REFERENCE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 4 * 1024 * 1024
MAX_REFERENCE_HISTORY = 128
_ID = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
_PRINCIPAL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")


class ContinuityError(ValueError):
    def __init__(self, code, action="Review the saved entity/reference evidence before continuing."):
        self.code, self.action = code, action
        super().__init__(action)


def _require(condition, code, action="Review the saved entity/reference evidence before continuing."):
    if not condition:
        raise ContinuityError(code, action)


def _text(value, maximum=512):
    _require(type(value) is str and 0 < len(value) <= maximum and bool(value.strip()), "INVALID_TEXT")
    try:
        value.encode("utf-8", "strict")
    except UnicodeError:
        raise ContinuityError("INVALID_TEXT") from None
    _require(not any(ord(c) < 32 and c not in "\n\t" for c in value), "INVALID_TEXT")
    return value


def _identifier(value):
    _require(type(value) is str and bool(_ID.fullmatch(value)), "INVALID_IDENTIFIER")
    return value


def _attributes(value):
    _require(type(value) is dict and len(value) <= 16, "INVALID_ATTRIBUTES")
    _require(all(type(key) is str for key in value), "INVALID_ATTRIBUTES")
    return {_identifier(key): _text(item, 256) for key, item in sorted(value.items())}


@dataclass(frozen=True)
class ReviewPrincipal:
    """Service-created authenticated authority, never deserialized from a model."""
    scope: TrustedScope
    principal_id: str
    authorization_revision: str

    def __post_init__(self):
        _require(isinstance(self.scope, TrustedScope), "REVIEW_AUTHORITY")
        _require(all(type(value) is str and _PRINCIPAL.fullmatch(value)
                     for value in (self.principal_id, self.authorization_revision)), "REVIEW_AUTHORITY")


@dataclass(frozen=True)
class ReferenceBinding:
    asset: AssetRevision
    document_json: str = field(repr=False)

    @property
    def document(self):
        return json.loads(self.document_json)

    @property
    def manifest(self):
        return self.document["manifest"]


def _profile(profile):
    return {"id": profile.profile_id, "revision": profile.revision, "provider": profile.provider,
            "model": profile.model, "modes": [asdict(mode) for mode in profile.modes],
            "sizes": [list(size) for size in profile.sizes], "reference_policy": POLICY}


class ContinuityService:
    def __init__(self, store: V3Store, *, capabilities=None):
        _require(isinstance(store, V3Store), "TRUSTED_SCOPE_REQUIRED")
        self.store, self.scope, self.assets = store, store.scope, AssetStore(store)
        supplied = dict(offline_profiles()) | dict(documented_profiles()) if capabilities is None else dict(capabilities)
        _require(bool(supplied) and len(supplied) <= 32 and all(isinstance(p, CapabilityProfile) and key == p.profile_id
                                                            for key, p in supplied.items()), "CAPABILITY_AUTHORITY")
        self.capabilities = MappingProxyType(supplied)

    def _principal(self, principal):
        _require(isinstance(principal, ReviewPrincipal) and principal.scope == self.scope, "REVIEW_AUTHORITY")
        return asdict(principal)

    @contextmanager
    def _review_lock(self):
        path = self.assets.private_directory("work") / "continuity-review.lock"
        fd = None
        try:
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            _require(stat.S_ISREG(os.fstat(fd).st_mode), "REFERENCE_AUTHORITY_UNAVAILABLE")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        except BlockingIOError:
            raise ContinuityError("REFERENCE_REVIEW_BUSY", "Another reference review is in progress. Retry after it finishes.") from None
        except OSError:
            raise ContinuityError("REFERENCE_AUTHORITY_UNAVAILABLE") from None
        finally:
            if fd is not None:
                os.close(fd)

    def _asset_bytes(self, asset, maximum):
        _require(0 < asset.size_bytes <= maximum, "REFERENCE_MEDIA_POLICY")
        try:
            path = self.assets.path(asset, verify=False)
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as incoming:
                info = os.fstat(incoming.fileno())
                _require(stat.S_ISREG(info.st_mode) and info.st_size == asset.size_bytes, "REFERENCE_MEDIA_CHANGED")
                raw = incoming.read(maximum + 1)
            _require(len(raw) == asset.size_bytes and hashlib.sha256(raw).hexdigest() == asset.sha256, "REFERENCE_MEDIA_CHANGED")
            return raw
        except (Conflict, OSError):
            raise ContinuityError("REFERENCE_MEDIA_UNAVAILABLE") from None

    def _save(self, kind, logical_id, content):
        document = {"schema_version": SCHEMAS[kind], "scope": self.scope.to_dict(), **content}
        raw = canonical(document).encode("utf-8")
        _require(len(raw) <= MAX_RECORD, "CONTINUITY_RESOURCE_LIMIT", "Reduce the bounded reference record before saving it.")
        path = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.assets.private_directory("work"), prefix="continuity-", delete=False) as output:
                path = Path(output.name)
                output.write(raw)
            return self.assets.ingest(path, asset_id=logical_id, kind="json",
                metadata={"schema_version": SCHEMAS[kind]}, provenance="derived_offline",
                producer_node_id="continuity:" + kind)
        finally:
            if path is not None:
                path.unlink(missing_ok=True)

    def _load(self, revision_id, kind):
        try:
            asset = self.assets.get(revision_id)
            _require(asset.kind == "json" and asset.provenance == "derived_offline"
                and asset.producer_node_id == "continuity:" + kind
                and asset.metadata == {"schema_version": SCHEMAS[kind]}
                and asset.size_bytes <= MAX_RECORD, "UNTRUSTED_CONTINUITY_RECORD")
            raw = self._asset_bytes(asset, MAX_RECORD)
            document = read_json(raw)
            _require(document.get("schema_version") == SCHEMAS[kind] and document.get("scope") == self.scope.to_dict(),
                     "CONTINUITY_SCOPE")
            return asset, document
        except (Conflict, APIError, OSError):
            raise ContinuityError("CONTINUITY_RECORD_UNAVAILABLE") from None

    def publish_bible(self, bible_id, entities, *, principal, previous_revision=None):
        authority = self._principal(principal)
        _identifier(bible_id)
        _require(type(entities) is list and 1 <= len(entities) <= 64, "ENTITY_LIMIT")
        saved, seen = [], set()
        for item in entities:
            _require(type(item) is dict and item.keys() == {"id", "kind", "identity", "states", "reference_requirement"}, "ENTITY_FIELDS")
            entity_id = _identifier(item["id"])
            _require(entity_id not in seen and item["kind"] in ("character", "prop", "location")
                     and item["reference_requirement"] in ("required", "optional"), "ENTITY_IDENTITY")
            seen.add(entity_id)
            identity = _attributes(item["identity"])
            _require(bool(identity), "ENTITY_IDENTITY")
            states = item["states"]
            _require(type(states) is dict and 1 <= len(states) <= 16 and all(type(key) is str for key in states), "ENTITY_STATES")
            states = {_identifier(key): _attributes(value) for key, value in sorted(states.items())}
            keys = set(next(iter(states.values())))
            _require(all(set(value) == keys for value in states.values()) and not keys & identity.keys(), "ENTITY_STATE_KEYS")
            saved.append({**item, "identity": identity, "states": states})
        previous, version = None, 1
        if previous_revision is not None:
            asset, parent = self._load(previous_revision, "bible")
            _require(parent["bible_id"] == bible_id, "BIBLE_ANCESTRY")
            old = {item["id"]: item["kind"] for item in parent["entities"]}
            _require(all(item["id"] not in old or old[item["id"]] == item["kind"] for item in saved), "ENTITY_KIND_CHANGED")
            previous, version = {"revision_id": asset.revision_id, "sha256": asset.sha256}, parent["version"] + 1
        return self._save("bible", "_continuity_bible", {"bible_id": bible_id, "version": version,
            "previous": previous, "principal": authority, "entities": sorted(saved, key=lambda item: item["id"])})

    def _image(self, revision_id):
        """Verify bounded static true-color PNG bytes, not claimed MIME metadata.

        PNG-only, dimensions, and byte/pixel bounds are conservative application
        policy; they are not advertised as provider maxima or identity evidence.
        """
        try:
            asset = self.assets.get(revision_id)
            _require(asset.kind == "image" and 0 < asset.size_bytes <= MAX_REFERENCE_BYTES, "REFERENCE_MEDIA_POLICY")
            raw = self._asset_bytes(asset, MAX_REFERENCE_BYTES)
        except (Conflict, OSError):
            raise ContinuityError("REFERENCE_MEDIA_UNAVAILABLE") from None
        _require(raw[:8] == b"\x89PNG\r\n\x1a\n", "REFERENCE_MEDIA_TYPE", "Use a verified static RGB/RGBA PNG reference.")
        cursor, header, ended, data_started, data_ended, compressed = 8, None, False, False, False, bytearray()
        while cursor < len(raw):
            _require(cursor + 12 <= len(raw), "REFERENCE_PNG_INVALID")
            size = struct.unpack(">I", raw[cursor:cursor+4])[0]
            kind = raw[cursor+4:cursor+8]
            _require(re.fullmatch(rb"[A-Za-z]{4}", kind) is not None and not kind[2] & 32, "REFERENCE_PNG_INVALID")
            end = cursor + 12 + size
            _require(end <= len(raw), "REFERENCE_PNG_INVALID")
            data = raw[cursor+8:end-4]
            _require(binascii.crc32(kind + data) & 0xffffffff == struct.unpack(">I", raw[end-4:end])[0], "REFERENCE_PNG_INVALID")
            if header is None:
                _require(kind == b"IHDR" and len(data) == 13, "REFERENCE_PNG_INVALID")
                header = struct.unpack(">IIBBBBB", data)
            elif kind == b"IDAT":
                _require(not data_ended, "REFERENCE_PNG_INVALID")
                data_started = True
                compressed.extend(data)
            elif kind == b"IEND":
                _require(not data and data_started and end == len(raw), "REFERENCE_PNG_INVALID")
                ended = True
            else:
                _require(kind not in (b"IHDR", b"acTL", b"fcTL", b"fdAT") and bool(kind[0] & 32), "REFERENCE_PNG_UNSUPPORTED")
                data_ended = data_started
            cursor = end
        _require(header is not None and ended, "REFERENCE_PNG_INVALID")
        width, height, depth, color, compression, filtering, interlace = header
        _require(0 < width <= 4096 and 0 < height <= 4096 and width * height <= MAX_IMAGE_PIXELS
                 and (depth, compression, filtering, interlace) == (8, 0, 0, 0) and color in (2, 6), "REFERENCE_MEDIA_POLICY")
        stride = 1 + width * (3 if color == 2 else 4)
        expected = stride * height
        try:
            decoder = zlib.decompressobj()
            decoded = decoder.decompress(bytes(compressed), expected + 1)
            _require(len(decoded) == expected and decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail
                     and all(decoded[row * stride] <= 4 for row in range(height)), "REFERENCE_PNG_INVALID")
        except zlib.error:
            raise ContinuityError("REFERENCE_PNG_INVALID") from None
        _require((asset.metadata.get("width"), asset.metadata.get("height")) == (width, height), "REFERENCE_MEASUREMENTS_CHANGED")
        return {"revision_id": asset.revision_id, "sha256": asset.sha256, "size_bytes": asset.size_bytes,
                "mime_type": "image/png", "width": width, "height": height, "provenance": asset.provenance}

    @staticmethod
    def _reference_key(media_revision):
        return "_continuity_ref_" + media_revision.removeprefix("asset_")

    def _latest(self, media_revision, *, append_decision=None):
        with self.store.tx(False) as cx:
            rows = cx.execute("SELECT revision_id FROM v3_assets WHERE asset_id=? ORDER BY revision_id LIMIT ?",
                              (self._reference_key(media_revision), MAX_REFERENCE_HISTORY + 1)).fetchall()
        _require(len(rows) <= MAX_REFERENCE_HISTORY, "REFERENCE_HISTORY_LIMIT")
        records = {row[0]: self._load(row[0], "reference")[1] for row in rows}
        head = self._history_head(media_revision, records)
        if append_decision is not None:
            # Reserve one final revision for withdrawal. A capacity ceiling
            # must not strand an approved head that cannot be restricted.
            limit = MAX_REFERENCE_HISTORY if append_decision == "revoked" else MAX_REFERENCE_HISTORY - 1
            _require(len(records) < limit, "REFERENCE_HISTORY_LIMIT")
        return head

    @staticmethod
    def _history_head(media_revision, records):
        """Resolve one complete review chain independently of storage order.

        A fork, missing predecessor or detached genesis cannot replace retained
        authority. Records are checksum-verified by the caller before this
        structural check; their physical rowids and timestamps have no role.
        """
        if not records:
            return None
        _require(len(records) <= MAX_REFERENCE_HISTORY, "REFERENCE_HISTORY_LIMIT")
        children, roots, media = {}, [], None
        for revision, record in records.items():
            _require(type(record) is dict and type(record.get("media")) is dict
                     and record["media"].get("revision_id") == media_revision
                     and "previous_approval" in record, "REFERENCE_HISTORY_HOLD")
            if media is None:
                media = record["media"]
            _require(record["media"] == media, "REFERENCE_HISTORY_HOLD")
            previous = record["previous_approval"]
            if previous is None:
                roots.append(revision)
            else:
                _require(type(previous) is str and previous in records and previous != revision
                         and previous not in children, "REFERENCE_HISTORY_HOLD")
                children[previous] = revision
        _require(len(roots) == 1, "REFERENCE_HISTORY_HOLD")
        visited, current = set(), roots[0]
        while current not in visited:
            visited.add(current)
            if current not in children:
                break
            current = children[current]
        _require(len(visited) == len(records) and current not in children, "REFERENCE_HISTORY_HOLD")
        return current

    def review_reference(self, bible_revision, media_revision, *, principal, decision, rights_basis,
                         statement, evidence_revisions, subjects, allowed_modes=("reference_to_video",), expected_previous=None):
        authority = self._principal(principal)
        _require(decision in ("approved", "unverified", "revoked") and rights_basis in
                 ("owner_attested", "license_attested", "consent_attested", "unverified"), "RIGHTS_DECISION")
        _text(statement, 2000)
        _require(decision != "approved" or rights_basis != "unverified", "RIGHTS_UNVERIFIED")
        bible, document = self._load(bible_revision, "bible")
        entities = {item["id"]: item for item in document["entities"]}
        media = self._image(media_revision)
        _require(type(evidence_revisions) is tuple and 1 <= len(evidence_revisions) <= 8
                 and all(type(revision) is str for revision in evidence_revisions)
                 and len(set(evidence_revisions)) == len(evidence_revisions), "RIGHTS_EVIDENCE_REQUIRED")
        evidence = []
        for revision in sorted(evidence_revisions):
            try:
                asset = self.assets.get(revision)
                _require(asset.kind in ("json", "image"), "RIGHTS_EVIDENCE_TYPE")
                self._asset_bytes(asset, MAX_REFERENCE_BYTES)
            except Conflict:
                raise ContinuityError("RIGHTS_EVIDENCE_UNAVAILABLE") from None
            evidence.append({"revision_id": asset.revision_id, "sha256": asset.sha256})
        _require(type(subjects) is list and 1 <= len(subjects) <= 16, "REFERENCE_SUBJECTS")
        seen, annotations = set(), []
        for subject in subjects:
            _require(type(subject) is dict and subject.keys() == {"entity_id", "state_id", "state_keys"}, "REFERENCE_SUBJECTS")
            _identifier(subject["entity_id"])
            _identifier(subject["state_id"])
            entity = entities.get(subject["entity_id"])
            _require(entity is not None and subject["entity_id"] not in seen and subject["state_id"] in entity["states"], "REFERENCE_SUBJECTS")
            keys = subject["state_keys"]
            _require(type(keys) is list and all(type(key) is str for key in keys)
                     and len(keys) == len(set(keys)) and set(keys) <= entity["states"][subject["state_id"]].keys(), "REFERENCE_STATE_EVIDENCE")
            seen.add(subject["entity_id"])
            annotations.append({**subject, "state_keys": sorted(keys)})
        _require(type(allowed_modes) is tuple and bool(allowed_modes) and all(type(mode) is str for mode in allowed_modes)
                 and len(set(allowed_modes)) == len(allowed_modes)
                 and set(allowed_modes) <= {"reference_to_video"}, "REFERENCE_USAGE")
        with self._review_lock():
            previous = self._latest(media_revision, append_decision=decision)
            _require(previous == expected_previous, "APPROVAL_CHANGED", "Reload the current review before recording a new decision.")
            return self._save("reference", self._reference_key(media_revision), {
                "bible": {"revision_id": bible.revision_id, "sha256": bible.sha256}, "media": media,
                "principal": authority, "decision": decision, "rights_basis": rights_basis,
                "human_attestation": statement, "evidence": evidence, "previous_approval": previous,
                "subjects": sorted(annotations, key=lambda item: item["entity_id"]), "allowed_modes": sorted(allowed_modes)})

    def withdraw_reference(self, approval_revision, *, principal, statement):
        authority = self._principal(principal)
        _text(statement, 2000)
        with self._review_lock():
            _, previous = self._load(approval_revision, "reference")
            media_revision = previous["media"]["revision_id"]
            _require(self._latest(media_revision, append_decision="revoked") == approval_revision, "APPROVAL_CHANGED")
            # A withdrawal must remain recordable even after the media file
            # disappears. It only restricts authority; it never supplies media.
            content = {key: value for key, value in previous.items() if key not in ("schema_version", "scope")}
            content.update(principal=authority, decision="revoked", human_attestation=statement,
                           previous_approval=approval_revision)
            return self._save("reference", self._reference_key(media_revision), content)

    def _approved(self, revision, bible):
        asset, document = self._load(revision, "reference")
        _require(document["bible"] == {"revision_id": bible.revision_id, "sha256": bible.sha256}, "REFERENCE_BIBLE_MISMATCH")
        _require(self._latest(document["media"]["revision_id"]) == revision, "REFERENCE_APPROVAL_SUPERSEDED",
                 "A review changed. Bind a new plan; do not reuse an older rights decision.")
        _require(document["decision"] == "approved" and document["rights_basis"] != "unverified", "RIGHTS_UNVERIFIED")
        _require(self._image(document["media"]["revision_id"]) == document["media"], "REFERENCE_MEDIA_CHANGED")
        for evidence in document["evidence"]:
            try:
                source = self.assets.get(evidence["revision_id"])
                self._asset_bytes(source, MAX_REFERENCE_BYTES)
            except Conflict:
                raise ContinuityError("RIGHTS_EVIDENCE_UNAVAILABLE") from None
            _require(source.sha256 == evidence["sha256"], "RIGHTS_EVIDENCE_CHANGED")
        return asset, document

    def _compute(self, draft, bible_revision, approval_revisions):
        # The model's input has no conditioning media authority. Validate its
        # full draft contract with only the lower reference count deferred to
        # service selection, then validate the bound result against the exact
        # original capabilities below. No such provisional draft is executable.
        preselection = {key: replace(profile, modes=tuple(replace(mode, min_references=0) for mode in profile.modes))
                        for key, profile in self.capabilities.items()}
        initial = parse_and_validate_manifest(canonical(draft), capabilities=preselection)
        _require(initial.valid, "INVALID_DRAFT_MANIFEST", "Correct the strict draft before selecting approved references.")
        draft = initial.manifest
        bible, bible_document = self._load(bible_revision, "bible")
        entities = {item["id"]: item for item in bible_document["entities"]}
        _require(type(approval_revisions) is tuple and len(approval_revisions) <= 96
                 and all(type(revision) is str for revision in approval_revisions)
                 and len(approval_revisions) == len(set(approval_revisions)), "REFERENCE_POOL")
        references = [(revision, *self._load(revision, "reference")) for revision in sorted(approval_revisions)]
        for _, _, reference in references:
            _require(reference["bible"] == {"revision_id": bible.revision_id, "sha256": bible.sha256}, "REFERENCE_BIBLE_MISMATCH")
        checked = {}
        _require(type(draft.get("assets")) is list and not draft["assets"], "MODEL_ASSET_AUTHORITY",
                 "The model may declare entities and states; references must be selected from service approvals.")
        _require(type(draft.get("shots")) is list and 1 <= len(draft["shots"]) <= 24, "DRAFT_SHAPE")
        _require(type(draft.get("entities")) is list and len(draft["entities"]) <= 64, "DRAFT_SHAPE")
        declared = {item["id"] for item in draft["entities"] if type(item) is dict and type(item.get("id")) is str}
        _require(declared <= entities.keys(), "UNKNOWN_ENTITY")
        manifest, outputs, media_assets, pins = copy.deepcopy(draft), [], {}, {}
        for shot in manifest["shots"]:
            _require(type(shot) is dict and type(shot.get("generation")) is dict and type(shot.get("entity_states")) is list, "DRAFT_SHAPE")
            generation = shot["generation"]
            _require(type(generation.get("reference_asset_ids")) is list and not generation["reference_asset_ids"], "MODEL_ASSET_AUTHORITY")
            profile = self.capabilities.get(generation.get("capability_id"))
            _require(profile is not None, "UNKNOWN_CAPABILITY")
            mode = next((item for item in profile.modes if item.mode == generation.get("mode")), None)
            _require(mode is not None, "UNSUPPORTED_REFERENCE_MODE")
            _require(mode.mode in ("text_to_video", "reference_to_video"), "FRAME_ROLE_CONTRACT_REQUIRED",
                     "First/last-frame binding needs its separately qualified role contract.")
            pins[profile.profile_id] = {"revision": profile.revision, "sha256": digest_json(_profile(profile))}
            states, contexts = {}, []
            for state in shot["entity_states"]:
                _require(type(state) is dict and state.keys() == {"entity_id", "start_state", "end_state", "change_reason"}, "DRAFT_ENTITY_STATE")
                entity = entities.get(state["entity_id"])
                _require(entity is not None and entity["id"] in declared and entity["id"] not in states, "DRAFT_ENTITY_STATE")
                _require(state["start_state"] in entity["states"] and state["end_state"] in entity["states"], "UNKNOWN_ENTITY_STATE")
                start, end = entity["states"][state["start_state"]], entity["states"][state["end_state"]]
                states[entity["id"]] = start
                contexts.append({"entity_id": entity["id"], "kind": entity["kind"], "identity": entity["identity"],
                    "start_state": start, "end_state": end, "permitted_change_keys": sorted(key for key in start if start[key] != end[key]),
                    "change_reason": state["change_reason"]})
            required = {entity_id for entity_id in states if entities[entity_id]["reference_requirement"] == "required"}
            eligible, decisions, unavailable = [], {}, []
            for revision, asset, reference in references:
                subjects = reference["subjects"]
                depicted = {subject["entity_id"] for subject in subjects}
                reason = None
                if not depicted <= states.keys():
                    reason = "unrelated_entity"
                elif mode.mode not in reference["allowed_modes"] or mode.max_references == 0:
                    reason = "mode_has_no_reference_binding"
                elif any(any(entities[s["entity_id"]]["states"][s["state_id"]][key] != states[s["entity_id"]][key]
                             for key in s["state_keys"]) for s in subjects):
                    reason = "incompatible_state"
                if reason is None:
                    if revision not in checked:
                        try:
                            self._approved(revision, bible)
                            checked[revision] = None
                        except ContinuityError as error:
                            checked[revision] = error
                    if checked[revision] is not None:
                        unavailable.append(checked[revision])
                        reason = checked[revision].code
                if reason:
                    decisions[revision] = {"approval_revision": revision, "included": False, "reason": reason}
                else:
                    eligible.append((revision, asset, reference, depicted))
            selected, covered = [], set()
            while eligible and len(selected) < mode.max_references:
                eligible.sort(key=lambda row: (-len(row[3] & (required - covered)), -len(row[3] - covered), row[0]))
                row = eligible.pop(0)
                if not (row[3] & (required - covered)) and len(selected) >= mode.min_references:
                    eligible.insert(0, row)
                    break
                selected.append(row)
                covered |= row[3]
            if (not required <= covered or len(selected) < mode.min_references) and unavailable:
                raise ContinuityError(unavailable[0].code, unavailable[0].action)
            _require(required <= covered, "REQUIRED_REFERENCE_COVERAGE",
                     "Required entities lack relevant approved state-compatible references within this mode's limits.")
            _require(mode.min_references <= len(selected) <= mode.max_references, "REFERENCE_MODE_MINIMUM",
                     "This mode needs relevant approved media. Choose a supported mode or supply matching references.")
            for revision, asset, reference, _ in eligible:
                decisions[revision] = {"approval_revision": revision, "included": False, "reason": "coverage_already_satisfied"}
            for revision, asset, reference, depicted in selected:
                alias = "ref_" + reference["media"]["revision_id"].removeprefix("asset_")
                media_assets[alias] = {"id": alias, "kind": "image", "revision_id": reference["media"]["revision_id"],
                    "sha256": reference["media"]["sha256"], "producer_id": None, "entity_ids": sorted(depicted)}
                generation["reference_asset_ids"].append(alias)
                decisions[revision] = {"approval_revision": revision, "included": True, "reason": "visible_entity_and_compatible_state",
                    "asset_revision": reference["media"]["revision_id"], "asset_sha256": reference["media"]["sha256"]}
            outputs.append({"shot_id": shot.get("id"), "entities": sorted(contexts, key=lambda row: row["entity_id"]),
                            "references": [decisions[key] for key in sorted(decisions)]})
        manifest["assets"] = [media_assets[key] for key in sorted(media_assets)]
        result = parse_and_validate_manifest(canonical(manifest), capabilities=self.capabilities)
        _require(result.valid, "INVALID_BOUND_MANIFEST", "Correct the strict draft structure, timing, dependencies or declared state changes.")
        by_shot = {row["shot_id"]: row for row in outputs}
        previous_states = {}
        for placement in sorted(manifest["timeline"]["video"], key=lambda row: row["start_frame"]):
            for context in by_shot[placement["shot_id"]]["entities"]:
                previous = previous_states.get(context["entity_id"], context["start_state"])
                context["between_appearances_change_keys"] = sorted(key for key in previous
                    if previous[key] != context["start_state"][key])
                previous_states[context["entity_id"]] = context["end_state"]
        return {"policy": POLICY, "bible": {"revision_id": bible.revision_id, "sha256": bible.sha256},
                "draft": draft, "draft_digest": digest_json(draft), "manifest": result.manifest,
                "manifest_digest": result.digest, "capabilities": pins, "approvals": list(sorted(approval_revisions)),
                "shots": outputs, "conditioning_executable": False, "dispatch_authorized": False,
                "production_qualified": False, "creative_quality": "inconclusive"}

    def bind(self, payload, *, bible_revision, approval_revisions=()):
        try:
            draft = read_json(payload.encode("utf-8") if isinstance(payload, str) else payload)
        except (APIError, UnicodeError):
            raise ContinuityError("INVALID_DRAFT_JSON") from None
        with self._review_lock():
            content = self._compute(draft, bible_revision, approval_revisions)
            asset = self._save("binding", "_continuity_binding", content)
            _, saved = self._load(asset.revision_id, "binding")
            return ReferenceBinding(asset, canonical(saved))

    def revalidate(self, binding_revision):
        with self._review_lock():
            return self._revalidate_locked(binding_revision)

    def _revalidate_locked(self, binding_revision):
        asset, saved = self._load(binding_revision, "binding")
        _require(saved.get("policy") == POLICY, "CONTINUITY_POLICY_CHANGED")
        expected = self._compute(saved["draft"], saved["bible"]["revision_id"], tuple(saved["approvals"]))
        expected = {"schema_version": SCHEMAS["binding"], "scope": self.scope.to_dict(), **expected}
        # Omission explanations are historical review evidence, not media
        # dependencies. A withdrawn unused candidate cannot invalidate an
        # unrelated shot. Every included approval/context/asset and the
        # exact bound manifest must still match current verified authority.
        def authority(document):
            value = copy.deepcopy(document)
            for shot in value["shots"]:
                shot["references"] = [item for item in shot["references"] if item["included"]]
            return value
        _require(authority(saved) == authority(expected), "BINDING_CHANGED")
        return ReferenceBinding(asset, canonical(saved))

    def prepare_provider_request(self, binding_revision, *, shot_id, identity):
        """Use the existing text preparation contract; conditioning stays held."""
        from .provider_adapters import ProviderIdentity, prepare_omni_request
        binding = self.revalidate(binding_revision)
        _require(isinstance(identity, ProviderIdentity) and identity.scope == self.scope
                 and identity.node_id == "video:" + shot_id, "PROVIDER_BINDING_SCOPE")
        shot = next((item for item in binding.manifest["shots"] if item["id"] == shot_id), None)
        _require(shot is not None, "SHOT_UNAVAILABLE")
        generation = shot["generation"]
        profile = self.capabilities[generation["capability_id"]]
        _require(profile.model == identity.model and profile.revision == identity.capability_revision, "CAPABILITY_PIN_MISMATCH")
        _require(generation["mode"] == "text_to_video" and not generation["reference_asset_ids"], "CONDITIONING_ADAPTER_UNIMPLEMENTED",
                 "This is a reference plan. The conditioning adapter and actual identity-quality gates are not qualified.")
        _require(generation["duration_frames"] % 30 == 0, "UNSUPPORTED_DURATION")
        return prepare_omni_request({"mode": "text_to_video", "prompt": shot["prompt"],
            "duration_seconds": generation["duration_frames"] // 30, "width": generation["width"],
            "height": generation["height"]}, identity=identity)
