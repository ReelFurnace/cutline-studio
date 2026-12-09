"""Durable cooperative read cursors for already accepted legacy video jobs.

This helper never purchases, settles money, changes keys or replaces receipts.
All database access uses the workspace Store transaction and its writer fence.
"""
import hashlib
import json
import math
from pathlib import Path
import re
import time

from . import media
from .artifact_recovery import ArtifactStorageError
from .db import Conflict
from .providers import ProviderError

WINDOW_SECONDS = 600
READ_LIMITS = {"poll": 60, "file": 12, "download": 3}
_COLUMNS = {"poll": "poll_count", "file": "file_count", "download": "download_count"}
_PREFIX = "legacy_video_poll_"
_VERSION = "legacy_video_poll_version"
_CURSOR = "legacy_video_poll_cursor"
_ACCEPTANCE = "legacy_video_poll_acceptance"
MAX_OBSERVATION_BYTES = 45_000_000  # 32 MB inline media, base64 and envelope.
_DDL = {
    _VERSION: """CREATE TABLE legacy_video_poll_version (
      singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL CHECK(version=1))""",
    _CURSOR: """CREATE TABLE legacy_video_poll_cursor (
      run_id TEXT NOT NULL, step TEXT NOT NULL, receipt TEXT NOT NULL, pins_digest TEXT NOT NULL,
      phase TEXT NOT NULL CHECK(phase IN ('poll','file','download','inline_pending','inline','adapter','done')),
      locator TEXT, inline_name TEXT, inline_sha TEXT, inline_size INTEGER, result_json TEXT,
      next_due REAL NOT NULL, deadline REAL NOT NULL,
      poll_count INTEGER NOT NULL DEFAULT 0 CHECK(poll_count>=0),
      file_count INTEGER NOT NULL DEFAULT 0 CHECK(file_count>=0),
      download_count INTEGER NOT NULL DEFAULT 0 CHECK(download_count>=0),
      total_reads INTEGER NOT NULL DEFAULT 0 CHECK(total_reads>=0),
      window INTEGER NOT NULL DEFAULT 1 CHECK(window>0),
      exhausted INTEGER NOT NULL DEFAULT 0 CHECK(exhausted IN (0,1)),
      initial_observed INTEGER NOT NULL DEFAULT 0 CHECK(initial_observed IN (0,1)),
      last_error TEXT, PRIMARY KEY(run_id,step,receipt),
      FOREIGN KEY(run_id,step) REFERENCES steps(run_id,name))""",
    _ACCEPTANCE: """CREATE TABLE legacy_video_poll_acceptance (
      run_id TEXT NOT NULL, step TEXT NOT NULL, receipt TEXT NOT NULL,
      observation_json TEXT, observation_sha TEXT, capture_error TEXT,
      PRIMARY KEY(run_id,step,receipt),
      CHECK((capture_error IS NULL AND observation_json IS NOT NULL AND observation_sha IS NOT NULL)
        OR (capture_error IS NOT NULL AND observation_json IS NULL AND observation_sha IS NULL)),
      FOREIGN KEY(run_id,step,receipt) REFERENCES legacy_video_poll_cursor(run_id,step,receipt))""",
    _PREFIX+"acceptance_no_update": """CREATE TRIGGER legacy_video_poll_acceptance_no_update
      BEFORE UPDATE ON legacy_video_poll_acceptance
      BEGIN SELECT RAISE(ABORT,'Initial provider observation is immutable'); END""",
    _PREFIX+"acceptance_no_delete": """CREATE TRIGGER legacy_video_poll_acceptance_no_delete
      BEFORE DELETE ON legacy_video_poll_acceptance
      BEGIN SELECT RAISE(ABORT,'Initial provider observation is retained'); END""",
    _PREFIX+"identity": """CREATE TRIGGER legacy_video_poll_identity
      BEFORE UPDATE OF run_id,step,receipt,pins_digest ON legacy_video_poll_cursor
      BEGIN SELECT RAISE(ABORT,'Accepted provider cursor identity is immutable'); END""",
    _PREFIX+"no_delete": """CREATE TRIGGER legacy_video_poll_no_delete
      BEFORE DELETE ON legacy_video_poll_cursor
      BEGIN SELECT RAISE(ABORT,'Provider recovery history is retained'); END""",
    _PREFIX+"media_identity": """CREATE TRIGGER legacy_video_poll_media_identity
      BEFORE UPDATE OF locator,inline_sha ON legacy_video_poll_cursor
      WHEN (OLD.locator IS NOT NULL AND NEW.locator IS NOT OLD.locator)
        OR (OLD.inline_sha IS NOT NULL AND NEW.inline_sha IS NOT OLD.inline_sha)
      BEGIN SELECT RAISE(ABORT,'Accepted media identity is immutable'); END""",
    _PREFIX+"lifetime_reads": """CREATE TRIGGER legacy_video_poll_lifetime_reads
      BEFORE UPDATE OF total_reads ON legacy_video_poll_cursor WHEN NEW.total_reads<OLD.total_reads
      BEGIN SELECT RAISE(ABORT,'Provider read history cannot decrease'); END""",
    _PREFIX+"version_no_update": """CREATE TRIGGER legacy_video_poll_version_no_update
      BEFORE UPDATE ON legacy_video_poll_version
      BEGIN SELECT RAISE(ABORT,'Provider cursor version is immutable'); END""",
    _PREFIX+"version_no_delete": """CREATE TRIGGER legacy_video_poll_version_no_delete
      BEFORE DELETE ON legacy_video_poll_version
      BEGIN SELECT RAISE(ABORT,'Provider cursor version is immutable'); END""",
}

# SQLite REPLACE can delete a conflicting row without firing DELETE triggers
# when recursive_triggers is off. Reject insertion collisions explicitly.
for _table, _identity in (
        (_VERSION, "singleton=NEW.singleton"),
        (_CURSOR, "run_id=NEW.run_id AND step=NEW.step AND receipt=NEW.receipt"),
        (_ACCEPTANCE, "run_id=NEW.run_id AND step=NEW.step AND receipt=NEW.receipt")):
    _guard = _table + "_no_replace"
    _DDL[_guard] = (f"CREATE TRIGGER {_guard} BEFORE INSERT ON {_table} "
                   f"WHEN EXISTS(SELECT 1 FROM {_table} WHERE ({_identity}) OR rowid=NEW.rowid) "
                   "BEGIN SELECT RAISE(ABORT,'Provider recovery history cannot be replaced'); END")


class StageDeferred(Exception):
    """Internal scheduler control: return to the supervisor without holding."""
    def __init__(self, *, progressed=True):
        self.progressed = bool(progressed)


def _sql(value):
    return " ".join(value.split()).lower()


def _schema(cx, *, initialize=False):
    existing = {row[0]: row[1] for row in cx.execute(
        "SELECT name,sql FROM sqlite_master WHERE name GLOB 'legacy_video_poll_*' AND type IN ('table','trigger')")}
    if not existing and initialize:
        for statement in _DDL.values():
            cx.execute(statement)
        cx.execute("INSERT INTO legacy_video_poll_version VALUES(1,1)")
        return True
    if not existing:
        return False
    if set(existing) != set(_DDL) or any(_sql(existing[k] or "") != _sql(v) for k, v in _DDL.items()):
        raise Conflict("The saved provider recovery contract is incomplete or unsupported. Restore it before continuing.")
    rows = cx.execute("SELECT singleton,version FROM legacy_video_poll_version").fetchall()
    if len(rows) != 1 or tuple(rows[0]) != (1, 1):
        raise Conflict("The saved provider recovery version is unavailable.")
    return True


def resume_window(cx, rid):
    """Call only inside the already-authorized Store.resume transaction."""
    if not _schema(cx):
        return
    rows = cx.execute("SELECT p.* FROM legacy_video_poll_cursor p JOIN steps s "
        "ON s.run_id=p.run_id AND s.name=p.step AND s.request_id=p.receipt "
        "WHERE p.run_id=? AND s.state='accepted'", (rid,)).fetchall()
    for row in rows:
        if row["deadline"] == 0:
            continue  # The same unconsumed resume window is already open.
        cx.execute("UPDATE legacy_video_poll_cursor SET next_due=0,deadline=0,poll_count=0,file_count=0,"
            "download_count=0,window=window+1,exhausted=0,last_error=NULL WHERE run_id=? AND step=? AND receipt=?",
            (rid, row["step"], row["receipt"]))
        cx.execute("INSERT INTO events(run_id,stage,message) VALUES (?,?,?)",
            (rid, row["step"], "Owner reopened bounded reads for the original accepted operation; prior read counts and exposure retained"))


class RecoveryCursor:
    def __init__(self, store, *, clock=time.time, poll_delay=5):
        if not isinstance(poll_delay, (int, float)) or not math.isfinite(poll_delay) or not 0 <= poll_delay <= 60:
            raise ValueError("Polling delay must be bounded.")
        self.store, self.clock, self.poll_delay = store, clock, float(poll_delay)
        with store.tx() as cx:
            _schema(cx, initialize=True)

    def validate(self):
        with self.store.tx(False) as cx:
            if not _schema(cx):
                raise Conflict("The saved provider recovery contract is unavailable.")

    def now(self):
        value = self.clock()
        if not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 10**12:
            raise Conflict("The provider recovery clock is unavailable.")
        return float(value)

    @staticmethod
    def _pins(run, step):
        raw = json.dumps({"run_id": run["id"], "step": step["name"], "provider": step["provider"],
            "receipt": step["request_id"], "key_version": run["provider_key_version"],
            "models": run["provider_models"]}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode()).hexdigest()

    def ensure(self, rid, name, receipt):
        now = self.now()
        with self.store.tx() as cx:
            if not _schema(cx):
                raise Conflict("The saved provider recovery contract is unavailable.")
            run = cx.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
            step = cx.execute("SELECT * FROM steps WHERE run_id=? AND name=?", (rid, name)).fetchone()
            if run is None or step is None or step["state"] != "accepted" or step["request_id"] != receipt:
                raise Conflict("The original accepted provider operation is unavailable.")
            pins = self._pins(run, step)
            row = cx.execute("SELECT * FROM legacy_video_poll_cursor WHERE run_id=? AND step=? AND receipt=?", (rid, name, receipt)).fetchone()
            if row is None:
                cx.execute("INSERT INTO legacy_video_poll_cursor(run_id,step,receipt,pins_digest,phase,next_due,deadline) "
                    "VALUES (?,?,?,?,'poll',?,?)", (rid, name, receipt, pins, now, now+WINDOW_SECONDS))
            elif row["pins_digest"] != pins:
                raise Conflict("The original provider pins changed. Recovery cannot borrow another credential or model.")
            elif row["deadline"] == 0:
                cx.execute("UPDATE legacy_video_poll_cursor SET deadline=? WHERE run_id=? AND step=? AND receipt=?",
                    (now+WINDOW_SECONDS, rid, name, receipt))
        return self.get(rid, name, receipt)

    def accept(self, rid, name, receipt, observation):
        """Commit the known receipt and first response together, before interpretation.

        A malformed response still retains the known receipt and reservation. The
        private journal is bounded and never included in public run/event output.
        """
        encoded = digest = capture_error = None
        try:
            encoded = json.dumps(observation, ensure_ascii=True, allow_nan=False,
                                 separators=(",", ":"))
            if len(encoded) > MAX_OBSERVATION_BYTES:
                raise ValueError("Oversized observation")
            digest = hashlib.sha256(encoded.encode("ascii")).hexdigest()
        except (TypeError, ValueError, OverflowError, RecursionError):
            encoded = digest = None
            capture_error = "INITIAL_OBSERVATION_UNAVAILABLE"
        now = self.now()
        with self.store.tx() as cx:
            if not _schema(cx):
                raise Conflict("The saved provider recovery contract is unavailable.")
            changed = cx.execute("UPDATE steps SET state='accepted',request_id=?,artifact=NULL,reason=NULL "
                "WHERE run_id=? AND name=? AND state='dispatching'", (receipt, rid, name)).rowcount
            if changed != 1:
                raise Conflict("Stage state changed.")
            run = cx.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
            step = cx.execute("SELECT * FROM steps WHERE run_id=? AND name=?", (rid, name)).fetchone()
            cx.execute("INSERT INTO legacy_video_poll_cursor(run_id,step,receipt,pins_digest,phase,next_due,deadline) "
                "VALUES (?,?,?,?,'poll',?,?)", (rid, name, receipt, self._pins(run, step), now, now+WINDOW_SECONDS))
            cx.execute("INSERT INTO legacy_video_poll_acceptance VALUES (?,?,?,?,?,?)",
                       (rid, name, receipt, encoded, digest, capture_error))
            self.store.event(cx, rid, name, "Provider accepted the request; original response retained")
        return self.get(rid, name, receipt)

    def pending_initial(self, row):
        if row["initial_observed"]:
            return False, None
        with self.store.tx(False) as cx:
            saved = cx.execute("SELECT * FROM legacy_video_poll_acceptance WHERE run_id=? AND step=? AND receipt=?",
                               self.key(row)).fetchone()
        if saved is None:
            return False, None  # Accepted historical rows predate response capture.
        raw = saved["observation_json"]
        if saved["capture_error"] or not isinstance(raw, str) or len(raw) > MAX_OBSERVATION_BYTES:
            raise ProviderError("The initial provider response could not be retained. Its original receipt and exposure were kept; reconcile this operation before continuing.")
        if not raw.isascii() or hashlib.sha256(raw.encode("ascii")).hexdigest() != saved["observation_sha"]:
            raise ProviderError("The saved initial provider response changed. Restore the original evidence before continuing.")
        try:
            return True, json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            raise ProviderError("The saved initial provider response is invalid. Its receipt and exposure were retained.") from None

    def finish_initial(self, row):
        with self.store.tx() as cx:
            cx.execute("UPDATE legacy_video_poll_cursor SET initial_observed=1 WHERE run_id=? AND step=? AND receipt=?",
                       self.key(row))

    def get(self, rid, name, receipt):
        with self.store.tx(False) as cx:
            row = cx.execute("SELECT * FROM legacy_video_poll_cursor WHERE run_id=? AND step=? AND receipt=?", (rid, name, receipt)).fetchone()
        if row is None:
            raise Conflict("The saved provider recovery cursor is unavailable.")
        return dict(row)

    @staticmethod
    def key(row):
        return row["run_id"], row["step"], row["receipt"]

    def before_read(self, row, operation, *, prepare=None):
        now = self.now()
        column, maximum = _COLUMNS[operation], READ_LIMITS[operation]
        exhausted = False
        with self.store.tx() as cx:
            current = cx.execute("SELECT * FROM legacy_video_poll_cursor WHERE run_id=? AND step=? AND receipt=?", self.key(row)).fetchone()
            if current is None or (current["phase"] != operation and not (operation == "download" and current["phase"] == "adapter")):
                raise Conflict("The provider recovery phase changed.")
            if current["exhausted"] or now >= current["deadline"] or current[column] >= maximum:
                cx.execute("UPDATE legacy_video_poll_cursor SET exhausted=1,last_error='READ_WINDOW_EXHAUSTED' "
                    "WHERE run_id=? AND step=? AND receipt=?", self.key(row))
                exhausted = True
            elif now < current["next_due"]:
                raise StageDeferred(progressed=False)
            else:
                # Only local IO preparation belongs here: no provider reads or
                # Store transactions. Failed storage must not consume an
                # authorized read; expiry/caps take priority over that retry.
                if prepare is not None:
                    prepare()
                now = self.now()
                if now >= current["deadline"]:
                    cx.execute("UPDATE legacy_video_poll_cursor SET exhausted=1,last_error='READ_WINDOW_EXHAUSTED' "
                        "WHERE run_id=? AND step=? AND receipt=?", self.key(row))
                    exhausted = True
                else:
                    delay = min(60.0, self.poll_delay * 2**min(current[column], 4))
                    cx.execute(f"UPDATE legacy_video_poll_cursor SET {column}={column}+1,total_reads=total_reads+1,next_due=?,last_error=NULL "
                        "WHERE run_id=? AND step=? AND receipt=?", (now+delay, *self.key(row)))
        if exhausted:
            raise ProviderError("The original operation reached its bounded read window. Resume authorizes another bounded check; no replacement is purchased.")

    def update(self, row, *, phase=None, locator=None, result=None, immediate=False, error=None):
        if locator is not None and row["locator"] is not None and locator != row["locator"]:
            raise ProviderError("The provider changed its saved media identity. The original receipt and exposure were retained.")
        encoded = None if result is None else json.dumps(result, allow_nan=False, separators=(",", ":"))
        if encoded is not None and len(encoded.encode()) > 65536:
            raise ProviderError("The saved provider result exceeds the recovery contract.")
        with self.store.tx() as cx:
            cx.execute("UPDATE legacy_video_poll_cursor SET phase=coalesce(?,phase),locator=coalesce(locator,?),"
                "result_json=coalesce(?,result_json),next_due=CASE WHEN ? THEN ? ELSE next_due END,last_error=? "
                "WHERE run_id=? AND step=? AND receipt=?",
                (phase, locator, encoded, int(immediate), self.now(), error, *self.key(row)))
        return self.get(*self.key(row))

    def retry(self, row, retry_after=0):
        delay = min(60, max(0, retry_after)) if type(retry_after) is int else 0
        with self.store.tx() as cx:
            cx.execute("UPDATE legacy_video_poll_cursor SET next_due=max(next_due,?),last_error='TRANSIENT_READ' "
                "WHERE run_id=? AND step=? AND receipt=?", (self.now()+delay, *self.key(row)))

    def initial_delay(self, row):
        with self.store.tx() as cx:
            cx.execute("UPDATE legacy_video_poll_cursor SET next_due=? WHERE run_id=? AND step=? AND receipt=?",
                       (self.now()+self.poll_delay, *self.key(row)))

    def save_inline(self, row, directory, raw):
        if not isinstance(raw, bytes) or not 16 <= len(raw) <= 32_000_000:
            raise ProviderError("The accepted inline media exceeds the saved recovery contract.")
        digest = hashlib.sha256(raw).hexdigest()
        if row["inline_sha"] is not None and row["inline_sha"] != digest:
            raise ProviderError("The provider changed the accepted media bytes. Recovery kept the original receipt.")
        name = "provider-result-" + hashlib.sha256(json.dumps(self.key(row)).encode()).hexdigest() + ".mp4"
        with self.store.tx() as cx:
            cx.execute("UPDATE legacy_video_poll_cursor SET phase='inline_pending',inline_name=?,inline_sha=?,inline_size=?,next_due=? "
                "WHERE run_id=? AND step=? AND receipt=?", (name, digest, len(raw), self.now(), *self.key(row)))
        media.atomic(directory/name, lambda path: path.write_bytes(raw))
        return self.update(row, phase="inline", immediate=True)

    def inline_path(self, row, directory):
        name = row["inline_name"]
        if not isinstance(name, str) or not re.fullmatch(r"provider-result-[a-f0-9]{64}\.mp4", name):
            raise ProviderError("The saved accepted media identity is invalid.")
        path = directory/name
        if not path.exists() and row["phase"] == "inline_pending":
            self.update(row, phase="poll", immediate=True)
            raise StageDeferred()
        if path.is_symlink() or not path.is_file() or path.stat().st_size != row["inline_size"]:
            raise ArtifactStorageError(row["step"])
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(65536), b""):
                digest.update(block)
        if digest.hexdigest() != row["inline_sha"]:
            raise ArtifactStorageError(row["step"])
        return path
