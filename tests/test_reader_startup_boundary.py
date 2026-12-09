"""Pre-Store integration fixtures, NOT an installed runtime/startup fence.

The test-only shim below calls the real checker before real server.main. Current
server.main stays unchanged. Positive execution stops immediately after the real
disposable Store constructor, before Studio/threads/listening/recovery.
Two counterexample tests deliberately establish the remaining integration gaps.
"""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline import reader_authority as authority
from cutline import server
from cutline.db import Store
from cutline.v3.store import V3Store

BASE = Path(__file__).resolve().parents[1]
EXECUTION = "cutline.execution.v1"
LINEAGE = "cutline.director-execution.v1"


def _fixture_startup(policy):
    """Call-order prototype only; no lease is held across the returned snapshot.

    Configuration is supplied by this trusted fixture, never inferred from the
    authority file or environment. Do not import this into application startup.
    """
    if type(policy) is not dict or set(policy) != {"directory", "checker_policy"}:
        raise authority.ReaderAuthorityUnavailable("STARTUP_POLICY_MISSING")
    token = authority.inspect_authority(policy["directory"], **policy["checker_policy"])
    token.assert_current()
    server.main()


class BoundaryReached(Exception):
    pass


class ReaderStartupBoundaryTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="reader-startup-fixture-", dir=BASE)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.authority_dir = self.root / "authority"
        self.authority_dir.mkdir(mode=0o700)
        self.authority_file = self.authority_dir / authority.FILENAME
        self.document = {"schema_version": authority.SCHEMA, "authority_id": "a" * 32,
                         "generation": 3, "required_contracts": [EXECUTION, LINEAGE]}
        self.policy = {"directory": self.authority_dir, "checker_policy": {
            "expected_identity": "a" * 32, "minimum_generation": 3,
            "minimum_contracts": frozenset((EXECUTION, LINEAGE)),
            "supported_contracts": frozenset((EXECUTION, LINEAGE)),
            # Explicit fixture ownership only; no managed option is added.
            "expected_owner": os.getuid()}}
        self.write()
        self.data = self.root / "data"
        self.legacy = Store(self.data)
        self.enterContext(patch.dict(os.environ, {
            "CUTLINE_ENABLE_LIVE": "0", "CUTLINE_PUBLIC_LIVE": "0",
            "CUTLINE_ENABLE_TOPIC_SUGGESTIONS": "0",
            "CUTLINE_REQUIRE_EXISTING_DATA": "1"}, clear=True))
        self.enterContext(patch.object(sys, "argv", ["cutline.server", "--data", str(self.data)]))
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("No fixture network")))
        prior_umask = os.umask(0o077)
        self.addCleanup(os.umask, prior_umask)

    def write(self):
        self.authority_file.write_text(json.dumps(self.document))
        self.authority_file.chmod(0o600)

    def snapshot(self):
        return {str(p.relative_to(self.root)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.root.rglob("*") if p.is_file()}

    def refuse(self, policy, code=None):
        before = self.snapshot()
        with ExitStack() as stack:
            traps = [stack.enter_context(patch.object(module, name,
                        side_effect=AssertionError("Startup crossed refused authority boundary")))
                     for module, name in ((server, "Store"), (server, "Studio"),
                        (server, "Supervisor"), (server, "make_server"),
                        (sqlite3, "connect"), (V3Store, "recover_interrupted"),
                        (subprocess, "Popen"), (os, "mkdir"))]
            with self.assertRaises(authority.ReaderAuthorityUnavailable) as error:
                _fixture_startup(policy)
            if code is not None:
                self.assertEqual(error.exception.code, code)
            self.assertNotIn(str(self.root), str(error.exception))
            for trap in traps:
                trap.assert_not_called()
        self.assertEqual(before, self.snapshot())

    def test_missing_configuration_refuses_even_with_environment_hints(self):
        with patch.dict(os.environ, {"CUTLINE_READER_AUTHORITY": str(self.authority_dir),
                                    "CUTLINE_EXPECTED_OWNER": str(os.getuid())}):
            for value in (None, {}, {"directory": self.authority_dir}):
                with self.subTest(value=value):
                    self.refuse(value, "STARTUP_POLICY_MISSING")

    def test_missing_authority_directory_or_file_is_not_created(self):
        self.refuse({**self.policy, "directory": self.root / "absent"}, "AUTHORITY_UNAVAILABLE")
        self.assertFalse((self.root / "absent").exists())
        self.authority_file.unlink()
        self.refuse(self.policy, "AUTHORITY_UNAVAILABLE")
        self.assertFalse(self.authority_file.exists())

    def test_incompatible_v2_refuses_before_store_sqlite_or_recovery(self):
        self.document["required_contracts"] = ["cutline.execution.v2"]
        self.write()
        self.refuse(self.policy, "CONTRACT_UNSUPPORTED")

    def test_missing_lineage_capability_refuses_before_store(self):
        policy = {**self.policy, "checker_policy": {**self.policy["checker_policy"],
                  "minimum_contracts": frozenset((EXECUTION,)),
                  "supported_contracts": frozenset((EXECUTION,))}}
        self.refuse(policy, "CONTRACT_UNSUPPORTED")

    def test_weakened_generation_or_foreign_identity_refuses(self):
        for change, code in (({"generation": 2}, "AUTHORITY_WEAKENED"),
                             ({"authority_id": "b" * 32}, "IDENTITY_MISMATCH")):
            with self.subTest(change=change):
                original = dict(self.document)
                self.document.update(change)
                self.write()
                self.refuse(self.policy, code)
                self.document = original

    def test_bad_configuration_does_not_create_even_an_absent_data_directory(self):
        missing = self.root / "absent-data"
        with patch.object(sys, "argv", ["cutline.server", "--data", str(missing)]):
            self.refuse(None, "STARTUP_POLICY_MISSING")
        self.assertFalse(missing.exists())

    def test_compatible_v1_reaches_real_existing_store_before_any_lifecycle_start(self):
        # An actual idle V1 execution, not just an empty SQLite file.
        from cutline.v3.execution import TrustedScope, compile_execution
        from cutline.v3.registry import offline_profiles
        scope = TrustedScope("owner", "default")
        graph = V3Store(self.legacy, scope)
        draft = (BASE / "tests/fixtures/v3_manifest/2_shots.json").read_text()
        revision = compile_execution(draft, capabilities=offline_profiles(), scope=scope).revision
        run_id = graph.create(revision, request_id="idle-predecessor-fixture")
        with graph.tx() as cx:
            cx.execute("UPDATE v3_runs SET state='cancelled' WHERE id=?", (run_id,))
        before = self.snapshot()
        events = []
        real_inspect = authority.inspect_authority
        def inspect(*args, **kwargs):
            events.append("check")
            return real_inspect(*args, **kwargs)
        def open_store(*args, **kwargs):
            events.append("Store")
            self.assertEqual(events, ["check", "check", "Store"])
            self.assertTrue(kwargs["require_existing"])
            return Store(*args, **kwargs)
        with patch.object(authority, "inspect_authority", side_effect=inspect), \
             patch.object(server, "Store", side_effect=open_store) as opened, \
             patch.object(server, "Studio", side_effect=BoundaryReached) as studio, \
             patch.object(server, "Supervisor") as supervisor, \
             patch.object(server, "make_server") as serving, \
             patch.object(V3Store, "recover_interrupted") as recovery:
            with self.assertRaises(BoundaryReached):
                _fixture_startup(self.policy)
            opened.assert_called_once()
            studio.assert_called_once()
            supervisor.assert_not_called()
            serving.assert_not_called()
            recovery.assert_not_called()
        self.assertEqual(before, self.snapshot())

    def test_current_unwrapped_entrypoint_still_has_no_authority_check(self):
        # Explicit blocker evidence: the product entry point has NOT been fixed
        # merely because the test-only shim establishes the desired call order.
        with patch.object(authority, "inspect_authority") as checker, \
             patch.object(server, "Store", side_effect=BoundaryReached) as opened, \
             patch.object(sqlite3, "connect") as connected:
            with self.assertRaises(BoundaryReached):
                server.main()
            opened.assert_called_once()
            checker.assert_not_called()
            connected.assert_not_called()

    def test_post_snapshot_change_can_still_reach_store_without_a_lifecycle_lease(self):
        # Deterministic TOCTOU counterexample, NOT a race-freedom pass.
        # Replace authority immediately after the final snapshot check. The
        # actual Store is trapped so no data mutation is allowed in this test.
        original_assert = authority.ReaderAuthority.assert_current
        snapshots = []
        def checked_then_changed(token):
            original_assert(token)
            snapshots.append(token)
            self.document["generation"] += 1
            self.write()
        before = self.legacy.db.read_bytes()
        with patch.object(authority.ReaderAuthority, "assert_current", checked_then_changed), \
             patch.object(server, "Store", side_effect=BoundaryReached) as opened, \
             patch.object(sqlite3, "connect") as connected:
            with self.assertRaises(BoundaryReached):
                _fixture_startup(self.policy)
            opened.assert_called_once()
            connected.assert_not_called()
        with self.assertRaises(authority.ReaderAuthorityUnavailable) as changed:
            snapshots[0].assert_current()
        self.assertEqual(changed.exception.code, "AUTHORITY_CHANGED")
        self.assertEqual(before, self.legacy.db.read_bytes())


if __name__ == "__main__":
    unittest.main()
