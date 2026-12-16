"""Unregistered WSGI fixture for quiescent, disposable rollback-journal databases ONLY."""
from contextlib import closing, contextmanager
from http import HTTPStatus
from http.cookies import SimpleCookie, CookieError
import json
import os
import re
import sqlite3
import stat

from cutline import budget_contract
from cutline.google_accounts import SESSION_COOKIE, _cookie_value
from cutline.v3.api import APIError, fields, read_json
from cutline.v3.duration_assessment import PATH, SavedDurationAssessment
from cutline.v3.duration_intent import DurationIntent, DurationIntentError
from cutline.v3.execution import TrustedScope
from cutline.workspaces import COOKIE, DEFAULT, ID


def hold():
    return APIError(503, "READ_FOOTPRINT_UNQUALIFIED", "The existing read scope is unavailable.")


def existing(db):
    # A fixture precondition, not a concurrency fence or a live SQLite VFS sandbox.
    # Do not open a WAL database, create missing sidecars or ignore live WAL frames.
    if any(os.path.lexists(str(db)+suffix) for suffix in ("-wal", "-shm", "-journal")):
        raise hold()
    if db.resolve(strict=True) != db or not stat.S_ISREG(db.lstat().st_mode):
        raise hold()
    with db.open("rb") as source:
        head = source.read(20)
    if head[:16] != b"SQLite format 3\x00" or head[18:20] != b"\x01\x01":
        raise hold()
    return db


@contextmanager
def read(db):
    with closing(sqlite3.connect(existing(db).as_uri()+"?mode=ro", uri=True, timeout=1)) as cx:
        cx.row_factory = sqlite3.Row
        cx.execute("PRAGMA query_only=ON")
        cx.execute("BEGIN")
        budget_contract.validate(cx, db.parent)
        yield cx


def parsed_workspace(cookie):
    matches = [part for part in cookie.split(";") if part.split("=", 1)[0].strip() == COOKIE]
    if not matches:
        return DEFAULT
    try:
        item = SimpleCookie(matches[0]).get(COOKIE) if len(matches) == 1 else None
    except CookieError:
        item = None
    if item is None or not ID.fullmatch(item.value):
        raise APIError(409, "WORKSPACE_CHANGED", "Select the workspace again.")
    return item.value


class PreinitMemberFixture:
    def __init__(self, accounts, *, enabled=False):
        self.accounts, self.enabled = accounts, enabled is True

    def _handle(self, e):
        if not self.enabled or e.get("PATH_INFO") != PATH or e.get("REQUEST_METHOD") != "POST":
            raise APIError(404, "NOT_FOUND", "Not available.")
        # Trusted configured origin, never compare against a caller's Host or a cached identity.
        if not self.accounts.public_signup or not self.accounts.origin or e.get("HTTP_ORIGIN") != self.accounts.origin or e.get("HTTP_X_CUTLINE_INTENT") != "studio":
            raise APIError(403, "ORIGIN_OR_INTENT", "Use the studio's controls.")
        size = e.get("CONTENT_LENGTH", "")
        if e.get("CONTENT_TYPE") != "application/json" or not re.fullmatch(r"[1-9][0-9]{0,3}", size) or int(size) > 2048:
            raise APIError(400, "REQUEST_SIZE", "Use a small assessment request.")
        cookie = e.get("HTTP_COOKIE", "")
        if not _cookie_value(cookie, SESSION_COOKIE):
            raise APIError(401, "UNAUTHORIZED", "Sign in again.")
        raw = e["wsgi.input"].read(int(size))
        if len(raw) != int(size):
            raise APIError(400, "REQUEST_SIZE", "Incomplete request.")
        data = read_json(raw)
        fields(data, {"api_version", "plan_id", "duration_intent"})
        if not isinstance(data["plan_id"], str) or not re.fullmatch(r"plan_[0-9a-f]{32}", data["plan_id"]):
            raise APIError(400, "PLAN_ID", "Select a plan.")
        try:
            DurationIntent.from_document(data["duration_intent"])
        except DurationIntentError as err:
            raise APIError(400, err.code, str(err)) from None
        workspace = parsed_workspace(cookie)
        root = self.accounts.store.db
        with read(root) as authority:
            session = self.accounts._member_session(authority, cookie, self.accounts._now())
            if not session:
                raise APIError(401, "UNAUTHORIZED", "Sign in again.")
            member = session["member_id"]
            if not re.fullmatch(r"[0-9a-f]{32}", member):
                raise hold()
            if e.get("HTTP_X_CUTLINE_WORKSPACE") != member+"/"+workspace or e.get("HTTP_X_CUTLINE_REVIEW_SCOPE") not in (None, member+"/"+workspace):
                raise APIError(409, "WORKSPACE_CHANGED", "Select the workspace again.")
            if not authority.execute("SELECT 1 FROM initialized_account_store WHERE id=?", (member,)).fetchone():
                raise APIError(404, "UNAVAILABLE", "Existing workspace required.")
            account = root.parent/"members"/member
            with read(account/"studio.sqlite3") as catalog:
                if not catalog.execute("SELECT 1 FROM workspace_settings WHERE singleton=1 AND trim(brief)<>''").fetchone():
                    raise APIError(409, "ONBOARDING_REQUIRED", "Complete setup first.")
                if not catalog.execute("SELECT 1 FROM owner_workspaces WHERE id=?", (workspace,)).fetchone():
                    raise APIError(404, "UNAVAILABLE", "Existing workspace required.")
                directory = account if workspace == DEFAULT else account/"owner-workspaces"/workspace
                return SavedDurationAssessment(existing(directory/"studio.sqlite3"), TrustedScope(member,workspace),
                                               enabled=True).post(PATH, data)

    def __call__(self, environ, start_response):
        try:
            status, value = self._handle(environ)
        except APIError as err:
            status, value = err.status, err.public()
        except (OSError, RuntimeError, sqlite3.Error, budget_contract.BudgetContractError):
            err = hold()
            status, value = err.status, err.public()
        start_response(f"{status} {HTTPStatus(status).phrase}", [("Content-Type","application/json"),
                                                                 ("Cache-Control","no-store")])
        return [json.dumps(value).encode()]
