"""Safe diagnostics and local probes for Supervisor-owned artifact recovery.

No new retry scheduler, money transition, receipt, key or provider read is
created here. The bounded v1 marker uses existing run/step diagnostics; the
supervisor's persisted workspace backoff owns automatic retries.
"""
import os
from pathlib import Path
import tempfile

from . import media

MARKER_STAGE = "artifact-recovery.v1"
WAITING_MESSAGE = ("Local artifact storage is unavailable. Existing requests and spending "
                   "are retained; the worker will retry after storage repair.")
RECOVERED_MESSAGE = "The saved artifact is available again; recovery kept the original requests."


class ArtifactStorageError(OSError):
    """A local artifact can be restored without buying another provider result."""
    def __init__(self, step=None):
        super().__init__(WAITING_MESSAGE)
        self.step = step


def record_failure(store, rid, step=None):
    """Retain a safe diagnostic without changing any paid or artifact identity."""
    with store.tx() as cx:
        row = cx.execute("SELECT state,public_error FROM runs WHERE id=?", (rid,)).fetchone()
        if row is None or row["state"] not in ("queued", "running"):
            return
        if step is not None:
            cx.execute("UPDATE steps SET reason=? WHERE run_id=? AND name=?",
                       (WAITING_MESSAGE, rid, step))
        if row["public_error"] != WAITING_MESSAGE:
            cx.execute("UPDATE runs SET public_error=?,updated=unixepoch() WHERE id=?",
                       (WAITING_MESSAGE, rid))
            store.event(cx, rid, MARKER_STAGE, WAITING_MESSAGE)


def recovered(store, rid, step=None):
    """Called only after the affected stage or the whole run actually succeeds.

    A completed step transition may already have cleared its diagnostic. Other
    marked steps still keep the run deferred. Unscoped preparation/timing IO
    faults wait until the whole run completes. An unrelated run or idle tick
    cannot acknowledge this marker.
    """
    with store.tx() as cx:
        if step is not None:
            cx.execute("UPDATE steps SET reason=NULL WHERE run_id=? AND name=? AND reason=?",
                       (rid, step, WAITING_MESSAGE))
        if cx.execute("SELECT 1 FROM steps WHERE run_id=? AND reason=? LIMIT 1",
                      (rid, WAITING_MESSAGE)).fetchone():
            return
        changed = cx.execute("UPDATE runs SET public_error=NULL,updated=unixepoch() "
                             "WHERE id=? AND state IN ('queued','running') AND public_error=?",
                             (rid, WAITING_MESSAGE)).rowcount
        if changed:
            store.event(cx, rid, MARKER_STAGE, RECOVERED_MESSAGE)


def pending(store):
    """Explicit run holds supersede automatic workspace recovery."""
    with store.tx(False, timeout=0.1) as cx:
        return cx.execute("SELECT 1 FROM runs WHERE state IN ('queued','running') "
                          "AND public_error=? LIMIT 1", (WAITING_MESSAGE,)).fetchone() is not None


def probe_destination(directory):
    """Exercise real local write/fsync/rename and the destination directory.

    This tiny probe does not reserve space for the eventual media or provide a
    hard deadline for a stalled filesystem syscall. It prevents another GET
    while a known destination continues to reject ordinary local writes.
    """
    with tempfile.TemporaryDirectory(prefix=".artifact-check-", dir=directory) as work:
        media.atomic(Path(work)/"probe", lambda path: path.write_bytes(b"artifact-storage-check-v1"))
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
