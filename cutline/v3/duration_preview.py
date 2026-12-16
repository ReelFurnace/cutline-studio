"""Non-executable duration floor previews, stored outside the V3 run schema."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat
import unicodedata
import uuid

from .api import APIError, API_VERSION, fields, read_json
from .duration_intent import DurationIntent, DurationIntentError
from .execution import TrustedScope, canonical, digest_json
from .registry import REGISTRY_VERSION, offline_profiles

SCHEMA = "cutline.duration-floor-preview.v1"
PATH = "/api/v3/duration-floor-previews"
ID = re.compile(r"floor_preview_[0-9a-f]{32}\Z")
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
_TOKEN = re.compile(r"[a-zA-Z0-9_-]{1,96}\Z")
_MAX_SOURCES = 24
_MAX_PROGRAM_FRAMES = 3600  # Planning resource envelope, not a user duration maximum.
MAX_BODY = 32768
_MAX_RECORD_BYTES = 65536
_MAX_ROWS = 1024
_MAX_PER_SCOPE = 64
_APPLICATION_ID = 0x43544650
_DDL = (
    """CREATE TABLE floor_previews (
        id TEXT PRIMARY KEY, account_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
        request_id TEXT NOT NULL, request_sha256 TEXT NOT NULL, document TEXT NOT NULL,
        document_sha256 TEXT NOT NULL, UNIQUE(account_id,workspace_id,request_id)) WITHOUT ROWID""",
    """CREATE TRIGGER floor_previews_no_update BEFORE UPDATE ON floor_previews
        BEGIN SELECT RAISE(ABORT,'Floor preview records are immutable'); END""",
    """CREATE TRIGGER floor_previews_no_delete BEFORE DELETE ON floor_previews
        BEGIN SELECT RAISE(ABORT,'Floor preview records are immutable'); END""",
    """CREATE TRIGGER floor_previews_no_replace BEFORE INSERT ON floor_previews
        WHEN EXISTS(SELECT 1 FROM floor_previews WHERE id=NEW.id OR
            (account_id=NEW.account_id AND workspace_id=NEW.workspace_id AND request_id=NEW.request_id))
        BEGIN SELECT RAISE(ABORT,'Floor preview records are immutable'); END""",
)
_DDL_NAMES = ("floor_previews", "floor_previews_no_update", "floor_previews_no_delete", "floor_previews_no_replace")


def _hold():
    return APIError(503, "FLOOR_PREVIEW_HELD", "The saved floor preview store is unavailable.")


def _missing():
    return APIError(404, "FLOOR_PREVIEW_UNAVAILABLE", "No saved floor preview is available in this workspace.")


def _bad(code, message):
    return APIError(422, code, message)


def _object(value, keys):
    if type(value) is not dict or set(value) != keys:
        raise _bad("FLOOR_PREVIEW_FIELDS", "Use exactly the supported cut-only preview fields.")


def _identity(value, pattern):
    return isinstance(value, str) and bool(pattern.fullmatch(value))


def request_intent(data):
    """Validate the stable wire envelope independently of today's capability policy."""
    fields(data, {"api_version", "request_id", "duration_intent", "candidate"})
    if not _identity(data["request_id"], _TOKEN):
        raise APIError(400, "FLOOR_PREVIEW_REQUEST_ID", "Use a bounded preview request identifier.")
    try:
        intent = DurationIntent.from_document(data["duration_intent"])
    except DurationIntentError as error:
        raise APIError(400, error.code, str(error)) from None
    return intent


def prepare(data):
    """Validate bounded, source-based authoring data. This returns no grant."""
    intent = request_intent(data)
    candidate = data["candidate"]
    _object(candidate, {"sources", "placements"})
    sources, placements = candidate["sources"], candidate["placements"]
    if not (type(sources) is list and type(placements) is list and
            1 <= len(sources) == len(placements) <= _MAX_SOURCES):
        raise _bad("FLOOR_PREVIEW_SOURCE_COUNT", "Use one to 24 distinct motion sources, each placed once.")

    profile = offline_profiles().get("fixture-video")
    mode = next((option for option in profile.modes if option.mode == "text_to_video"), None) if profile else None
    if mode is None or (720, 1280) not in profile.sizes or mode.min_references != 0:
        raise _hold()
    supported = {}
    for source in sources:
        _object(source, {"id", "prompt", "mode", "duration_frames"})
        name, prompt, duration = source["id"], source["prompt"], source["duration_frames"]
        if (not _identity(name, _NAME) or name in supported
                or not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode("utf-8")) > 768
                or any(unicodedata.category(char) in ("Cc", "Cf") and char not in "\n\r\t" for char in prompt)):
            raise _bad("FLOOR_PREVIEW_SOURCE", "Use unique source IDs and bounded plain-text prompts.")
        if (source["mode"] != "text_to_video" or type(duration) is not int
                or not mode.min_frames <= duration <= mode.max_frames or duration % mode.step_frames):
            raise _bad("FLOOR_PREVIEW_CLIP_PROFILE", "Use the pinned full-motion fixture mode and clip increments.")
        supported[name] = duration

    cursor, used_sources, used_ids = 0, set(), set()
    for edit in placements:
        _object(edit, {"id", "source_id", "start_frame", "source_in_frame", "duration_frames"})
        name, source = edit["id"], edit["source_id"]
        start, inside, duration = edit["start_frame"], edit["source_in_frame"], edit["duration_frames"]
        if (not _identity(name, _NAME) or name in used_ids or not _identity(source, _NAME)
                or source not in supported or source in used_sources):
            raise _bad("FLOOR_PREVIEW_BINDING", "Place each declared source once under a unique placement ID.")
        if type(start) is not int or start != cursor or type(duration) is not int or duration <= 0:
            raise _bad("FLOOR_PREVIEW_COVERAGE", "Placements must cover the cut continuously from frame zero.")
        if type(inside) is not int or inside < 0 or inside + duration > supported[source]:
            raise _bad("FLOOR_PREVIEW_TRIM", "The proposed cut exceeds its source motion window.")
        cursor += duration
        if cursor > _MAX_PROGRAM_FRAMES:
            raise _bad("FLOOR_PREVIEW_RESOURCE_HOLD", "The proposal exceeds this authoring fixture's bounded planning envelope.")
        used_sources.add(source)
        used_ids.add(name)
    assessment = intent.assess(cursor)
    evidence = {"timebase_fps": 30, "planned_frames": cursor, "planned_source_frames": sum(supported.values()),
                "shortfall_frames": assessment.shortfall_frames,
                "planned_frames_in_legacy_range": assessment.planned_frames_in_legacy_range,
                "measured": False}
    policy = {"preview_version": SCHEMA, "registry_revision": REGISTRY_VERSION,
              "capability_id": profile.profile_id, "capability_revision": profile.revision,
              "mode": mode.mode, "frame_increment": mode.step_frames, "clip_min_frames": mode.min_frames,
              "clip_max_frames": mode.max_frames, "output_size": [720, 1280],
              "resource_revision": "bounded-cut-preview-v1", "planning_max_frames": _MAX_PROGRAM_FRAMES,
              "credential_version": None, "credential_status": "not_read",
              "tariff_revision": None, "pricing_status": "unqualified_not_quoted"}
    # detach from caller-owned mutable objects before returning/persisting
    request = canonical(data)
    return request, evidence, policy


def _match_path(path):
    if not path.is_absolute() or path.resolve(strict=True) != path or not stat.S_ISREG(path.lstat().st_mode):
        raise _hold()
    return path


class FloorPreviewStore:
    """An explicitly pre-provisioned scratch DB; construction creates nothing."""

    def __init__(self, db):
        self.db = Path(db)

    @classmethod
    def provision_fixture(cls, db):
        """Trusted setup only; never invoked by an HTTP request or Studio."""
        path = Path(db)
        if not path.is_absolute() or path.parent.resolve(strict=True) != path.parent:
            raise _hold()
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=1)) as cx:
            cx.execute(f"PRAGMA application_id={_APPLICATION_ID}")
            for statement in _DDL:
                cx.execute(statement)
            cx.commit()
        return cls(path)

    def _connect(self, *, write):
        path = _match_path(self.db)
        cx = sqlite3.connect(path.as_uri() + ("?mode=rw" if write else "?mode=ro"),
                             uri=True, timeout=2, isolation_level=None)
        try:
            cx.row_factory = sqlite3.Row
            if not write:
                cx.execute("PRAGMA query_only=ON")
            if cx.execute("PRAGMA application_id").fetchone()[0] != _APPLICATION_ID:
                raise _hold()
            entries = dict(cx.execute("SELECT name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))
            if entries != dict(zip(_DDL_NAMES, _DDL, strict=True)):
                raise _hold()
            return cx
        except BaseException:
            cx.close()
            raise

    @staticmethod
    def _scope(scope):
        if type(scope) is not TrustedScope:
            raise _hold()
        return scope.account_id, scope.workspace_id

    @staticmethod
    def _record(row, scope):
        raw = row["document"]
        try:
            if len(raw.encode("utf-8")) > _MAX_RECORD_BYTES:
                raise ValueError()
            document = read_json(raw.encode("utf-8"))
            if (canonical(document) != raw or hashlib.sha256(raw.encode("utf-8")).hexdigest() != row["document_sha256"]
                    or document["scope"] != scope.to_dict() or document["preview_id"] != row["id"]
                    or document["schema_version"] != SCHEMA or document["api_version"] != API_VERSION
                    or document["request_sha256"] != row["request_sha256"]
                    or digest_json(document["request"]) != row["request_sha256"]
                    or document["request"]["request_id"] != row["request_id"]
                    or document["executable"] is not False or document["provider_dispatch_authorized"] is not False
                    or document["production_qualified"] is not False or document["duration"]["measured"] is not False):
                raise ValueError()
            return raw.encode("utf-8")
        except (AttributeError, APIError, KeyError, TypeError, ValueError, UnicodeError):
            raise _hold() from None

    def create(self, scope, data):
        account, workspace = self._scope(scope)
        request_intent(data)
        # A saved replay is interpreted under its original policy snapshot,
        # not silently discarded/replanned if the ambient version changes.
        request = canonical(data)
        sha = hashlib.sha256(request.encode("utf-8")).hexdigest()
        key = data["request_id"]
        query = "SELECT * FROM floor_previews WHERE account_id=? AND workspace_id=? AND request_id=?"
        identity = (account, workspace, key)

        def replay(row):
            if sha != row["request_sha256"]:
                raise APIError(409, "FLOOR_PREVIEW_REPLAY_CONFLICT", "That preview request already identifies different input.")
            return self._record(row, scope)

        try:
            with closing(self._connect(write=False)) as cx:
                prior = cx.execute(query, identity).fetchone()
                if prior:
                    return replay(prior)
            exact, evidence, policy = prepare(data)
            if exact != request:
                raise _hold()
            with closing(self._connect(write=True)) as cx:
                cx.execute("BEGIN IMMEDIATE")
                prior = cx.execute(query, identity).fetchone()
                if prior:  # Lost response and concurrent retries share one immutable record.
                    return replay(prior)
                if (cx.execute("SELECT count(*) FROM floor_previews").fetchone()[0] >= _MAX_ROWS
                        or cx.execute("SELECT count(*) FROM floor_previews WHERE account_id=? AND workspace_id=?",
                                      (account, workspace)).fetchone()[0] >= _MAX_PER_SCOPE):
                    raise APIError(429, "FLOOR_PREVIEW_LIMIT", "This fixture reached its bounded saved preview limit.")
                preview = "floor_preview_" + uuid.uuid4().hex
                document = canonical({"schema_version": SCHEMA, "api_version": API_VERSION, "preview_id": preview,
                    "scope": scope.to_dict(), "request": data, "request_sha256": sha, "duration": evidence, "policy": policy,
                    "executable": False, "provider_dispatch_authorized": False, "production_qualified": False})
                encoded = document.encode("utf-8")
                if len(encoded) > _MAX_RECORD_BYTES:
                    raise _bad("FLOOR_PREVIEW_RESOURCE_HOLD", "The saved proposal exceeds the preview document limit.")
                cx.execute("INSERT INTO floor_previews VALUES (?,?,?,?,?,?,?)",
                           (preview, account, workspace, key, sha, document, hashlib.sha256(encoded).hexdigest()))
                cx.commit()
                return encoded
        except (OSError, sqlite3.Error):
            raise _hold() from None

    def read(self, scope, preview):
        account, workspace = self._scope(scope)
        if not _identity(preview, ID):
            raise _missing()
        try:
            with closing(self._connect(write=False)) as cx:
                row = cx.execute("SELECT * FROM floor_previews WHERE account_id=? AND workspace_id=? AND id=?",
                                 (account, workspace, preview)).fetchone()
                if row is None:
                    raise _missing()
                return self._record(row, scope)
        except (OSError, sqlite3.Error):
            raise _hold() from None
