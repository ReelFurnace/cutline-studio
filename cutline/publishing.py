"""Durable scheduling for the local publishing rehearsal; no network side effects."""
from datetime import datetime, timedelta, timezone
import re
import stat
import time
from types import MappingProxyType
from uuid import UUID, uuid4

from .db import Conflict
from .google_accounts import CHANNEL_ID

# A separate, explicitly authorized uploader may adopt this contract later. The
# existing read-only channel snapshot is not an upload grant. A future adapter
# must recover uncertain uploads before retrying. Never include publishAt;
# this scheduler does not perform an insert or a later public transition.
FUTURE_YOUTUBE_INSERT = MappingProxyType({
    "privacyStatus": "private",
    "notifySubscribers": False,
})

MAX_AHEAD = timedelta(days=365)
DEFAULT_LIST_LIMIT = 100
MAX_TICK_LIMIT = 100
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
RFC3339 = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
TABLES = (
    """CREATE TABLE IF NOT EXISTS publishing_schedules (
       id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
       run_id TEXT NOT NULL REFERENCES runs(id), channel_id TEXT,
       scheduled_at INTEGER NOT NULL, created_at INTEGER NOT NULL,
       state TEXT NOT NULL CHECK(state IN ('scheduled','simulated','cancelled','blocked')),
       finished_at INTEGER, reason TEXT,
       CHECK((state='scheduled')=(finished_at IS NULL)),
       CHECK((state='blocked')=(reason IS NOT NULL))
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS publishing_one_pending
       ON publishing_schedules(run_id) WHERE state='scheduled'""",
    """CREATE INDEX IF NOT EXISTS publishing_due
       ON publishing_schedules(scheduled_at,id) WHERE state='scheduled'""",
)


def _uuid(value, label):
    try:
        if isinstance(value, str) and str(UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise ValueError(f"Invalid {label}.")


def _micros(moment):
    offset = moment - EPOCH
    return (offset.days * 86400 + offset.seconds) * 1_000_000 + offset.microseconds


def _scheduled_micros(value):
    if isinstance(value, str) and RFC3339.fullmatch(value) and not value.endswith("-00:00"):
        try:
            return _micros(datetime.fromisoformat(value.replace("Z","+00:00")))
        except (ValueError, OverflowError):
            pass
    raise ValueError("Enter a valid publishing time with a timezone (RFC3339).")


def _present(row):
    item = dict(row)
    item.pop("request_id")
    for key in ("scheduled_at", "created_at", "finished_at"):
        timestamp = item[key]
        if timestamp is not None:
            item[key] = (EPOCH + timedelta(microseconds=timestamp)).isoformat().replace("+00:00","Z")
    return {"mode":"dry_run", **item}


class Publishing:
    def __init__(self, store, *, clock=time.time):
        self.store, self.clock = store, clock
        with store.tx() as cx:
            for sql in TABLES:
                cx.execute(sql)

    def _now(self):
        return int(self.clock() * 1_000_000)

    def _export_error(self, cx, run_id):
        approved = cx.execute(
            "SELECT 1 FROM runs WHERE id=? AND state='approved'", (run_id,)
        ).fetchone()
        if not approved:
            return "Only an approved Short can be scheduled."
        exported = cx.execute(
            "SELECT 1 FROM steps WHERE run_id=? AND name='export' AND state='done' AND artifact='video.mp4'",
            (run_id,),
        ).fetchone()
        folder = self.store.root / run_id
        try:
            file = (folder / "video.mp4").lstat() if exported and not folder.is_symlink() else None
            if file and stat.S_ISREG(file.st_mode) and file.st_size > 0:
                return None
        except OSError:
            pass
        return "The approved MP4 is not available. Check the saved export before scheduling again."

    def create(self, run_id, scheduled_at, request_id, channel_id=None, *, connected_channel_ids=()):
        run_id = _uuid(run_id,"run identifier")
        request_id = _uuid(request_id,"submission identifier")
        due = _scheduled_micros(scheduled_at)
        if channel_id is not None and (not isinstance(channel_id,str) or not CHANNEL_ID.fullmatch(channel_id)):
            raise ValueError("Choose a valid YouTube channel.")
        with self.store.tx() as cx:
            previous = cx.execute(
                "SELECT * FROM publishing_schedules WHERE request_id=?", (request_id,)
            ).fetchone()
            if previous:
                saved = (previous["run_id"],previous["scheduled_at"],previous["channel_id"])
                if saved != (run_id,due,channel_id):
                    raise Conflict("That submission identifier was used for a different schedule.")
                return _present(previous)
            now = self._now()
            if not 0 < due-now <= MAX_AHEAD.days*86400*1_000_000:
                raise ValueError("Choose a future publishing time within the next 365 days.")
            if channel_id is not None and not any(channel_id == saved_id for saved_id in connected_channel_ids):
                raise Conflict("Choose a connected YouTube channel, or rehearse without a channel.")
            if error := self._export_error(cx,run_id):
                raise Conflict(error)
            if cx.execute("SELECT 1 FROM publishing_schedules WHERE run_id=? AND state='scheduled'", (run_id,)).fetchone():
                raise Conflict("This Short already has a pending rehearsal. Cancel it before scheduling another.")
            schedule_id = str(uuid4())
            cx.execute(
                "INSERT INTO publishing_schedules(id,request_id,run_id,channel_id,scheduled_at,created_at,state)"
                " VALUES (?,?,?,?,?,?,'scheduled')", (schedule_id,request_id,run_id,channel_id,due,now),
            )
            self.store.event(cx,run_id,"publish","Publishing rehearsal scheduled; no upload will be sent")
            return _present(cx.execute("SELECT * FROM publishing_schedules WHERE id=?", (schedule_id,)).fetchone())

    def list(self, *, run_id=None):
        query = "SELECT * FROM publishing_schedules"
        args = ()
        if run_id is not None:
            query += " WHERE run_id=?"
            args = (_uuid(run_id,"run identifier"),)
        with self.store.tx(False) as cx:
            # Keep pending work visible ahead of historical records.
            return [_present(row) for row in cx.execute(
                query + " ORDER BY (state='scheduled') DESC,created_at DESC,rowid DESC LIMIT ?",
                (*args,DEFAULT_LIST_LIMIT),
            )]

    def cancel(self, schedule_id):
        schedule_id = _uuid(schedule_id,"schedule identifier")
        with self.store.tx() as cx:
            row = cx.execute("SELECT * FROM publishing_schedules WHERE id=?", (schedule_id,)).fetchone()
            if not row:
                raise Conflict("This publishing schedule does not exist.")
            if row["state"] == "cancelled":
                return _present(row)
            if row["state"] != "scheduled":
                raise Conflict("Only a pending rehearsal can be cancelled.")
            cx.execute(
                "UPDATE publishing_schedules SET state='cancelled',finished_at=? WHERE id=?",
                (self._now(),schedule_id),
            )
            self.store.event(cx,row["run_id"],"publish","Publishing rehearsal cancelled")
            return _present(cx.execute("SELECT * FROM publishing_schedules WHERE id=?", (schedule_id,)).fetchone())

    def tick(self, *, limit=50):
        if type(limit) is not int or not 1 <= limit <= MAX_TICK_LIMIT:
            raise ValueError("Invalid publishing batch size.")
        with self.store.tx() as cx:
            now = self._now()
            due = cx.execute(
                "SELECT id,run_id FROM publishing_schedules WHERE state='scheduled' AND scheduled_at<=?"
                " ORDER BY scheduled_at,id LIMIT ?", (now,limit),
            ).fetchall()
            results = []
            for item in due:
                error = self._export_error(cx,item["run_id"])
                state = "blocked" if error else "simulated"
                cx.execute(
                    "UPDATE publishing_schedules SET state=?,finished_at=?,reason=? WHERE id=?",
                    (state,now,error,item["id"]),
                )
                message = error or "Publishing rehearsal completed; nothing was uploaded"
                self.store.event(cx,item["run_id"],"publish",message)
                results.append(_present(cx.execute(
                    "SELECT * FROM publishing_schedules WHERE id=?", (item["id"],)
                ).fetchone()))
            return results
