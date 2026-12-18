"""Immutable identity and exact same-snapshot inputs for a new narrated dissolve."""
from contextlib import ExitStack, contextmanager
from dataclasses import replace
import re
from threading import get_ident

from ..db import Conflict
from .execution import EXECUTION_SCHEMA, ExecutionRevision, NodeSpec, TrustedScope, canonical, digest_json
from .private_dissolve_revision import PrivateDissolveRevision
from .private_narrated_revision import PrivateNarratedRevision
from .private_gain_vault import existing_private_gain_assets, require_separate_gain_vault


NARRATED_DISSOLVE_COMPILER = "offline-native-narrated-dissolve-claim-1"
_SCHEMA = "cutline.private-narrated-dissolve-execution.v1"
_PROFILE = "offline-private-narrated-dissolve-remux-450-1"
_LIMITS = "offline-native-narrated-dissolve-claim-limits-1"
_SCOPE = TrustedScope("owner", "default")
_UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_ASSET = re.compile(r"asset_[a-f0-9]{32}\Z")
_MAX_MP4 = 134_217_728
_MAX_VTT = 8192
_ROLES = ("visual", "narration")
_SCOPES = {"visual": "fixed_synthetic_silent_native_dissolve",
           "narration": "fixed_synthetic_narrated_native_profile"}
_CLASSES = {"visual": PrivateDissolveRevision, "narration": PrivateNarratedRevision}


def _require(ok):
    if not ok:
        raise Conflict("The exact private narrated dissolve inputs or durable attempt changed.")


def _matches(value, expression):
    return type(value) is str and expression.fullmatch(value) is not None


def _pin(asset):
    return {"revision_id": asset.revision_id, "sha256": asset.sha256, "size_bytes": asset.size_bytes}


def _valid_pin(pin, limit):
    return (type(pin) is dict and set(pin) == {"revision_id", "sha256", "size_bytes"}
            and _matches(pin["revision_id"], _ASSET) and _matches(pin["sha256"], _HEX)
            and type(pin["size_bytes"]) is int and 0 < pin["size_bytes"] <= limit)


def _nodes(descriptor):
    request = canonical({"schema_version": _SCHEMA, "basis_sha256": digest_json(descriptor)})
    return (NodeSpec("captions:dissolve", "captions", (), request, "_captions", "captions", ".vtt"),
            NodeSpec("render:dissolve", "render", ("captions:dissolve",), request, "_render", "video", ".mp4"),
            NodeSpec("verify:dissolve", "verify", ("render:dissolve",), request, "_verification", "json", ".json"))


class PrivateNarratedDissolveRevision(ExecutionRevision):
    def verify(self):
        d = self.manifest
        if (self.schema_version != EXECUTION_SCHEMA or self.mode != "offline" or self.scope != _SCOPE
                or self.compiler_version != NARRATED_DISSOLVE_COMPILER or self.capability_revisions != ()
                or self.limits_version != _LIMITS or type(d) is not dict
                or set(d) != {"schema_version", "profile", "frame_count", "overlap", "parents", "sources", "caption"}
                or d["schema_version"] != _SCHEMA or d["profile"] != _PROFILE or type(d["frame_count"]) is not int
                or d["frame_count"] != 450 or type(d["overlap"]) is not list or d["overlap"] != [220, 230]
                or any(type(frame) is not int for frame in d["overlap"])
                or type(d["parents"]) is not dict or set(d["parents"]) != set(_ROLES)
                or type(d["sources"]) is not list or len(d["sources"]) != 2
                or not all(_valid_pin(pin, _MAX_MP4) for pin in d["sources"])
                or len({pin["revision_id"] for pin in d["sources"]}) != 2 or not _valid_pin(d["caption"], _MAX_VTT)):
            raise ValueError("The private narrated dissolve descriptor changed.")
        for entry in d["parents"].values():
            if (type(entry) is not dict or set(entry) != {"run_id", "attempt_id", "execution_sha256",
                                                        "receipt_sha256", "video"}
                    or not _matches(entry["run_id"], _UUID) or not _matches(entry["attempt_id"], _UUID)
                    or not _matches(entry["execution_sha256"], _HEX) or not _matches(entry["receipt_sha256"], _HEX)
                    or not _valid_pin(entry["video"], _MAX_MP4)):
                raise ValueError("The private narrated dissolve parent descriptor changed.")
        if (any(len({entry[key] for entry in d["parents"].values()}) != 2 for key in
                ("run_id", "attempt_id", "execution_sha256", "receipt_sha256"))
                or len({entry["video"]["revision_id"] for entry in d["parents"].values()}) != 2
                or self.manifest_json != canonical(d) or self.draft_digest != digest_json(d)
                or self.nodes != _nodes(d) or self.digest != digest_json(self.content())
                or self.revision_id != "execution_" + self.digest):
            raise ValueError("The private narrated dissolve envelope changed.")
        return self


@contextmanager
def _borrow_parents(store, cx):
    # Both exact private readers are separately configured, but borrow this
    # one authenticated read snapshot only. Nested writes remain forbidden.
    from .store import V3Store

    snapshot = store._shared_read_snapshot.get()
    _require(type(store) is V3Store and store._private_compiler == NARRATED_DISSOLVE_COMPILER
             and snapshot is not None and snapshot[0] is cx and snapshot[1] == get_ident())
    require_separate_gain_vault(cx, store.root)
    with ExitStack() as stack:
        parents = store._narrated_dissolve_parents
        for reader in parents:
            _require(type(reader) is type(store) and reader.legacy is store.legacy and reader.scope == store.scope
                     and reader._shared_read_snapshot.get() is None)
            token = reader._shared_read_snapshot.set(snapshot)
            stack.callback(reader._shared_read_snapshot.reset, token)
        yield parents, tuple(existing_private_gain_assets(reader) for reader in parents)


def read_parent_pair(store, cx, *, visual_run, visual_verify, narrated_run, narrated_verify):
    """Reopen both complete receipts and exact media/cues in one shared scope."""
    from .private_narrated_dissolve_rehearsal import _pair_media, _receipt_in_snapshot

    identities = ((visual_run, visual_verify), (narrated_run, narrated_verify))
    _require(all(_matches(value, _UUID) for identity in identities for value in identity))
    with _borrow_parents(store, cx) as (parents, assets):
        bound = tuple(_receipt_in_snapshot(reader, access, cx, run, attempt, _CLASSES[role], _SCOPES[role])
                      for role, reader, access, (run, attempt) in zip(_ROLES, parents, assets, identities, strict=True))
        video, audio, caption, wire, crossing = _pair_media(bound, *assets)
        return bound, assets, (video, audio, caption), wire, crossing


def _make_descriptor(bound, media):
    visual, narration, caption = media
    return {"schema_version": _SCHEMA, "profile": _PROFILE, "frame_count": 450, "overlap": [220, 230],
            "sources": bound[0][0].manifest["sources"], "caption": _pin(caption),
            "parents": {role: {"run_id": receipt["run_id"], "attempt_id": receipt["attempt_id"],
                               "execution_sha256": revision.digest, "receipt_sha256": digest_json(receipt),
                               "video": _pin(asset)}
                        for role, (revision, receipt), asset in zip(_ROLES, bound, (visual, narration), strict=True)}}


def compile_private_narrated_dissolve(*, store, visual_run, visual_verify, narrated_run, narrated_verify):
    from .store import V3Store

    _require(type(store) is V3Store and store._private_compiler == NARRATED_DISSOLVE_COMPILER)
    identities = dict(visual_run=visual_run, visual_verify=visual_verify, narrated_run=narrated_run,
                      narrated_verify=narrated_verify)
    with store.tx(False, share_reads=True) as cx:
        bound, _, media, _, _ = read_parent_pair(store, cx, **identities)
        d = _make_descriptor(bound, media)
    envelope = PrivateNarratedDissolveRevision("", "", EXECUTION_SCHEMA, "offline", _SCOPE, canonical(d),
                                               _nodes(d), (), _LIMITS, digest_json(d), NARRATED_DISSOLVE_COMPILER)
    digest = digest_json(envelope.content())
    return replace(envelope, revision_id="execution_" + digest, digest=digest).verify()


def _identities(revision):
    roles = revision.manifest["parents"]
    return dict(visual_run=roles["visual"]["run_id"], visual_verify=roles["visual"]["attempt_id"],
                narrated_run=roles["narration"]["run_id"], narrated_verify=roles["narration"]["attempt_id"])


def require_complete_parent_rows(store, cx, revision, *, assets=None):
    """Check both original complete Verify rows; optionally reopen full authoritative proofs."""
    from .private_claimed_export import _load

    require_separate_gain_vault(cx, store.root)
    receipts = {}
    for role in _ROLES:
        pin = revision.manifest["parents"][role]
        expected_revision = "execution_" + pin["execution_sha256"]
        attempt = cx.execute("SELECT r.revision_id,r.request_digest,r.state,r.cancel_requested,"
                             "a.revision_id,a.state,a.transport,a.receipt,a.asset_revision_id,n.kind,n.state,"
                             "n.asset_revision_id FROM v3_runs r JOIN v3_attempts a ON a.run_id=r.id "
                             "JOIN v3_nodes n ON n.run_id=r.id AND n.node_id=a.node_id "
                             "JOIN v3_assets va ON va.revision_id=a.asset_revision_id AND va.producer_attempt_id=a.id "
                             "AND va.producer_node_id=n.node_id WHERE r.id=? AND a.id=?", (pin["run_id"], pin["attempt_id"])).fetchone()
        _require(attempt is not None and tuple(attempt)[:8] == (
            expected_revision, pin["execution_sha256"], "review", 0, expected_revision, "completed", "local", None)
            and attempt[8] is not None and tuple(attempt)[9:] == ("verify", "done", attempt[8]))
        saved = _load(cx, pin["attempt_id"])
        _require(saved is not None and saved["stage"] == "verified_pair" and saved["run_id"] == pin["run_id"]
                 and saved["technical_scope"] == _SCOPES[role] and digest_json(saved) == pin["receipt_sha256"])
        receipts[role] = saved
        output = saved["assets"]["_render"]
        _require((output["asset_revision_id"], output["sha256"], output["size_bytes"]) ==
                 tuple(pin["video"][key] for key in ("revision_id", "sha256", "size_bytes")))
    if assets is not None:
        _require(assets.store is store)
        # Admission/terminal completion/reopen must inherit exactly the
        # same complete evidence requirements as the authoritative parents.
        # Do not substitute a subset of media/row hashes: current captions
        # need the exact original raw speech, timeline and measured edit.
        # This borrows the current snapshot, runs bounded reads and static
        # recipe validation only, and never invokes a media tool in SQLite.
        bound, _, media, _, _ = read_parent_pair(store, cx, **_identities(revision))
        _require(_make_descriptor(bound, media) == revision.manifest
                 and all(receipt == receipts[role] for role, (_, receipt) in zip(_ROLES, bound, strict=True)))
    return receipts
