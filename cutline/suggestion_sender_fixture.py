"""Fixture-only sender fencing. No authority is installed by normal Studio.

The trusted operator owns a separate synthetic authority root which must never
be included in/replaced by a ledger snapshot. Its private files are not a
proof against rollback by the same privileged OS principal. A missing,
changed, busy or ambiguous fence can never release a hold or permit sending.
"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat

from cutline.db import Conflict
from cutline.v3.costing import digest

_ATTEMPT = re.compile(r"suggestion:[0-9a-f]{32}\Z")


class FixtureSenderAuthority:
    def __init__(self, root, *, trusted_synthetic):
        if trusted_synthetic is not True:
            raise Conflict("No offline sender authority was provisioned.")
        self.root = Path(root).absolute()

    def _directory(self, ledger):
        info = self.root.lstat()
        account = getattr(ledger.store.account_budget, "root", ledger.store.root)
        data = Path(account).resolve()
        if (self.root != self.root.resolve() or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid() or info.st_mode & 0o077
                or self.root == data or self.root in data.parents or data in self.root.parents):
            raise Conflict("The independent fixture sender directory is unavailable.")
        return os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

    @staticmethod
    def _identity(ledger, row):
        st = ledger.store.db.lstat()
        if (not stat.S_ISREG(st.st_mode) or row["scope"] != ledger.scope
                or not row["provider_model"].startswith("fixture-")):
            raise Conflict("No synthetic ledger and sender key match.")
        immutable = tuple(row[x] for x in ("attempt_id", "scope", "run_id", "revision_id", "request_digest",
                                          "quote_digest", "credential_version", "provider_model",
                                          "authorized_cents", "run_cap_cents", "created"))
        return digest((st.st_dev, st.st_ino, immutable))

    @staticmethod
    def _write(fd, identity, stage):
        value = json.dumps({"identity": identity, "stage": stage}, separators=(",", ":")).encode("ascii")
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        if os.write(fd, value) != len(value):
            raise Conflict("The independent sender marker did not persist completely.")
        os.fsync(fd)

    @contextmanager
    def _lock(self, ledger, attempt, *, create):
        if type(attempt) is not str or not _ATTEMPT.fullmatch(attempt):
            raise Conflict("Invalid synthetic attempt identifier.")
        directory = self._directory(ledger)
        fd = None
        try:
            flags = os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT | os.O_EXCL if create else 0)
            fd = os.open(attempt, flags, 0o600, dir_fd=directory)
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1):
                raise Conflict("The independent sender fence is not private.")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not os.path.samestat(info, os.stat(attempt, dir_fd=directory, follow_symlinks=False)):
                raise Conflict("The original sender fence moved.")
            yield fd, directory
        except (OSError, ValueError) as exc:
            raise Conflict("Original synthetic sender ownership is unavailable or still active.") from exc
        finally:
            if fd is not None:
                os.close(fd)
            os.close(directory)

    @contextmanager
    def sending(self, ledger, attempt):
        with self._lock(ledger, attempt, create=True) as (fd, directory):
            with ledger.store.tx(False) as cx:
                row = ledger._row(cx, attempt)
                if row["state"] != "prepared":
                    raise Conflict("The original attempt no longer permits a send.")
                identity = self._identity(ledger, row)
            self._write(fd, identity, "sender")
            os.fsync(directory)
            if not ledger.mark_dispatching(attempt):
                raise Conflict("The original suggestion did not receive a dispatch grant.")
            yield  # Per-attempt lock only, not account-wide admission lock.
            with ledger.store.tx(False) as cx:
                row = ledger._row(cx, attempt)
                if self._identity(ledger, row) != identity or row["state"] == "dispatching":
                    raise Conflict("The outcome remains held for independent verification.")
            self._write(fd, identity, "closed")

    def recover(self, ledger, attempt):
        """Record only an unknown outcome after verifying the original abandoned sender."""
        with self._lock(ledger, attempt, create=False) as (fd, _):
            raw = os.read(fd, 1025)
            if len(raw) > 1024:
                raise Conflict("The sender marker requires independent inspection.")
            try:
                marker = json.loads(raw)
            except (ValueError, UnicodeError):
                raise Conflict("The sender marker requires independent inspection.") from None
            with ledger.store._budget_guard(), ledger.store.tx() as cx:
                row = ledger._row(cx, attempt)
                identity = self._identity(ledger, row)
                if (type(marker) is not dict or set(marker) != {"identity", "stage"}
                        or marker["identity"] != identity or marker["stage"] not in ("sender", "recovered")):
                    raise Conflict("No exact original sender marker matches this ledger incarnation.")
                act = cx.execute("SELECT action FROM v3_spend_events WHERE attempt_id=? ORDER BY id DESC LIMIT 1",
                                 (attempt,)).fetchone()
                if row["state"] == "uncertain" and act and act[0] == "sender_interrupted":
                    return ledger._public(row)
                if (marker["stage"] != "sender" or row["state"] != "dispatching" or row["receipt_ref"] is not None
                        or row["disposition"] != "reserved" or row["ceiling"] != row["authorized_cents"]
                        or act is None or act[0] != "dispatch"):
                    raise Conflict("The original dispatch state changed. Do not infer its outcome.")
                cx.execute("UPDATE v3_spend_reservations SET state='uncertain',version=version+1,updated=unixepoch() "
                           "WHERE attempt_id=?", (attempt,))
                current = ledger._row(cx, attempt)
                ledger._event(cx, attempt, "sender_interrupted", "fixture-recovery",
                              "The fenced sender ended; provider outcome remains unknown.",
                              None, ledger._public(row), ledger._public(current))
                result = ledger._public(current)
            self._write(fd, identity, "recovered")
            return result
