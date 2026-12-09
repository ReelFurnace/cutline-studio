"""Offline pipe protocol proof only. NOT a managed host or startup entrypoint."""
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import select
import sys
import time
from types import ModuleType
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
CANDIDATE = "5968acb6cbbb0ecc172c5e46d9ff98fc4dba398a"
DEPENDENCIES = {
    "cutline/reader_authority.py": "ee8df5e865e5ddb6ee09141467358246b8d08d1f2347f78d5d658c125d5994fc",
    "tools/v3_lifecycle_handshake_fixture.py": "8e2673930cae34dead04dbea91bff241bf4544bb3d75704c2b8282cfd35c82c5",
    "cutline/lifecycle_services.py": "d5fa2db11c2976e5c205955a4f48b4cf28e289d3e09a3c5e249b1f83a0e44247",
    "tests/test_lifecycle_services.py": "8c7aa0d017e2b0c2faffec9a18b410fe4d5c251c5a034beca83af36292158a99",
}
# Original canonical path and SHA in DEPENDENCIES are unchanged. Only this
# historical test resolves that path to the byte-for-byte reviewed source.
_FACTORY = "cutline/lifecycle_services.py"
_BINDING = "tests/test_lifecycle_services.py"
_ARCHIVED_FACTORY = "tests/fixtures/paired_5968acb6/lifecycle_services.py.fixture"
CONTRACTS = frozenset(("cutline.execution.v1", "cutline.director-execution.v1"))
POLICY_ID = "fixture-authority-a-generation-3-v1-director-v1"


class ProtocolError(RuntimeError):
    pass


def _reviewed_bytes(name):
    path = ROOT / (_ARCHIVED_FACTORY if name == _FACTORY else name)
    if not path.is_file() or path.is_symlink():
        raise ProtocolError("Reviewed dependency unavailable: " + name)
    source = path.read_bytes()
    if hashlib.sha256(source).hexdigest() != DEPENDENCIES[name]:
        raise ProtocolError("Reviewed dependency mismatch: " + name)
    return path, source


def verify_dependencies():
    for name in DEPENDENCIES:
        _reviewed_bytes(name)


def _historical_bindings():
    """Load only reviewed bytes in the private, single-threaded pipe candidate.

    The old service factory uses normal relative imports for Store/Studio/etc.
    Those application services are deliberately still exercised. The original
    reference binding imports cutline.lifecycle_services by its public name;
    resolve it to this exact factory only while compiling that test module.
    Never install the archive into the application or leave it in sys.modules.
    """
    source_path, source = _reviewed_bytes(_FACTORY)
    binding_path, binding = _reviewed_bytes(_BINDING)
    factory = ModuleType("cutline._paired_factory_5968acb6")
    factory.__package__, factory.__file__ = "cutline", str(source_path)
    exec(compile(source, str(source_path), "exec"), factory.__dict__)
    reference = ModuleType("_paired_reference_5968acb6")
    reference.__package__, reference.__file__ = "", str(binding_path)
    public_name = "cutline.lifecycle_services"
    missing = object()
    previous = sys.modules.get(public_name, missing)
    sys.modules[public_name] = factory
    try:
        exec(compile(binding, str(binding_path), "exec"), reference.__dict__)
    finally:
        if previous is missing:
            del sys.modules[public_name]
        else:
            sys.modules[public_name] = previous
    return factory.create_isolated_fixture_lifecycle, reference.FixtureBinding


def policy():
    return {"expected_identity": "a" * 32, "minimum_generation": 3,
            "minimum_contracts": CONTRACTS, "supported_contracts": CONTRACTS,
            "expected_owner": os.getuid()}


def lock_stamps(root):
    from tools.v3_lifecycle_handshake_fixture import open_lock, identity
    stamps = {}
    for name in ("outer.lock", "owner.lock", "release.lock"):
        fd = open_lock(root / name)
        try:
            stamps[name] = list(identity(os.fstat(fd)))
        finally:
            os.close(fd)
    return stamps


def exclusive_blocked(path):
    from tools.v3_lifecycle_handshake_fixture import open_lock
    fd = open_lock(path)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False
    finally:
        os.close(fd)


def validate_ticket(ticket, root, *, now=None):
    now = time.monotonic() if now is None else now
    keys = {"schema", "session", "attempt", "candidate", "policy", "root", "locks", "authority", "issued", "expires"}
    if type(ticket) is not dict or set(ticket) != keys:
        raise ProtocolError("Invalid ticket shape")
    if (ticket["schema"] != "cutline.paired-fixture.v1" or ticket["candidate"] != CANDIDATE
            or ticket["policy"] != POLICY_ID or ticket["root"] != str(root)):
        raise ProtocolError("Ticket identity mismatch")
    if any(type(ticket[k]) is not str or not re.fullmatch(r"[a-f0-9]{32}", ticket[k]) for k in ("session", "attempt")):
        raise ProtocolError("Invalid invocation identity")
    if any(type(ticket[k]) not in (int, float) or not math.isfinite(ticket[k]) for k in ("issued", "expires")):
        raise ProtocolError("Invalid ticket time")
    if not ticket["issued"] <= now < ticket["expires"] <= ticket["issued"] + 30:
        raise ProtocolError("Expired or future ticket")
    expected = ticket["authority"]
    if (type(expected) is not dict or set(expected) != {"id", "generation", "digest"}
            or expected["id"] != "a" * 32 or type(expected["generation"]) is not int
            or expected["generation"] != 3 or type(expected["digest"]) is not str
            or not re.fullmatch(r"[a-f0-9]{64}", expected["digest"])):
        raise ProtocolError("Invalid bound authority")
    stamps = ticket["locks"]
    if (type(stamps) is not dict or set(stamps) != {"outer.lock", "owner.lock", "release.lock"}
            or any(type(v) is not list or len(v) != 5 or any(type(n) is not int for n in v)
                   for v in stamps.values()) or stamps != lock_stamps(root)):
        raise ProtocolError("Protocol lock identity changed")
    if not exclusive_blocked(root / "outer.lock"):
        raise ProtocolError("Outer host ownership absent")


def validate_ack(ack, ticket, pid, root):
    validate_ticket(ticket, root)
    if (type(ack) is not dict or set(ack) != {"phase", "ticket", "pid", "counts"}
            or ack["phase"] != "control-ready" or ack["ticket"] != ticket
            or type(ack["pid"]) is not int or ack["pid"] != pid
            or type(ack["counts"]) is not dict or ack["counts"] != {"store": 0, "sqlite": 0, "recovery": 0}
            or any(type(value) is not int for value in ack["counts"].values())):
        raise ProtocolError("Control acknowledgement mismatch")


def read_message(stream, timeout=5):
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 <= timeout <= 5:
        raise ProtocolError("Invalid bounded read timeout")
    deadline = time.monotonic() + timeout
    raw = bytearray()
    # Do not use TextIO.readline after select: a partial line can otherwise
    # block forever despite the initial readiness timeout. Read no bytes ahead.
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([stream], [], [], remaining)[0]:
            raise ProtocolError("Bounded pipe deadline exceeded")
        chunk = os.read(stream.fileno(), 1)
        if not chunk:
            if raw:
                raise ProtocolError("Incomplete message at EOF")
            return None
        raw.extend(chunk)
        if len(raw) > 16384:
            raise ProtocolError("Oversized message")
        if chunk == b"\n":
            break
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ProtocolError("Duplicate message key")
            value[key] = item
        return value
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(ProtocolError("Invalid numeric constant")))


def send(stream, message):
    stream.write(json.dumps(message, separators=(",", ":")) + "\n")
    stream.flush()


def candidate(root, cleanup_fault=False):
    verify_dependencies()
    from tools.v3_lifecycle_handshake_fixture import fixture_root
    from cutline.reader_authority import inspect_authority
    create_isolated_fixture_lifecycle, FixtureBinding = _historical_bindings()
    from cutline import db
    from cutline.v3.store import V3Store
    import sqlite3
    root = fixture_root(root)
    if root.parent != ROOT or not root.name.startswith("paired-readiness-"):
        raise ProtocolError("Disposable candidate root required")
    counts = {"store": 0, "sqlite": 0, "recovery": 0}
    factory = None
    control_token = None
    saved_exit = None
    ticket = None
    real_store, real_connect, real_recovery = db.Store, sqlite3.connect, V3Store.recover_interrupted
    def observed_store(*args, **kwargs):
        if not exclusive_blocked(root / "outer.lock") or not exclusive_blocked(root / "release.lock"):
            raise ProtocolError("Store escaped host ownership or startup SH")
        if factory.binding.status()["active_leases"] != 1:
            raise ProtocolError("Missing startup lease")
        counts["store"] += 1
        return real_store(*args, **kwargs)
    def observed_sqlite(*args, **kwargs):
        counts["sqlite"] += 1
        return real_connect(*args, **kwargs)
    def observed_recovery(*args, **kwargs):
        counts["recovery"] += 1
        return real_recovery(*args, **kwargs)
    def emit(phase, **extra):
        send(sys.stdout, {"phase": phase, "ticket": ticket, "pid": os.getpid(), "counts": dict(counts), **extra})
    with patch.object(db, "Store", observed_store), patch.object(sqlite3, "connect", observed_sqlite), \
         patch.object(V3Store, "recover_interrupted", observed_recovery):
        try:
            ticket = read_message(sys.stdin)
            validate_ticket(ticket, root)
            class PairedBinding(FixtureBinding):
                def poll_startup(self, callback):
                    def checked():
                        control_token.assert_current()  # Inside the inherited actual startup SH.
                        callback()
                    return super().poll_startup(checked)
            factory = create_isolated_fixture_lifecycle(root, PairedBinding(root, policy()))
            factory.begin_control()
            control_token = inspect_authority(root / "authority", **policy())
            control_token.assert_current()
            if ({"id": control_token.authority_id, "generation": control_token.generation,
                 "digest": control_token.document_sha256} != ticket["authority"]
                    or control_token.required_contracts != CONTRACTS):
                raise ProtocolError("Control policy differs from host-bound authority")
            emit("control-ready")
            while True:
                command = read_message(sys.stdin)
                if command is None:  # Host death/EOF is never a START grant.
                    factory.quiesce(); return
                if type(command) is not dict or set(command) != {"op", "ticket"} or command["ticket"] != ticket:
                    raise ProtocolError("Command session mismatch")
                if command["op"] == "status":
                    emit("status", readiness=factory.readiness(), outer_held=exclusive_blocked(root / "outer.lock")); continue
                if command["op"] == "start":
                    validate_ticket(ticket, root)
                    if not factory.poll_services():
                        emit("waiting"); continue  # Never auto-poll when EX disappears.
                    if cleanup_fault:
                        context = factory._worker_fence
                        saved_exit = context.__exit__
                        def fail_cleanup(*args):
                            raise ProtocolError("Injected fixture cleanup failure")
                        context.__exit__ = fail_cleanup
                    emit("data-ready", readiness=factory.readiness(), outer_held=exclusive_blocked(root / "outer.lock"))
                    continue
                if command["op"] in ("cancel", "stop", "repair-stop"):
                    if command["op"] == "repair-stop" and saved_exit is not None:
                        factory._worker_fence.__exit__ = saved_exit
                        saved_exit = None
                    try:
                        if not factory.quiesce():
                            raise ProtocolError("Drain incomplete")
                    except Exception:
                        emit("cleanup-failed", owner_retained=factory.binding.status()["owner"])
                        continue
                    emit("stopped"); return
                raise ProtocolError("Unknown command")
        except Exception as error:
            cleaned = factory is None
            if factory is not None:
                try:
                    cleaned = factory.quiesce()
                except Exception:
                    cleaned = False
            emit("error", code=type(error).__name__, cleaned=cleaned)
            if not cleaned:
                raise


if __name__ == "__main__":
    def deny(event, args):
        if event.startswith("socket.") or event in ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn"):
            raise ProtocolError("Candidate network/descendant execution denied")
    sys.addaudithook(deny)
    if len(sys.argv) not in (2, 3) or (len(sys.argv) == 3 and sys.argv[2] != "--fault-cleanup"):
        raise ProtocolError("Fixture root required")
    candidate(sys.argv[1], cleanup_fault=len(sys.argv) == 3 and sys.argv[2] == "--fault-cleanup")
