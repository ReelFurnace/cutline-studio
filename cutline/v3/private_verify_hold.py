"""Private, offline Verify holds bound to existing worker/asset authority.

This optional internal handler is never registered by the application. It
records why the exact existing render could not earn the planned native
verdict and fails the Verify claim, not the earlier render/caption nodes.
"""
import json
import re

from ..db import Conflict
from .assets import AssetStore
from .caption_alignment import pinned_webvtt, verify_pinned_caption_report
from .execution import canonical, digest_json
from .measured_edit import _read_verified
from .media_probe import MediaError
from .private_claimed_revision import PrivateClaimedRevision
from .private_dissolve_revision import PrivateDissolveRevision
from .private_narrated_revision import PrivateNarratedRevision
from .speech import CAPTION_COMPILER_VERSION
from .store import V3Store
from .timeline import validate_timeline, webvtt
from .worker import NodeContext

SCHEMA = "cutline.private-verify-hold.v1"
REASON = "NATIVE_ATTEMPT_EVIDENCE_UNAVAILABLE"
_PREFIX = "v3_private_verify_"
_TABLE = _PREFIX + "holds"
_MAX_DOCUMENT = 65_536
_MAX_TIMELINE = 262_144
_MAX_CAPTIONS = 16_384
_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
_VERIFY = "_verification"
_ARTIFACTS = {"_timeline": "json", "_render": "video", "_captions": "captions"}
_DDL = {
    _TABLE: ("table", f"""CREATE TABLE {_TABLE} (
        attempt_id TEXT NOT NULL PRIMARY KEY REFERENCES v3_attempts(id),
        document TEXT NOT NULL CHECK(length(CAST(document AS BLOB)) BETWEEN 1 AND {_MAX_DOCUMENT}),
        sha256 TEXT NOT NULL CHECK(length(sha256)=64))"""),
}
for _suffix, _action in (("update", "UPDATE"), ("delete", "DELETE"),
                         ("replace", "INSERT")):
    _name = _TABLE + "_no_" + _suffix
    _when = (" WHEN EXISTS (SELECT 1 FROM " + _TABLE
             + " WHERE attempt_id=NEW.attempt_id OR rowid=NEW.rowid)") if _action == "INSERT" else ""
    _DDL[_name] = ("trigger", f"CREATE TRIGGER {_name} BEFORE {_action} ON {_TABLE}{_when} "
                      "BEGIN SELECT RAISE(ABORT,'Private Verify holds are immutable'); END")


def _require(condition):
    if not condition:
        raise Conflict("The private Verify hold does not match this exact offline execution.")


def _key(store, run_id, attempt_id):
    _require(type(store) is V3Store and store.scope.account_id == "owner"
             and type(run_id) is str and _ID.fullmatch(run_id)
             and type(attempt_id) is str and _ID.fullmatch(attempt_id))


def _text(column, maximum):
    return (f"CASE WHEN typeof({column})='text' AND length(CAST({column} AS BLOB))<={maximum} "
            f"THEN {column} ELSE NULL END")


def _layout(cx, *, create=False):
    rows = cx.execute(f"SELECT name,type,tbl_name,{_text('sql', 4096)} AS body "
                      "FROM main.sqlite_schema WHERE name GLOB 'v3_private_verify_*' "
                      "OR tbl_name GLOB 'v3_private_verify_*' LIMIT ?", (len(_DDL) + 2,)).fetchall()
    if not rows:
        if not create:
            return False
        for _, sql in _DDL.values():
            cx.execute(sql)
        return True
    observed = {row["name"]: (row["type"], row["tbl_name"],
                " ".join(row["body"].split()) if row["body"] is not None else None) for row in rows}
    expected = {name: (kind, _TABLE, " ".join(sql.split())) for name, (kind, sql) in _DDL.items()}
    expected["sqlite_autoindex_" + _TABLE + "_1"] = ("index", _TABLE, None)
    _require(len(rows) == len(expected) and observed == expected)
    return True


def _attempt(cx, attempt_id, run_id):
    return cx.execute(
        "SELECT id,node_id,revision_id,request_digest,state,asset_revision_id,transport,"
        + _text("request_json", _MAX_DOCUMENT) + " AS request_json FROM v3_attempts WHERE id=? AND run_id=?",
        (attempt_id, run_id)).fetchone()


def _snapshot(store, cx, run_id, attempt_id, *, claim=None, context=None, assets=None):
    run = cx.execute("SELECT id,revision_id,cancel_requested FROM v3_runs WHERE id=?", (run_id,)).fetchone()
    _require(run is not None)
    _require(not cx.execute("SELECT 1 FROM v3_events WHERE run_id=? AND kind='plan_reserved' LIMIT 1",
                            (run_id,)).fetchone())
    revision = store._read_revision(cx, run_id)
    rows = store._verified_graph_rows(cx, run_id)
    by_id = {row["node_id"]: row for row in rows}
    graph = {n.asset_id: n for n in revision.nodes}
    node = graph.get(_VERIFY)
    _require(node is not None and node.kind == "verify")
    attempt = _attempt(cx, attempt_id, run_id)
    _require(attempt is not None and attempt["transport"] == "local" and attempt["node_id"] == node.node_id
             and attempt["revision_id"] == revision.revision_id and attempt["state"] in (
                  "running", "failed", "interrupted", "completed"))
    materialized = store._materialize(cx, run, by_id[node.node_id], rows)
    _require(attempt["request_json"] == canonical(materialized)
             and attempt["request_digest"] == digest_json(materialized))
    if claim is not None:
        row = store._current(cx, claim, ("running",))
        _require(not row["cancel_requested"] and claim.node_id == node.node_id and claim.state == "running"
                 and context.node == node and context.revision == revision)
    # Never borrow from a different producer or fall back to a similarly
    # shaped retained asset. First slice holds interrupted-output reuse.
    assets = AssetStore(store) if assets is None else assets
    _require(isinstance(assets, AssetStore) and assets.store is store)
    pins = {}
    for name, kind in _ARTIFACTS.items():
        spec = graph.get(name)
        _require(spec is not None)
        saved = by_id[spec.node_id]
        _require(saved["state"] == "done" and saved["asset_revision_id"])
        asset = assets.get(saved["asset_revision_id"])
        producer_id, = cx.execute("SELECT producer_attempt_id FROM v3_assets WHERE revision_id=?",
                                  (asset.revision_id,)).fetchone()
        producer = _attempt(cx, producer_id, run_id)
        source = store._materialize(cx, run, saved, rows)
        _require(asset.kind == kind and asset.asset_id == name and asset.producer_node_id == spec.node_id
                 and asset.provenance == "synthetic_offline"
                 and producer is not None and producer["transport"] == "local" and producer["state"] == "completed"
                 and producer["asset_revision_id"] == asset.revision_id and producer["node_id"] == spec.node_id
                 and producer["revision_id"] == revision.revision_id
                 and producer["request_json"] == canonical(source) and producer["request_digest"] == digest_json(source)
                 and (context is None or context.inputs.get(name) == asset))
        if name == "_timeline":
            raw = _read_verified(assets, asset, limit=_MAX_TIMELINE)
            if type(revision) is PrivateDissolveRevision:
                from .hard_cut_native_dissolve import _SILENT_VTT
                from .private_dissolve_export import dissolve_timeline_bytes

                _require(raw == dissolve_timeline_bytes(revision))
                expected_vtt = _SILENT_VTT
            else:
                timeline = validate_timeline(json.loads(raw))
                pinned = (revision.compiler_version == CAPTION_COMPILER_VERSION
                          or type(revision) in (PrivateClaimedRevision, PrivateNarratedRevision))
                if pinned:
                    verify_pinned_caption_report(timeline, asset.metadata.get("pinned_caption_evidence"), revision)
                expected_vtt = (pinned_webvtt(timeline) if pinned else webvtt(timeline)).encode("utf-8")
        elif name == "_captions":
            _require(_read_verified(assets, asset, limit=_MAX_CAPTIONS) == expected_vtt)
        else:
            assets.path(asset, verify=True)
        pins[name] = {"asset_revision_id": asset.revision_id, "sha256": asset.sha256,
                      "size_bytes": asset.size_bytes, "producer_attempt_id": producer_id,
                      "producer_request_sha256": producer["request_digest"]}
    return {"schema_version": SCHEMA, "scope": store.scope.to_dict(), "run_id": run_id,
            "execution_revision_id": revision.revision_id, "execution_sha256": revision.digest,
            "verify_node_id": node.node_id, "verify_attempt_id": attempt_id,
            "verify_request_sha256": attempt["request_digest"], "assets": pins,
            "status": "hold", "reason": REASON, "native_same_attempt_verified": False,
            "provider_dispatch_authorized": False, "production_qualified": False}


def _document(*args, **kwargs):
    try:
        return _snapshot(*args, **kwargs)
    except (OSError, KeyError, TypeError, ValueError, RecursionError, MediaError):
        raise Conflict("The private Verify hold's exact graph or retained bytes are unavailable.") from None


def _saved(cx, document):
    rows = cx.execute(f"SELECT {_text('document', _MAX_DOCUMENT)} AS document,"
                      f"{_text('sha256', 64)} AS sha256 FROM {_TABLE} WHERE attempt_id=? LIMIT 2",
                      (document["verify_attempt_id"],)).fetchall()
    _require(len(rows) == 1 and rows[0]["document"] == canonical(document)
             and rows[0]["sha256"] == digest_json(document))
    return document


def record_private_verify_hold(context):
    """Internal worker-only boundary; the exact current claim is rechecked."""
    _require(type(context) is NodeContext and context.run_id == context.claim.run_id)
    store, claim = context.store, context.claim
    _key(store, claim.run_id, claim.attempt_id)
    with store.tx(share_reads=True, timeout=.25) as cx:
        document = _document(store, cx, claim.run_id, claim.attempt_id, claim=claim, context=context)
        _layout(cx, create=True)
        if cx.execute(f"SELECT 1 FROM {_TABLE} WHERE attempt_id=?", (claim.attempt_id,)).fetchone():
            return _saved(cx, document)
        cx.execute(f"INSERT INTO {_TABLE} VALUES (?,?,?)",
                   (claim.attempt_id, canonical(document), digest_json(document)))
        return document


def reopen_private_verify_hold(store, run_id, attempt_id):
    """Read only the exact receipt and reverify scope, graph and retained bytes."""
    _key(store, run_id, attempt_id)
    with store.tx(False, share_reads=True, timeout=.25) as cx:
        if not _layout(cx):
            return None
        if not cx.execute(f"SELECT 1 FROM {_TABLE} WHERE attempt_id=?", (attempt_id,)).fetchone():
            return None
        return _saved(cx, _document(store, cx, run_id, attempt_id))


def private_verify_handler(context, _destination):
    """Optional owner-offline handler; never create a public verification asset."""
    record_private_verify_hold(context)
    raise MediaError(REASON, "The exact saved render lacks native same-attempt evidence.")
