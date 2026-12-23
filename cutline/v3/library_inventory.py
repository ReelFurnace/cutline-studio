"""Bounded, read-only V3 Library inventory for the private owner workspace.

Listing reports registered run metadata, never byte verification or release
eligibility. A separate exact selection must authenticate saved media.
"""
from hashlib import sha256
import hmac
import re
import secrets
import sqlite3
import time

from .. import budget_contract
from ..db import Conflict
from . import asset_history
from .api import APIError
from .compiled_storyboard import _ExistingOwnerReads
from .execution import EXECUTION_SCHEMA, canonical, digest_json
from .library_export_selection import _OWNER_DEFAULT, _require_owner
from .speech_execution import SUPPORTED_COMPILERS

SCHEMA = "cutline.library-v3-inventory.v1"
PAGE_SIZE = 30
_LIFETIME = 15 * 60
_MAX_ROWID = (1 << 63) - 1
_RUN_PATTERN = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
_CURSOR = re.compile(rf"v1\.([1-9][0-9]{{0,18}})\.([1-9][0-9]{{0,11}})\.({_RUN_PATTERN})\.([a-f0-9]{{64}})")
_RUN = re.compile(_RUN_PATTERN)
_REVISION = re.compile(r"execution_[a-f0-9]{64}")
_ASSET = re.compile(r"asset_[a-f0-9]{32}")
_HASH = re.compile(r"[a-f0-9]{64}")
_ROLES = {"_render": "video", "_captions": "captions", "_timeline": "timeline", "_verification": "verify"}
_PROCESS_KEY = secrets.token_bytes(32)
_COMPILERS = tuple(sorted(SUPPORTED_COMPILERS))
_JSON = "CASE WHEN json_valid(e.document) THEN e.document END"
_VISIBLE = (
    "e.digest=r.request_digest AND r.revision_id='execution_' || e.digest "
    f"AND json_extract(({_JSON}),'$.schema_version')=? "
    f"AND json_extract(({_JSON}),'$.scope.account_id')=? "
    f"AND json_extract(({_JSON}),'$.scope.workspace_id')=? "
    f"AND json_extract(({_JSON}),'$.compiler_version') IN ({','.join('?' for _ in _COMPILERS)})"
)
_ARGS = (EXECUTION_SCHEMA, _OWNER_DEFAULT.account_id, _OWNER_DEFAULT.workspace_id, *_COMPILERS)
_ROWS = (
    "SELECT r.id,r.revision_id,r.created,r.state,r.cancel_requested,r.rowid AS position "
    "FROM v3_runs r JOIN v3_execution_revisions e ON e.id=r.revision_id WHERE "
)


def _stale():
    return APIError(409, "LIBRARY_V3_CURSOR_STALE", "Start again to see the current saved runs.")


def _held():
    return APIError(409, "LIBRARY_V3_INVENTORY_HELD", "Saved V3 run metadata could not be checked.")


def _signature(reader, ceiling, anchor, issued, marker):
    # Not a media credential. Bind the continuation to this process,
    # existing database, snapshot high-water witness and exact marker.
    data = canonical([
        SCHEMA, str(reader.db), _OWNER_DEFAULT.to_dict(), ceiling, anchor, issued,
        marker["id"], marker["revision_id"], marker["created"], marker["position"],
    ]).encode("utf-8")
    return hmac.new(_PROCESS_KEY, data, sha256).hexdigest()


def _envelope(rows, cursor):
    return {"schema_version": SCHEMA, "scope": _OWNER_DEFAULT.to_dict(),
            "runs": rows, "next_cursor": cursor}


def selection_pin(run_id, execution_revision_id, artifacts):
    return digest_json({"schema": "cutline.library-inventory-selection.v1", "run_id": run_id,
                        "scope": _OWNER_DEFAULT.to_dict(), "revision": execution_revision_id,
                        "artifacts": artifacts})


def _registered_pin(cx, row):
    entries = cx.execute(
        "SELECT a.asset_id,a.revision_id,a.sha256 FROM v3_nodes n JOIN v3_assets a "
        "ON n.asset_revision_id=a.revision_id WHERE n.run_id=? AND n.state='done' "
        "AND a.asset_id IN ('_render','_captions','_timeline','_verification') LIMIT 5",
        (row["id"],)).fetchall()
    if len(entries) != 4 or {item["asset_id"] for item in entries} != _ROLES.keys():
        return None
    if not all(_ASSET.fullmatch(item["revision_id"] or "") and _HASH.fullmatch(item["sha256"] or "")
               for item in entries):
        return None
    artifacts = {_ROLES[item["asset_id"]]: {"revision_id": item["revision_id"], "sha256": item["sha256"]}
                 for item in entries}
    return selection_pin(row["id"], row["revision_id"], artifacts)


def _row(cx, row):
    if (not _RUN.fullmatch(row["id"] or "") or not _REVISION.fullmatch(row["revision_id"] or "")
            or type(row["created"]) is not int or row["created"] < 0
            or row["state"] not in {"queued", "running", "hold", "review", "cancelled"}
            or type(row["cancel_requested"]) is not int or row["cancel_requested"] not in (0, 1)):
        raise _held()
    candidate = row["state"] == "review" and not row["cancel_requested"]
    return {
        "run_id": row["id"], "execution_revision_id": row["revision_id"], "created": row["created"],
        "state": row["state"], "cancel_requested": bool(row["cancel_requested"]),
        "export_status": "check_required" if candidate else "not_ready",
        "selection_pin": _registered_pin(cx, row) if candidate else None,
    }


def read_library_inventory(legacy, scope, *, cursor=None, page_size=PAGE_SIZE):
    """Freeze insertion membership; show current metadata for retained runs.

    Continuations expire and do not survive a process restart. Existing rows
    can update status or disappear; an absent anchor/marker requests restart
    rather than guessing an offset. Fresh pages start a new traversal.
    """
    _require_owner(scope)
    if type(page_size) is not int or not 1 <= page_size <= PAGE_SIZE:
        raise ValueError("V3 Library page size exceeds the fixed bound.")
    marker_id = expected = None
    if cursor is not None:
        match = _CURSOR.fullmatch(cursor) if type(cursor) is str and len(cursor) <= 140 else None
        if match is None:
            raise _stale()
        ceiling, issued, marker_id, expected = match.groups()
        ceiling, issued = int(ceiling), int(issued)
        if not 0 < ceiling <= _MAX_ROWID or not 0 <= int(time.time()) - issued < _LIFETIME:
            raise _stale()
    reader = _ExistingOwnerReads(legacy)
    try:
        with reader.tx(False) as cx:
            # Validate known graph/scope under the same read-only snapshot.
            # Never call the constructor or install indexes/tables from here.
            asset_history.validate(cx)
            asset_history.validate_constructor(cx, scope)
            marker = None
            if expected is None:
                anchor = cx.execute("SELECT rowid,id FROM v3_runs ORDER BY rowid DESC LIMIT 1").fetchone()
                if anchor is None:
                    return _envelope([], None)
                ceiling, issued = anchor["rowid"], int(time.time())
                if not 0 < ceiling <= _MAX_ROWID:
                    raise _held()
            else:
                anchor = cx.execute("SELECT rowid,id FROM v3_runs WHERE rowid=?", (ceiling,)).fetchone()
                marker = cx.execute(_ROWS + "r.id=? AND r.rowid<=? AND " + _VISIBLE,
                                    (marker_id, ceiling, *_ARGS)).fetchone()
                if anchor is None or marker is None or not hmac.compare_digest(
                        expected, _signature(reader, ceiling, anchor["id"], issued, marker)):
                    raise _stale()
            condition, params = "", ()
            if marker is not None:
                condition, params = " AND (r.created,r.rowid) < (?,?)", (marker["created"], marker["position"])
            rows = cx.execute(_ROWS + "r.rowid<=? AND " + _VISIBLE + condition
                              + " ORDER BY r.created DESC,r.rowid DESC LIMIT ?",
                              (ceiling, *_ARGS, *params, page_size + 1)).fetchall()
            next_cursor = None
            if len(rows) > page_size:
                last = rows[page_size - 1]
                pin = _signature(reader, ceiling, anchor["id"], issued, last)
                next_cursor = f"v1.{ceiling}.{issued}.{last['id']}.{pin}"
            return _envelope([_row(cx, row) for row in rows[:page_size]], next_cursor)
    except (budget_contract.BudgetContractError, Conflict, OSError, sqlite3.Error, TypeError):
        raise _held() from None
