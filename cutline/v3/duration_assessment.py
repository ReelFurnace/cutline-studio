"""Default-off saved-plan advisory reader. Not installed in the production WSGI router."""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import time

from .. import budget_contract
from ..db import Conflict
from . import asset_history
from .api import APIError, API_VERSION, fields
from .duration_intent import DurationIntent, DurationIntentError
from .execution import ExecutionRevision, TrustedScope
from .store import _unique_archive_keys


PATH = "/api/v3/plans/duration-assessment"


class SavedDurationAssessment:
    """Construct only from the authenticated workspace resolver, never request-supplied paths."""
    def __init__(self, trusted_db: Path, scope: TrustedScope, *, enabled=False):
        self.db = trusted_db
        self.scope = scope
        self.enabled = enabled is True

    def post(self, path, data):
        if path != PATH or not self.enabled:
            raise APIError(404, "NOT_FOUND", "This V3 action is unavailable.")
        fields(data, {"api_version", "plan_id", "duration_intent"})
        if type(data["plan_id"]) is not str or not re.fullmatch(r"plan_[a-f0-9]{32}", data["plan_id"]):
            raise APIError(400, "PLAN_ID", "Select a saved offline plan.")
        try:
            intent = DurationIntent.from_document(data["duration_intent"])
        except DurationIntentError as err:
            raise APIError(400, err.code, str(err)) from None
        revision = self._read(data["plan_id"])
        try:
            frames = revision.manifest["timeline"]["duration_frames"]
            assessment = intent.assess(frames)
        except (KeyError, TypeError, ValueError):
            raise APIError(409, "PLAN_INTEGRITY", "A compatible verified plan is required.") from None
        return 200, {"api_version": API_VERSION, "duration_source": "saved_plan",
                     "planned_frames": frames, "fps": 30, "shortfall_frames": assessment.shortfall_frames,
                     "measured": False, "provider_dispatch_authorized": False,
                     "notice": "Planned visual duration only. No export was measured and no generation was authorized."}

    def _read(self, plan_id):
        unavailable = APIError(404, "PLAN_UNAVAILABLE", "The saved plan is unavailable in this workspace.")
        try:
            if not isinstance(self.scope, TrustedScope) or not isinstance(self.db, Path):
                raise ValueError()
            if not self.db.is_absolute() or self.db.resolve(strict=True) != self.db:
                raise ValueError()
            # mode=ro forbids database creation/writes; query_only adds a connection guard.
            with closing(sqlite3.connect(self.db.as_uri()+"?mode=ro", uri=True, timeout=1)) as cx:
                cx.row_factory = sqlite3.Row
                cx.execute("PRAGMA query_only=ON")
                cx.execute("BEGIN")
                budget_contract.validate(cx, self.db.parent)
                if not cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v3_api_plans'").fetchone():
                    raise unavailable
                asset_history.validate_constructor(cx, self.scope)
                row = cx.execute("SELECT CASE WHEN length(CAST(document AS BLOB)) <= ? THEN document END AS document,"
                                 "revision_digest,expires FROM v3_api_plans WHERE id=? AND scope=?",
                                 (asset_history.MAX_ROW_BYTES, plan_id,
                                  self.scope.account_id+"/"+self.scope.workspace_id)).fetchone()
                if row is None:
                    raise unavailable
                doc = json.loads(row["document"], object_pairs_hook=_unique_archive_keys)
                revision = ExecutionRevision.from_dict(doc)
                if revision.scope != self.scope or revision.digest != row["revision_digest"] or type(row["expires"]) is not int:
                    raise ValueError()
                if row["expires"] <= int(time.time()):
                    raise APIError(409, "PLAN_EXPIRED", "Refresh the offline preview before checking its planned duration.")
                return revision
        except FileNotFoundError:
            raise unavailable from None
        except (budget_contract.BudgetContractError, Conflict, OSError, sqlite3.Error, ValueError, TypeError, KeyError, RecursionError):
            raise APIError(409, "PLAN_INTEGRITY", "A compatible verified plan is required.") from None
