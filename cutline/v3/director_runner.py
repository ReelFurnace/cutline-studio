"""Private Linux operator API. No CLI, registered worker, live transport or issuer.

The trusted, single-threaded operator starts empty. Only its bounded child
opens the workspace and the local receipt vault. Callers must pin the instance
outside snapshots; discovering an identity is NEVER permission to run.
"""
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import fcntl
from hashlib import sha256
import os
from pathlib import Path
import re
import resource
import signal
import stat
import sys
import time
from typing import Callable

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .costing import canonical, digest
from .director_attempt import DirectorApproval, DirectorAttempt, RetainedReceipt
from .director_journal import DirectorJournal
from .provider_adapters import INTERACTIONS, TransportRequest


def _require(ok):
    if not ok:
        raise ValueError("Director operator refused.")


def _private(st, *, directory=False):
    _require(st.st_uid == os.geteuid() and
             (stat.S_ISDIR(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o700 if directory else
              stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o600 and st.st_nlink == 1))
    return (st.st_dev, st.st_ino)


def _read(directory, name, limit):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        _private(st)
        _require(0 < st.st_size <= limit)
        data = f.read(limit + 1)
        _require(len(data) == st.st_size)
        return data


def _publish(directory, name, data):
    # Any interrupted staging record burns the slot. Never replace or
    # complete it with a subsequent response.
    pending = name + ".pending"
    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    with os.fdopen(fd, "wb") as f:
        _private(os.fstat(fd))
        f.write(data)
        f.flush()
        os.fsync(fd)
    os.link(pending, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
    os.unlink(pending, dir_fd=directory)
    os.fsync(directory)


def instance_digest(workspace, controls):
    """Inventory for **separate trusted enrollment**, not an inline default."""
    _require(workspace == workspace.resolve(strict=True) and controls == controls.resolve(strict=True)
             and not workspace.is_relative_to(controls) and not controls.is_relative_to(workspace))
    db = (workspace / "studio.sqlite3").lstat()
    _require(stat.S_ISREG(db.st_mode) and db.st_nlink == 1 and db.st_uid == os.geteuid())
    directory = os.open(controls, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        epoch_id = _private((controls / "epoch").lstat())
        generation = _read(directory, "epoch", 64)
    finally:
        os.close(directory)
    _require(re.fullmatch(b"[a-f0-9]{64}", generation))
    for path in (workspace, workspace.parent, controls):
        _require(not os.path.lexists(path / "RESTORE_HOLD.json"))
    return digest({"volume": _private(workspace.lstat(), directory=True), "db": (db.st_dev, db.st_ino),
                   "account_lock": _private((workspace / "account-budget.lock").lstat()),
                   "controls": _private(controls.lstat(), directory=True), "epoch": epoch_id,
                   "generation": generation.decode("ascii"), "lock": _private((controls / "admission.lock").lstat())})


@dataclass(frozen=True)
class LaunchPin:
    workspace: Path
    controls: Path
    instance_sha256: str
    approval_sha256: str
    nonce_sha256: str
    request_sha256: str

    def binding(self):
        values = (self.instance_sha256, self.approval_sha256, self.nonce_sha256, self.request_sha256)
        _require(all(type(v) is str and re.fullmatch("[a-f0-9]{64}", v) for v in values))
        return canonical(["cutline.director.launch.v1", *values]).encode("ascii")


@dataclass(frozen=True, repr=False)
class PrivateInputs:
    """Trusted child-only dependencies, never populated from a request or CLI."""
    journal: DirectorJournal
    job: str
    request: TransportRequest
    approval: DirectorApproval
    current_approval: Callable
    receipt_key: bytes  # independent local vault, never the provider pin
    verify_effect: Callable  # trusted, non-networking, only literal True accepts


@contextmanager
def _lease(pin, recovering):
    _require(type(pin) is LaunchPin)
    binding = pin.binding()
    _require(instance_digest(pin.workspace, pin.controls) == pin.instance_sha256)
    directory = os.open(pin.controls, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        lock = os.open("admission.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            # A dedicated restore/instance lease, not the account lock or a DB transaction.
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            def check():
                _require(_private(os.fstat(directory), directory=True) == _private(pin.controls.lstat(), directory=True)
                         and _private(os.fstat(lock)) == _private((pin.controls / "admission.lock").lstat())
                         and instance_digest(pin.workspace, pin.controls) == pin.instance_sha256)

            check()
            slots = ("nonce-" + pin.nonce_sha256, "request-" + pin.request_sha256)
            if not recovering:
                for name in (*slots, "effect-" + pin.nonce_sha256):
                    for suffix in ("", ".pending"):
                        try:
                            os.stat(name + suffix, dir_fd=directory, follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        raise ValueError("Previous launch or effect present.")
                for name in slots:
                    _publish(directory, name, binding)

            def validate():
                check()
                for name in slots:
                    _require(_read(directory, name, len(binding)) == binding)

            validate()
            yield directory, lock, validate
        finally:
            os.close(lock)
    finally:
        os.close(directory)


def _operate(pin, directory, check, load, transport):
    # No model, credential or endpoint selected by the supervisor. Reconstruct
    # the exact authorized attempt from the existing scoped journal.
    check()
    data = load()
    _require(type(data) is PrivateInputs and data.journal.store.legacy.root == pin.workspace
             and data.approval.fingerprint == pin.approval_sha256
             and data.approval.nonce_sha256 == pin.nonce_sha256
             and data.approval.quote.request_digest == pin.request_sha256
             and type(data.receipt_key) is bytes and len(data.receipt_key) == 32
             and callable(data.verify_effect))
    store = data.journal.store.legacy
    _require(store.workspace_catalog.root is store and store.account_budget.root == pin.workspace
             and store.workspace_id == "default" and not store.allow_legacy_key)
    cipher = AESGCM(data.receipt_key)
    name = "effect-" + pin.nonce_sha256
    aad = pin.binding() + b"\nhttp-200-json"
    request = data.request

    def current(cx):
        check()
        if transport is None:
            return None
        decision = data.current_approval(cx)
        check()
        return decision

    def attest():
        check()
        try:
            packet = _read(directory, name, 12 + request.maximum_bytes + 16)
        except FileNotFoundError:
            return None
        body = cipher.decrypt(packet[:12], packet[12:], aad)
        _require(body and data.verify_effect(body) is True)
        check()
        return RetainedReceipt(auth.attempt_id, pin.request_sha256, pin.approval_sha256,
                               sha256(body).hexdigest())

    auth = DirectorAttempt(data.journal, data.job, request, data.approval,
                           current_approval=current, retained_receipt=attest)
    check()
    if transport is None:
        # Never call an opener or resolve a provider pin during recovery.
        state = auth.ledger.inspect(auth.attempt_id)["state"]
        if state == "prepared":
            # Pre-claim death: persist invalidation when still possible.
            auth._issue(auth.scope, pin.request_sha256, "create")
            return False
        _require(state in {"dispatching", "accepted", "uncertain"})
    else:
        response = auth.exchange(request, transport=transport())
        if response.status == 200 and response.final_url == INTERACTIONS and response.body:
            check()
            iv = os.urandom(12)
            _publish(directory, name, iv + cipher.encrypt(iv, response.body, aad))
    # Atomic record() admits only the exact retained effect and never frees
    # exposure. A missing receipt is uncertain, not free or safe to retry.
    outcome = auth.record()
    check()
    return outcome["state"] == "accepted"


def _deny_network(event, args):
    if event.startswith("socket.") or event in {
            "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.fork", "os.forkpty"}:
        raise PermissionError("Local Director operator only.")


def _child(parent, deadline, pin, lease, load, transport):
    directory, lock, validate = lease
    # Close the parent-death race before opening any private resources.
    _require(ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) == 0 and os.getppid() == parent)
    os.setsid()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    fd = os.open(os.devnull, os.O_RDWR)
    for std in range(3):
        os.dup2(fd, std)
    for n in map(int, os.listdir("/proc/self/fd")):
        if n > 2 and n not in {directory, lock}:
            try:
                os.close(n)
            except OSError:
                pass  # /proc/self/fd enumeration itself
    sys.addaudithook(_deny_network)

    def check():
        validate()
        _require(os.getppid() == parent and time.monotonic_ns() < deadline)

    return _operate(pin, directory, check, load, transport)


_RETAINED = 61  # ordinary premature exit(0) cannot report a retained effect


def _wait(pid, deadline):
    reaped = False
    try:
        while time.monotonic_ns() < deadline:
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                reaped = True
                return "retained" if os.waitstatus_to_exitcode(status) == _RETAINED else "held"
            time.sleep(0.005)
        return "deadline"
    finally:
        if not reaped:
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:  # pre-setsid
                os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)


def _run(pin, load, transport, limit):
    try:
        _require(sys.platform == "linux" and sys.flags.isolated and sys.flags.no_site
                 and sys.flags.dont_write_bytecode and len(sys.argv) == 1
                 and dict(os.environ) in ({}, {"LC_CTYPE": "C.UTF-8"})
                 and len(os.listdir("/proc/self/task")) == 1
                 and signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL
                 and callable(load) and type(limit) is int and 1 <= limit <= 60)
        parent = os.getpid()
        deadline = time.monotonic_ns() + limit * 1_000_000_000
        with _lease(pin, transport is None) as lease:
            _require(time.monotonic_ns() < deadline)
            pid = os.fork()
            if pid == 0:
                try:
                    result = _child(parent, deadline, pin, lease, load, transport)
                    os._exit(_RETAINED if result else 1)
                finally:
                    os._exit(1)
            return _wait(pid, deadline)
    except Exception:
        return "refused"


def run_once(pin, *, load, transport, limit):
    """Claim a single external launch of an already prepared Director attempt."""
    if not callable(transport):
        return "refused"
    return _run(pin, load, transport, limit)


def recover_only(pin, *, load, limit):
    """Inspect/record retained evidence in a fresh child. No send capability."""
    return _run(pin, load, None, limit)
