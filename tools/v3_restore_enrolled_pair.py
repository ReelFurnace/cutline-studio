"""Verify #76's deny-only rollback procedure inside the synthetic restore run.

The current release helper and native entry inspect the same enrolled volume.
Old source trees are resolved locally, never executed against restored data.
There is deliberately no CLI for selecting an arbitrary host or data path.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
from unittest.mock import patch

from cutline.restore_gate import HOLD
from tools.v3_candidate_evidence import source_identity
from tools.v3_restore_inventory import (check_enrollment, digest, inventory, read_database,
                                        read_json, require, restore_exclusion, verify_restore_evidence)
from tools.v3_restore_reader_pair import HELPER, PAIRS, ROOT, _sources


# -I, -B, a clean environment and the exact reviewed checkout. Let the
# module's real parser and default entry run; a side effect is a failure,
# never a substitute for the application's specific refusal.
_NATIVE = r"""
import json, os, runpy, sys, threading
from pathlib import Path
source, data = Path.cwd(), Path(sys.argv[1])
if not (data / "FIXTURE_ONLY.json").is_file() or not (data / ".cutline-restore-v1").is_file():
    raise AssertionError("Only the enrolled disposable fixture is allowed")
sys.path.insert(0, str(source))
sys.argv = ["cutline.server", "--host", "0.0.0.0", "--data", str(data)]
events = {"main": 0, "store": 0, "sqlite": 0, "socket": 0, "threads": 0, "children": 0}

def deny(kind):
    events[kind] += 1
    raise AssertionError("Disallowed native side effect")

def audit(event, args):
    if event.startswith("socket."):
        deny("socket")
    if event.startswith("sqlite3.connect"):
        deny("sqlite")
    if event in ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn"):
        deny("children")

def profile(frame, event, arg):
    if event != "call":
        return
    code = frame.f_code
    if code.co_name == "main" and code.co_filename == str(source / "cutline/server.py"):
        events["main"] += 1
    if code.co_name == "__init__" and code.co_filename == str(source / "cutline/db.py"):
        deny("store")
    if code is threading.Thread.start.__code__:
        deny("threads")

sys.addaudithook(audit)
sys.setprofile(profile)
try:
    runpy.run_module("cutline.server", run_name="__main__")
finally:
    sys.setprofile(None)
    print(json.dumps(events))
"""


def _candidate(data, controls):
    # Keep all provider, account and authentication credentials out. This
    # listener password is a public fixture so argument parsing reaches the
    # normal restore decision rather than a missing-password branch.
    env = {"PATH": os.defpath, "LANG": "C.UTF-8", "CUTLINE_ENABLE_LIVE": "0",
           "CUTLINE_PUBLIC_LIVE": "0", "CUTLINE_ENABLE_TOPIC_SUGGESTIONS": "0",
           "CUTLINE_PUBLIC_SIGNUP": "0", "CUTLINE_REQUIRE_EXISTING_DATA": "1",
           "CUTLINE_OWNER_PASSWORD": "offline-only-disposable-fixture",
           "CUTLINE_ADMISSION_LOCK": str(controls / "admission.lock")}
    result = subprocess.run([sys.executable, "-I", "-B", "-c", _NATIVE, str(data)],
                            cwd=ROOT, env=env, text=True, capture_output=True, timeout=15)
    require(result.returncode == 2 and result.stderr.rstrip().endswith("error: " + HOLD),
            "EXPECTED_NATIVE_RESTORE_DIAGNOSTIC_MISSING")
    events = json.loads(result.stdout)
    require(events == {"main": 1, "store": 0, "sqlite": 0, "socket": 0, "threads": 0, "children": 0},
            "NATIVE_RESTORE_SIDE_EFFECT")
    return {"exit": result.returncode, "diagnostic": HOLD, **events}


def _deny(helper, commit, tree, components):
    # The argument is a hash of the actual extracted source fixture, NOT
    # an OCI digest claim. Any image lookup, pull, mount, start, override
    # write or child process invalidates this early denial witness.
    source = digest({"commit": commit, "tree": tree, "components": components})
    uid = os.geteuid()

    def fixture_owned(path):
        stat = path.lstat()
        require(path in (helper.BASE, helper.CONFIG) and path.resolve() == path and stat.st_uid == uid
                and not stat.st_mode & 0o022, "DISPOSABLE_CONTROLS_REQUIRED")
        return path

    refusal = AssertionError("RESTORE_MUST_NOT_REACH_HOST")
    with patch.object(helper.os, "geteuid", return_value=0), patch.object(helper, "protected", fixture_owned), \
         patch.object(helper, "invoke", side_effect=refusal) as command, \
         patch.object(helper, "write_production_file", side_effect=refusal) as write, \
         patch.object(subprocess, "Popen", side_effect=refusal) as spawn:
        try:
            helper.deploy(commit, "sha256:" + source, "fixture", "not-a-token")
        except helper.RestoreHeld as error:
            require(str(error) == helper.RESTORE_HELD, "UNEXPECTED_RESTORE_DIAGNOSTIC")
        else:
            raise AssertionError("RESTORED_READER_ADMITTED")
        require(command.call_count == write.call_count == spawn.call_count == 0, "RESTORE_HOST_ACTION")
    return {"commit": commit, "tree": tree, "source_fixture_sha256": source, "diagnostic": helper.RESTORE_HELD,
            "host_commands": 0, "override_writes": 0, "image_spawns": 0}


def _classes(data, fixture, observed):
    ids = fixture.ids
    with read_database(data / "studio.sqlite3") as cx:
        for key, name, state, receipt in (
                ("legacy_completed", "export", "done", None),
                ("legacy_partial", "shot 1", "done", None),
                ("legacy_pending", "script", "ready", None),
                ("legacy_accepted", "shot 1", "accepted", "fixture-accepted-earlier"),
                ("legacy_post", "shot 1", "accepted", "fixture-legacy-original"),
                ("legacy_uncertain", "shot 1", "uncertain", None)):
            row = cx.execute("SELECT s.state,s.request_id,r.provider_key_version,r.state FROM steps s "
                             "JOIN runs r ON r.id=s.run_id WHERE s.run_id=? AND s.name=?", (ids[key], name)).fetchone()
            require(row and tuple(row) == (state, receipt, None if key == "legacy_completed" else fixture.key_pin,
                                           "review" if key == "legacy_completed" else "hold"),
                    "LEGACY_RESTORE_CLASS_MISSING")
        require(cx.execute("SELECT key_version FROM cutline_provider_settings WHERE singleton=1").fetchone()[0]
                != fixture.key_pin, "CURRENT_KEY_NOT_ROTATED")
        require([tuple(r) for r in cx.execute(
            "SELECT phase,receipt,dispatch_count FROM v3_provider_attempts ORDER BY phase")] ==
            [("accepted", "fixture-v3-original", 1), ("uncertain", None, 1)], "V3_CUSTODY_MISSING")
    with read_database(data / "members" / fixture.member_id / "studio.sqlite3") as cx:
        require(cx.execute("SELECT count(*) FROM v3_events WHERE run_id=? AND kind='poll_claim'",
                           (ids["v3_cohort"],)).fetchone()[0] == 1, "MEMBER_POLL_MISSING")
    require(len(observed["databases"]) == 3 and
            {row["run_id"] for row in observed["exports"]} ==
            {ids["legacy_completed"], ids["v3_export"], ids["v3_timing_child"]}, "EXPORTS_MISSING")


def paired_refusal(restored, controls, fixture, checkpoint, expected_tail, identity):
    """Only run after verified receipt replay and before the first fixture poll."""
    data = restored / "data"
    require(read_json(data / "FIXTURE_ONLY.json")["synthetic"] is True, "DISPOSABLE_VOLUME_REQUIRED")
    require(source_identity(identity["commit"]) == identity, "CANDIDATE_CHANGED")
    helper = types.ModuleType("enrolled_release_helper")
    path = ROOT / HELPER
    exec(compile(path.read_bytes(), str(path), "exec"), helper.__dict__)
    helper.CONFIG, helper.BASE = controls, controls.parent
    records = []
    with restore_exclusion(controls) as lease:
        def checked():
            verify_restore_evidence(restored, checkpoint, fixture.contract)
            check_enrollment(controls, data, checkpoint, lease)
            marker = read_json(restored / "reconciled.json")
            require(marker["dispatch_held"] is True and marker["checkpoint_sha256"] == checkpoint
                    and marker["tail_sha256"] == expected_tail, "RECONCILIATION_REQUIRED")
            return inventory(data, fixture.contract)

        before = checked()
        _classes(data, fixture, before)
        with tempfile.TemporaryDirectory(prefix="cutline-denied-sources-") as directory:
            for commit, tree in PAIRS.items():
                reader = Path(directory) / commit
                _sources(commit, reader)
                files = {p.relative_to(reader).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                         for p in reader.rglob("*") if p.is_file()}
                records.append(_deny(helper, commit, tree, files))
                require(checked() == before, "READER_CHANGED_RESTORED_HISTORY")
        records.append(_deny(helper, identity["commit"], identity["tree"], identity["components"]))
        require(checked() == before, "CANDIDATE_HELPER_CHANGED_HISTORY")
        native = _candidate(data, controls)
        after = checked()
        require(after == before, "CANDIDATE_CHANGED_RESTORED_HISTORY")
    require(source_identity(identity["commit"]) == identity, "CANDIDATE_CHANGED")
    return {"qualification": "disposable_enrolled_deny_only", "readers": records, "native": native,
            "checkpoint_sha256": checkpoint, "tail_sha256": expected_tail,
            "before_sha256": digest(before), "after_sha256": digest(after),
            "scope": "both historical readers and current candidate through current helper; current native alone",
            "host_qualified": False, "dispatch_held": True}
