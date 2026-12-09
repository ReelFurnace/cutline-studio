"""Synthetic #146/#76 lifecycle/release-lock protocol, NOT runtime wiring.

Only disposable roots bearing the exact fixture marker are accepted. No server,
host mount, image capability, Gunicorn configuration or provider is installed.
Cooperating host writes MUST use the same stable release-lock inode. Root/admin
bypass, automatic fencing of historical images and financial restore authority
are explicitly outside this model.
"""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import stat
import threading
import time

from cutline.reader_authority import inspect_authority

MARKER = b"cutline.lifecycle.fixture.v1\n"


class FixtureProtocolError(RuntimeError):
    pass


class GateBusy(FixtureProtocolError):
    pass


class OwnerBusy(FixtureProtocolError):
    pass


def fixture_root(root):
    root = Path(root).absolute()
    if root.resolve() != root or (root / "FIXTURE_ONLY").read_bytes() != MARKER:
        raise FixtureProtocolError("Only isolated marked fixture roots are supported")
    return root


def identity(info):
    return info.st_dev, info.st_ino, info.st_uid, stat.S_IMODE(info.st_mode), info.st_nlink


def open_lock(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o022 or info.st_nlink != 1
                or identity(info) != identity(path.stat(follow_symlinks=False))):
            raise FixtureProtocolError("Fixture lock is not a stable private regular file")
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def host_exclusion(root):
    """Synthetic host lease. Never create or replace lock files here."""
    root = fixture_root(root)
    fd = open_lock(root / "release.lock")
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise GateBusy("A mutation lease is active") from None
        yield
    finally:
        os.close(fd)


class FixtureLifecycle:
    """One owner; nonblocking two-phase boot; leased callbacks; bounded drain.

    Inputs and callbacks are controlled by tests. A passing callback is NOT
    authorized to act on real data. This is not a public application factory.
    """
    def __init__(self, root, checker_policy):
        self.root = fixture_root(root)
        self.policy = dict(checker_policy)
        self._condition = threading.Condition()
        self._owner_fd = None
        self._active = 0
        self._token = None
        self.state = "new"
        self._identities = {}
        for name in ("owner.lock", "release.lock"):
            fd = open_lock(self.root / name)
            try:
                self._identities[name] = identity(os.fstat(fd))
            finally:
                os.close(fd)

    def status(self):
        with self._condition:
            return {"state": self.state, "owner": self._owner_fd is not None,
                    "control_ready": self._owner_fd is not None and self.state in ("waiting", "starting", "ready"),
                    "mutation_ready": self.state == "ready", "active_leases": self._active}

    def _unchanged(self, name, fd):
        wanted = self._identities[name]
        if (identity(os.fstat(fd)) != wanted
                or identity((self.root / name).stat(follow_symlinks=False)) != wanted):
            raise FixtureProtocolError("A protocol lock inode changed")

    def begin(self):
        with self._condition:
            if self.state != "new":
                raise FixtureProtocolError("Owner acquisition is single-use")
            fd = open_lock(self.root / "owner.lock")
            try:
                self._unchanged("owner.lock", fd)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                self.state = "failed"
                raise OwnerBusy("Another lifecycle owner is active") from None
            except BaseException:
                os.close(fd)
                self.state = "failed"
                raise
            self._owner_fd = fd
            self.state = "waiting"

    def _enter(self, expected):
        with self._condition:
            if self.state != expected or self._owner_fd is None:
                raise FixtureProtocolError("Lifecycle is not accepting this operation")
            fd = None
            try:
                self._unchanged("owner.lock", self._owner_fd)
                fd = open_lock(self.root / "release.lock")
                self._unchanged("release.lock", fd)
                try:
                    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise GateBusy("Host exclusion is active") from None
                self._unchanged("release.lock", fd)
            except BaseException as error:
                if fd is not None:
                    os.close(fd)
                if not isinstance(error, GateBusy):
                    self.state = "failed"
                raise
            self._active += 1
            if expected == "waiting":
                self.state = "starting"
            return fd

    def _leave(self, fd):
        os.close(fd)
        with self._condition:
            self._active -= 1
            self._condition.notify_all()

    def _failed(self):
        with self._condition:
            if self.state != "draining":
                self.state = "failed"

    def poll_startup(self, open_store):
        """No waiting behind host EX. control-ready is NOT database readiness."""
        try:
            fd = self._enter("waiting")
        except GateBusy:
            return False
        try:
            token = inspect_authority(self.root / "authority", **self.policy)
            token.assert_current()
            open_store()
            with self._condition:
                self._token = token
                if self.state == "starting":
                    self.state = "ready"
                return self.state == "ready"
        except BaseException:
            self._failed()
            raise
        finally:
            self._leave(fd)

    def mutate(self, callback):
        fd = self._enter("ready")
        try:
            self._token.assert_current()
            return callback()
        except BaseException:
            self._failed()
            raise
        finally:
            self._leave(fd)

    def quiesce(self, timeout=0):
        """Stop admission first. Timeout NEVER unlocks a still-active owner."""
        if type(timeout) not in (int, float) or not 0 <= timeout <= 5:
            raise FixtureProtocolError("Use a bounded fixture drain timeout")
        with self._condition:
            if self.state == "stopped":
                return True
            self.state = "draining"
            deadline = time.monotonic() + timeout
            while self._active:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            if self._owner_fd is not None:
                os.close(self._owner_fd)
                self._owner_fd = None
            self.state = "stopped"
            return True
