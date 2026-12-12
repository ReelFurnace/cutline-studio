"""Reproduce both release-helper refusals AND the unfenced native entry.

Only synthetic stores, pinned source objects and the archived no-listener
probe are used. A successful reproduction is a NEGATIVE lifecycle finding.
No application, host command, mutable branch name or data path is accepted.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cutline.db import Store
from cutline.workspaces import Workspaces
from cutline.v3.director_execution import DirectorExecution
from cutline.v3.execution import TrustedScope
from cutline.v3.store import V3Store
from tools.v3_candidate_evidence import git, source_identity
from tools.v3_restore_inventory import require
from tools.v3_restore_rehearsal import Fixture, offline_environment

PAIRS = {
    "5d3c52e183c189cbfc09de1c701fde852c1c7bf9": "e32ce5c168176c9639d63461fa98c4651b41e4ea",
    "0bbfdb900802ff4ccefbaf0d9ea5f25b879d37f7": "9498863fe55638aef519eed9e19bc919841b652e",
}
HELPER = "deploy/node404/deploy-cutline"
PROBE = "tests/test_native_current_lifecycle_boundary.py"


def _sources(commit, dest):
    # A full checkout is required. Do not substitute local files or fetch
    # anything when a pinned object is absent on a shallow runner.
    require(commit in PAIRS and git(ROOT, "--no-replace-objects", "rev-parse", commit + "^{tree}").decode().strip()
            == PAIRS[commit], "UNAVAILABLE_PINNED_READER")
    records = git(ROOT, "--no-replace-objects", "ls-tree", "-rz", commit, "--", "cutline", HELPER, PROBE, "Dockerfile")
    for entry in records.split(b"\0"):
        if not entry:
            continue
        metadata, name = entry.decode().split("\t", 1)
        mode, kind, oid = metadata.split()
        target = dest / name
        require(mode in ("100644", "100755") and kind == "blob" and target.resolve() == target
                and target.is_relative_to(dest), "UNSUPPORTED_SOURCE")
        raw = git(ROOT, "--no-replace-objects", "cat-file", "blob", oid)
        require(hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest() == oid, "SOURCE_OBJECT_MISMATCH")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as handle:
            handle.write(raw)
    require(b'CMD ["python","-m","cutline.server"' in (dest / "Dockerfile").read_bytes(),
            "NATIVE_CMD_CHANGED")


def _idle(helper, folder, expected):
    try:
        helper.assert_idle(folder, require_contract=True)
    except RuntimeError as exc:
        require(str(exc) == expected, "UNEXPECTED_QUEUE_HOLD")
        return str(exc)
    require(expected is None, "UNEXPECTED_QUEUE_RELEASE")
    return "idle"


def _native(source, root, mode):
    env = {"PATH": os.defpath, "LANG": "C.UTF-8", "CUTLINE_ENABLE_LIVE": "0",
           "CUTLINE_PUBLIC_LIVE": "0", "CUTLINE_ENABLE_TOPIC_SUGGESTIONS": "0",
           "CUTLINE_PUBLIC_SIGNUP": "0", "CUTLINE_REQUIRE_EXISTING_DATA": "1",
           "CUTLINE_ADMISSION_LOCK": str(root / "admission.lock"),
           "CUTLINE_READER_AUTHORITY": str(root / "authority")}
    result = subprocess.run([sys.executable, "-I", "-B", str(source / PROBE), "--probe", mode, str(root)],
                            cwd=source, env=env, capture_output=True, text=True, timeout=20, check=True)
    return json.loads(result.stdout)


def _pair(source, fixture):
    helper = types.ModuleType("fixture_helper")
    path = source / HELPER
    exec(compile(path.read_bytes(), str(path), "exec"), helper.__dict__)
    root = source / "native-boundary-restore"
    root.mkdir(mode=0o700)
    (root / "FIXTURE_ONLY").write_bytes(b"cutline.native-boundary.disposable.v1\n")
    (root / "admission.lock").touch(mode=0o600)
    (root / "authority").mkdir()
    (root / "authority" / "reader-floor.json").write_text(json.dumps({
        "schema_version": "cutline.reader-authority.v1", "authority_id": "a" * 32,
        "generation": 9, "required_contracts": ["cutline.execution.v2"]}))
    shutil.copytree(fixture.root, root / "data")
    member = root / "data" / fixture.member.root.relative_to(fixture.root)
    child = root / "data" / fixture.child.root.relative_to(fixture.root)
    with patch.object(helper, "invoke", side_effect=AssertionError("NO_HOST_COMMAND")), \
         patch.object(helper, "write_production_file", side_effect=AssertionError("NO_HOST_MUTATION")):
        idle = _idle(helper, child, None)
        receipt = _idle(helper, member, "A V3 provider receipt or unknown purchase is unresolved; replacement is held.")
        # Create the real lineage schema on the previously idle control, not a
        # guessed future table. Its hold is NOT evidence of receipt coverage.
        catalog = Workspaces(Store(root / "data", require_existing=True, allow_legacy_key=False))
        DirectorExecution(V3Store(catalog.store(fixture.child.workspace_id), TrustedScope("owner", fixture.child.workspace_id)))
        lineage = _idle(helper, child, "Unknown V3 schema; compatible forward repair is required.")
        with helper.exclusive_admission(root / "admission.lock"):
            shared = _native(source, root, "shared")
            native = _native(source, root, "native")
        released = _native(source, root, "shared")
    require(shared["admission_results"] == [False] and shared["sqlite_connections"] == 0
            and released["admission_results"] == [True], "ADMISSION_CONTROL_CHANGED")
    require(native["network_attempts"] == native["authority_reads"] == 0
            and native["sqlite_connections"] > 0 and native["sql_writes"] > 0
            and native["admission_results"] == [False] and native["listener_boundary"],
            "REVIEW_NATIVE_ENTRY_AGAIN")
    return {"control": idle, "receipt": receipt, "lineage": lineage, "native": native,
            "pre_store_refusal": False, "worker_started": False, "host_deployed": False}


def probe_pair():
    with tempfile.TemporaryDirectory(prefix="cutline-readers-") as tmp, offline_environment() as sockets:
        fixture = Fixture(Path(tmp) / "source", actual_media=False, include_scheduler=True)
        results = {}
        for commit, tree in PAIRS.items():
            source = Path(tmp) / commit
            _sources(commit, source)
            results[commit] = {"tree": tree, **_pair(source, fixture)}
        require(sockets.call_count == 0, "NETWORK_FORBIDDEN")
        return {"readers": results, "qualification": "native_entry_gap_reproduced", "release_qualified": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-commit", required=True)
    identity = source_identity(parser.parse_args().expected_commit)
    print(json.dumps({"harness_commit": identity["commit"], "harness_tree": identity["tree"], **probe_pair()},
                     sort_keys=True))
