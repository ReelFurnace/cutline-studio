"""Internal read-only binding for a future owner-only V3 Library entry.

No endpoint, link, download permission, or review verdict is created here.
A future HTTP adapter must authenticate, check the default private offline
workspace and opt-in, then construct the scope from its own authority.
"""

from hmac import compare_digest
import re
import sqlite3

from .. import budget_contract
from ..db import Conflict
from .api import APIError
from .compiled_storyboard import _ExistingOwnerReads, read_compiled_storyboard
from .execution import TrustedScope, digest_json
from .store import V3Store

SCHEMA = "cutline.library-export-selection.v1"
_OWNER_DEFAULT = TrustedScope("owner", "default")
_RUN = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
_PIN = re.compile(r"[a-f0-9]{64}")


def _require_owner(scope):
    if type(scope) is not TrustedScope or scope != _OWNER_DEFAULT:
        raise APIError(404, "LIBRARY_EXPORT_UNAVAILABLE", "This saved export is unavailable.")


def _binding(legacy, scope, run_id):
    _require_owner(scope)
    if type(run_id) is not str or _RUN.fullmatch(run_id) is None:
        raise APIError(400, "LIBRARY_EXPORT_SELECTION_INVALID", "Use an exact saved export selection.")
    # This trusted reader authenticates the raw artifacts and timeline within
    # one existing read-only snapshot. Do not replace this with the run list's
    # rendered state or with metadata/versions supplied by the browser.
    measured = read_compiled_storyboard(legacy, run_id)
    result = {
        "schema_version": SCHEMA,
        "scope": measured["scope"],
        "run_id": measured["run_id"],
        "execution_revision_id": measured["execution_revision_id"],
        "execution_digest": measured["execution_digest"],
        "timeline_digest": measured["timeline_digest"],
        "artifacts": measured["artifacts"],
        "fps": measured["fps"],
        "duration_frames": measured["duration_frames"],
    }
    return {**result, "selection_digest": digest_json(result)}


def current_library_export_binding(legacy, scope, run_id):
    """Describe an already validated bundle; no authorization or creative claim."""
    return _binding(legacy, scope, run_id)


def verify_library_export_selection(legacy, scope, run_id, expected_digest):
    """Return the exact currently selected bundle, or don't return a bundle."""
    if type(expected_digest) is not str or _PIN.fullmatch(expected_digest) is None:
        raise APIError(400, "LIBRARY_EXPORT_SELECTION_INVALID", "Use an exact saved export selection.")
    current = _binding(legacy, scope, run_id)
    if not compare_digest(current["selection_digest"], expected_digest):
        raise APIError(409, "LIBRARY_EXPORT_SELECTION_STALE",
                       "The selected saved export changed. Return to the Library and select it again.")
    return current


def recent_library_export_binding(legacy, scope):
    """Offer at most one recently saved ordinary export with verified bytes.

    Search only the existing bounded V3 inventory, never the legacy pager.
    Pick its first completed-looking row, then validate that exact run. An
    ineligible or changed candidate must not substitute another saved export.
    No candidate on this bounded shelf is not proof inventory is empty.
    """
    _require_owner(scope)
    try:
        inventory = V3Store(_ExistingOwnerReads(legacy), _OWNER_DEFAULT, initialize=False).list_runs()
    except (budget_contract.BudgetContractError, Conflict, OSError, sqlite3.Error):
        raise APIError(409, "LIBRARY_EXPORT_INVENTORY_HELD", "Saved export selections could not be checked.") from None
    candidate = next((row for row in inventory if row["state"] == "review" and not row["cancel_requested"]), None)
    if candidate is None:
        return None
    result = _binding(legacy, scope, candidate["id"])
    if result["execution_revision_id"] != candidate["revision_id"]:
        raise APIError(409, "LIBRARY_EXPORT_SELECTION_STALE",
                       "The selected saved export changed. Return to the Library and select it again.")
    return result
