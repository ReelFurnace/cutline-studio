"""Default-off preinit member WSGI boundary for explicitly isolated fixtures.

Never installed by Studio, environment flags, worker or deploy configuration.
This proof deliberately refuses running WAL and unqualified native storage.
"""
from contextlib import closing, contextmanager
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
import os
from pathlib import Path
import re
import sqlite3
import stat
from urllib.parse import urlsplit

from .. import budget_contract
from ..google_accounts import SESSION_COOKIE, _cookie_value
from ..workspaces import COOKIE, DEFAULT, ID as WORKSPACE_ID
from .api import APIError, read_json
from .duration_preview import MAX_BODY, ID, PATH, FloorPreviewStore, request_intent
from .execution import TrustedScope, canonical

FIXTURE_MARKER = ".cutline-floor-preview-fixture"
FIXTURE_BYTES = b"cutline.duration-preview.disposable.v1\n"
FIXTURE_DB = "floor-previews.sqlite3"


def _storage_hold():
    return APIError(503, "FLOOR_PREVIEW_STORAGE_UNQUALIFIED", "An existing isolated preview workspace is required.")


def _unavailable():
    return APIError(404, "FLOOR_PREVIEW_UNAVAILABLE", "The duration floor preview is unavailable.")


def _unauthorized():
    return APIError(401, "UNAUTHORIZED", "Sign in again.")


def _scope_changed():
    return APIError(409, "WORKSPACE_CHANGED", "Select the workspace again.")


def _selected_workspace(cookie):
    matches = [part for part in cookie.split(";") if part.split("=", 1)[0].strip() == COOKIE]
    if not matches:
        return DEFAULT
    try:
        item = SimpleCookie(matches[0]).get(COOKIE) if len(matches) == 1 else None
    except CookieError:
        item = None
    if item is None or not WORKSPACE_ID.fullmatch(item.value):
        raise _scope_changed()
    return item.value


def _regular_open(path):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise _storage_hold()
    if not stat.S_ISREG(path.lstat().st_mode):
        raise _storage_hold()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    stream = os.fdopen(fd, "rb")
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise _storage_hold()
    return stream


@contextmanager
def _existing_scope_reader(path):
    # Fixture only; this path/sidecar precondition is not a live SQLite VFS
    # or volume fence. Never ignore WAL or configure journal mode here.
    if any(os.path.lexists(str(path) + suffix) for suffix in ("-journal", "-wal", "-shm")):
        raise _storage_hold()
    with _regular_open(path) as handle:
        header = handle.read(20)
    if header[:16] != b"SQLite format 3\x00" or header[18:20] != b"\x01\x01":
        raise _storage_hold()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as cx:
        cx.row_factory = sqlite3.Row
        cx.execute("PRAGMA query_only=ON")
        cx.execute("BEGIN")
        budget_contract.validate(cx, path.parent)
        yield cx


class FloorPreviewWSGI:
    """Wrap the real Studio in scratch opt-in only, before cold tenant resolution."""

    def __init__(self, app, *, accounts=None, root=None, enabled=False):
        self.app = app
        self.accounts = accounts
        self.root = Path(root) if root is not None else None
        self.enabled = enabled is True

    def _fixture_paths(self):
        root, accounts = self.root, self.accounts
        if root is None or accounts is None or not accounts.public_signup:
            raise _storage_hold()
        parsed_origin = urlsplit(accounts.origin or "")
        if (parsed_origin.scheme != "https" or not parsed_origin.hostname
                or not parsed_origin.hostname.endswith(".invalid")):
            raise _storage_hold()
        if root.resolve(strict=True) != root or not root.is_dir():
            raise _storage_hold()
        with _regular_open(root / FIXTURE_MARKER) as handle:
            if handle.read(len(FIXTURE_BYTES) + 1) != FIXTURE_BYTES:
                raise _storage_hold()
        authority = accounts.store.db
        if authority != root / "studio" / "studio.sqlite3":
            raise _storage_hold()
        return authority, root / FIXTURE_DB

    @contextmanager
    def _authorize(self, e, cookie, authority):
        workspace = _selected_workspace(cookie)
        with _existing_scope_reader(authority) as auth:
            session = self.accounts._member_session(auth, cookie, self.accounts._now())
            if session is None:
                raise _unauthorized()
            member = session["member_id"]
            if not re.fullmatch(r"[0-9a-f]{32}", member):
                raise _storage_hold()
            label = member + "/" + workspace
            if (e.get("HTTP_X_CUTLINE_WORKSPACE") != label
                    or e.get("HTTP_X_CUTLINE_REVIEW_SCOPE") not in (None, label)):
                raise _scope_changed()
            if not auth.execute("SELECT 1 FROM initialized_account_store WHERE id=?", (member,)).fetchone():
                raise _unavailable()
            account = authority.parent / "members" / member
            with _existing_scope_reader(account / "studio.sqlite3") as catalog:
                if not catalog.execute("SELECT 1 FROM owner_workspaces WHERE id=?", (workspace,)).fetchone():
                    raise _unavailable()
                if not catalog.execute("SELECT 1 FROM workspace_settings WHERE singleton=1 AND trim(brief)<>''").fetchone():
                    raise APIError(409, "ONBOARDING_REQUIRED", "Complete setup first.")
                scope = TrustedScope(member, workspace)
                if workspace == DEFAULT:
                    yield scope
                else:
                    database = account / "owner-workspaces" / workspace / "studio.sqlite3"
                    with _existing_scope_reader(database):
                        yield scope

    def _route(self, e, path):
        if not self.enabled:
            raise _unavailable()
        lookup = path.removeprefix(PATH + "/") if path.startswith(PATH + "/") else None
        method = e.get("REQUEST_METHOD")
        if (path == PATH and method != "POST") or (path != PATH and (method != "GET" or not ID.fullmatch(lookup or ""))):
            raise _unavailable()
        if (self.accounts is None or not self.accounts.origin or e.get("HTTP_ORIGIN") != self.accounts.origin
                or e.get("HTTP_X_CUTLINE_INTENT") != "studio" or e.get("QUERY_STRING")):
            raise APIError(403, "ORIGIN_OR_INTENT", "Use the isolated studio's controls.")
        cookie = e.get("HTTP_COOKIE", "")
        if not _cookie_value(cookie, SESSION_COOKIE):
            raise _unauthorized()
        data = None
        if method == "POST":
            size = e.get("CONTENT_LENGTH", "")
            if (e.get("CONTENT_TYPE") != "application/json" or not isinstance(size, str)
                    or not re.fullmatch(r"[1-9][0-9]{0,4}", size) or int(size) > MAX_BODY):
                raise APIError(400, "REQUEST_SIZE", "Use a bounded JSON preview request.")
            raw = e["wsgi.input"].read(int(size))
            if not isinstance(raw, bytes) or len(raw) != int(size):
                raise APIError(400, "REQUEST_SIZE", "The preview request is incomplete.")
            data = read_json(raw)
            request_intent(data)
        authority, database = self._fixture_paths()
        with self._authorize(e, cookie, authority) as scope:
            preview = FloorPreviewStore(database)
            return preview.create(scope, data) if method == "POST" else preview.read(scope, lookup)

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "")
        if path != PATH and not path.startswith(PATH + "/"):
            return self.app(environ, start_response)
        try:
            status, body = 200, self._route(environ, path)
        except APIError as error:
            status, body = error.status, canonical(error.public()).encode("utf-8")
        except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error, budget_contract.BudgetContractError):
            error = _storage_hold()
            status, body = error.status, canonical(error.public()).encode("utf-8")
        start_response(f"{status} {HTTPStatus(status).phrase}", [("Content-Type", "application/json"),
                      ("Content-Length", str(len(body))), ("Cache-Control", "no-store")])
        return [body]
