"""Disposable, source-pinned #76 rehearsal; never accepts a data or server path.

This is an offline source admission policy, not a Docker launch or privileged
service. See v3_restore_reader_pair for the direct unwrapped negative witness.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.execution import TrustedScope
from cutline.v3.store import V3Store
from cutline.worker_supervisor import Supervisor
from tools.v3_candidate_evidence import source_identity
from tools.v3_restore_inventory import (RecoveryError, digest, inventory, read_database, read_json, require,
                                        save_new, seal_contract)
from tools.v3_restore_launch_gate import fixture_resources
from tools.v3_restore_reader_pair import HELPER, PAIRS, _sources
from tools.v3_restore_rehearsal import PASSWORD, offline_environment

PREVIOUS, REVIEWED = PAIRS


def _digests(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}

# Executed in an isolated child with a fixed disposable layout. The app,
# Supervisor, threads, worker fence, worker factory, WSGI and SQLite are real.
# Only the network listener is replaced. This is not container readiness.
_CHILD = r"""
from contextlib import redirect_stdout
import hashlib, io, json, os, sys, threading, time
from unittest.mock import patch
from pathlib import Path

def fail(condition):
    if not condition:
        raise RuntimeError("CONTROLLED_NATIVE_REFUSAL")

source = Path.cwd()
root = source.parent
controls, data = root / "controls", root / "data"
fail(root.name.startswith("controlled-native-") and (root / "FIXTURE_ONLY").read_bytes() == b"disposable")
def audit(event, args):
    if event.startswith("socket.") or event in ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn"):
        raise AssertionError("NO_NETWORK_OR_DESCENDANTS")
sys.addaudithook(audit)
permit = json.loads(sys.stdin.read())
def identity(path):
    entry = path.lstat()
    fail(path.resolve() == path)
    return [entry.st_dev, entry.st_ino]
def check():
    fail(permit["commit"] == source.name and permit["resources"] == {
        "volume": identity(data), "controls": identity(controls), "lock": identity(controls/"admission.lock")})
    fail(permit["release"] == identity(controls / "release.lock"))
    fail(not os.path.lexists(root/"RESTORE_HOLD.json") and not os.path.lexists(data/"RESTORE_HOLD.json"))
check()
fail(all(not p.is_symlink() for p in source.rglob("*")))
fail(permit["source"] == {str(p.relative_to(source)): hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in source.rglob("*") if p.is_file()})
sys.path.insert(0, str(source))
from cutline import server
fail(Path(server.__file__).resolve() == source / "cutline/server.py")
class LocalWSGI:
    def __init__(self, host, port, app, **kwargs):
        self.app = app
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def serve_forever(self):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            check()
            status = []
            response = json.loads(b"".join(self.app({"PATH_INFO":"/healthz", "REQUEST_METHOD":"GET"},
                lambda value, headers: status.append(value))))
            with self.app.store.tx(False) as cx:
                recovered = cx.execute("SELECT count(*) FROM worker_health_events WHERE account='owner' "
                                       "AND workspace='default' AND event='recovered' AND code='HEALTHY'").fetchone()[0]
            if recovered == 1 and status == ["200 OK"] and response == {
                    "status": "ok", "worker": "ready", "deferred_workspaces": 0}:
                fail(self.app.worker.is_alive() and self.app.supervisor.fatal_reason is None)
                fail((None, "default") in self.app.supervisor.workers)
                result.update(health=response, recovered_events=recovered)
                raise KeyboardInterrupt
            time.sleep(.02)
        raise RuntimeError("NO_HEALTHY_DURABLE_CYCLE")
result = {}
check()
with server.admission_lock(str(controls / "admission.lock")) as granted:
    fail(granted)
    with patch.object(server, "make_server", LocalWSGI), patch.object(sys, "argv", ["cutline.server","--data",str(data)]), redirect_stdout(io.StringIO()):
        server.main()
for thread in threading.enumerate():
    if thread is not threading.current_thread():
        thread.join(3)
        fail(not thread.is_alive())
check()
print(json.dumps(result))
"""


def _approved_source(root, helper, contract, expected, commit):
    controls, data = root / "controls", root / "data"
    with helper.exclusive_admission(controls / "admission.lock"):
        policy = read_json(controls / "policy.json")
        require(digest(policy) == expected and policy["commit"] == commit == REVIEWED
                and policy["tree"] == PAIRS[commit], "READER_VERSION_REFUSED_BEFORE_SPAWN")
        release = (controls / "release.lock").lstat()
        require(policy["resources"] == fixture_resources(data, controls)
                and policy["release"] == [release.st_dev, release.st_ino], "READER_RESOURCES_CHANGED")
        require(_digests(root / commit) == policy["source"], "READER_SOURCE_CHANGED")
        require(not any(os.path.lexists(base / "RESTORE_HOLD.json") for base in (root, data)), "RESTORE_HELD")
        helper.assert_idle(data, require_contract=True)
        require(digest(inventory(data, contract)) == policy["inventory"], "SAVED_HISTORY_CHANGED")
        return policy


def _controlled(root, helper, contract, expected, commit):
    controls = root / "controls"
    # Distinguish the release lease, held throughout the child, from the
    # temporary exclusive admission check. Supervisor.serve needs shared
    # admission for a real cycle. No other process has this private fixture.
    with helper.exclusive_admission(controls / "release.lock"):
        permit = _approved_source(root, helper, contract, expected, commit)
        env = {"PATH": os.defpath, "LANG": "C.UTF-8", "CUTLINE_ENABLE_LIVE": "0",
               "CUTLINE_PUBLIC_LIVE": "0", "CUTLINE_PUBLIC_SIGNUP": "0", "CUTLINE_V3_OFFLINE": "1",
               "CUTLINE_ENABLE_TOPIC_SUGGESTIONS": "0", "CUTLINE_REQUIRE_EXISTING_DATA": "1",
               "CUTLINE_ADMISSION_LOCK": str(controls / "admission.lock")}
        result = subprocess.run([sys.executable, "-I", "-B", "-c", _CHILD], cwd=root / commit,
                                text=True, input=json.dumps(permit), env=env,
                                capture_output=True, timeout=25, check=False)
        require(result.returncode == 0, "CONTROLLED_NATIVE_ENTRY_FAILED")
        report = json.loads(result.stdout)
        with read_database(root / "data" / "studio.sqlite3") as cx:
            require([tuple(r) for r in cx.execute("SELECT account,workspace,event,code FROM worker_health_events")]
                    == [("owner", "default", "recovered", "HEALTHY")]
                    and [tuple(r) for r in cx.execute("SELECT account,workspace,failures,retry_epoch,code "
                                                       "FROM worker_workspace_health")]
                    == [("owner", "default", 0, 0, "HEALTHY")],
                    "RECOVERY_NOT_DURABLE")
        return report


def controlled_native():
    with tempfile.TemporaryDirectory(prefix="controlled-native-") as directory, offline_environment() as sockets:
        root = Path(directory)
        (root / "FIXTURE_ONLY").write_bytes(b"disposable")
        controls = root / "controls"
        controls.mkdir(mode=0o700)
        for lock in ("admission.lock", "release.lock"):
            (controls / lock).touch(mode=0o600)
        for commit in PAIRS:
            _sources(commit, root / commit)
        helper = types.ModuleType("offline_reader_helper")
        path = root / REVIEWED / HELPER
        exec(compile(path.read_bytes(), str(path), "exec"), helper.__dict__)
        data = root / "data"
        store = Store(data, allow_legacy_key=False)
        studio = Studio(store, PASSWORD)
        V3Store(store, TrustedScope("owner", "default"))
        Supervisor(studio)
        studio.tenants.admission.bootstrap()
        with store.tx() as cx:
            cx.execute("INSERT INTO worker_workspace_health(account,workspace,failures,retry_epoch,code) "
                       "VALUES('owner','default',1,0,'DATABASE_UNAVAILABLE')")
            require(not cx.execute("SELECT 1 FROM worker_health_events").fetchone(), "DIRTY_HEALTH_HISTORY")
        contract = seal_contract(data)
        initial = digest(inventory(data, contract))
        release = (controls / "release.lock").lstat()
        policy = {"commit": REVIEWED, "tree": PAIRS[REVIEWED], "resources": fixture_resources(data, controls),
                  "release": [release.st_dev, release.st_ino], "source": _digests(root / REVIEWED),
                  "inventory": initial}
        save_new(controls / "policy.json", policy)
        from unittest.mock import patch
        with patch.object(subprocess, "run", side_effect=AssertionError("OLD_READER_SPAWNED")) as runner:
            try:
                _controlled(root, helper, contract, digest(policy), PREVIOUS)
            except RecoveryError as error:
                require(str(error) == "READER_VERSION_REFUSED_BEFORE_SPAWN", "UNEXPECTED_READER_REFUSAL")
            else:
                raise RecoveryError("UNSUPPORTED_READER_ADMITTED")
            require(runner.call_count == 0, "OLD_READER_SPAWNED")
        require(digest(inventory(data, contract)) == initial, "OLD_READER_MUTATED_DATA")
        report = _controlled(root, helper, contract, digest(policy), REVIEWED)
        require(sockets.call_count == 0, "NETWORK_FORBIDDEN")
        return {"old": PREVIOUS, "old_spawns": 0, "old_refusal": "READER_VERSION_REFUSED_BEFORE_SPAWN",
                "current": REVIEWED, "tree": PAIRS[REVIEWED], "reader": report,
                "qualification": "controlled_disposable_source_only", "host_qualified": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-commit", required=True)
    identity = source_identity(parser.parse_args().expected_commit)
    print(json.dumps({"harness_commit": identity["commit"], "harness_tree": identity["tree"], **controlled_native()},
                     sort_keys=True))
