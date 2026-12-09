"""Synthetic read-only checker evidence, not startup/host mutation qualification."""

from contextlib import ExitStack
import dataclasses
import inspect
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline import reader_authority as authority


BASE = Path(__file__).resolve().parents[1]
EXECUTION = "cutline.execution.v1"
LINEAGE = "cutline.director-execution.v1"


class ReaderAuthorityTests(unittest.TestCase):
    def setUp(self):
        # Avoid /tmp ancestry assumptions: fixtures live in the authorized test
        # checkout and are removed afterward, not in a live data/authority root.
        temporary = TemporaryDirectory(prefix="reader-authority-fixture-", dir=BASE)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / "authority"
        self.directory.mkdir(mode=0o700)
        self.path = self.directory / authority.FILENAME
        self.document = {"schema_version": authority.SCHEMA, "authority_id": "a" * 32,
                         "generation": 3, "required_contracts": [EXECUTION, LINEAGE]}
        self.policy = {"expected_identity": "a" * 32, "expected_owner": os.getuid(),
                       "supported_contracts": frozenset((EXECUTION, LINEAGE, "cutline.timeline.v1")),
                       "minimum_contracts": frozenset((EXECUTION,)), "minimum_generation": 2}
        self.write()

    def write(self, value=None):
        self.path.write_text(json.dumps(self.document if value is None else value))
        self.path.chmod(0o600)

    def read(self, **changes):
        return authority.inspect_authority(self.directory, **{**self.policy, **changes})

    def rejected(self, code=None, **changes):
        with self.assertRaises(authority.ReaderAuthorityUnavailable) as result:
            self.read(**changes)
        if code:
            self.assertEqual(result.exception.code, code)
        self.assertNotIn(str(self.root), str(result.exception))

    def test_valid_snapshot_is_immutable_and_can_be_rechecked(self):
        token = self.read()
        self.assertEqual(token.authority_id, "a" * 32)
        self.assertEqual(token.generation, 3)
        self.assertEqual(token.required_contracts, frozenset((EXECUTION, LINEAGE)))
        self.assertEqual(len(token.document_sha256), 64)
        token.assert_current()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            token.generation = 4

    def test_managed_owner_default_is_root_and_not_environment_derived(self):
        signature = inspect.signature(authority.inspect_authority)
        self.assertEqual(signature.parameters["expected_owner"].default, 0)
        policy = {k: v for k, v in self.policy.items() if k != "expected_owner"}
        with patch.dict(os.environ, {"CUTLINE_EXPECTED_OWNER": str(os.getuid()),
                                     "CUTLINE_READER_AUTHORITY_OWNER": str(os.getuid())}):
            if os.getuid() != 0:
                with self.assertRaises(authority.ReaderAuthorityUnavailable):
                    authority.inspect_authority(self.directory, **policy)
            else:
                authority.inspect_authority(self.directory, **policy).assert_current()
        self.rejected(expected_owner=os.getuid() + 1)

    def test_missing_directory_or_document_never_get_created(self):
        absent = self.root / "absent"
        with self.assertRaises(authority.ReaderAuthorityUnavailable):
            authority.inspect_authority(absent, **self.policy)
        self.assertFalse(absent.exists())
        self.path.unlink()
        self.rejected()
        self.assertFalse(self.path.exists())

    def test_symlinked_directory_file_and_ancestor_are_rejected(self):
        alias = self.root / "alias"
        alias.symlink_to(self.directory, target_is_directory=True)
        with self.assertRaises(authority.ReaderAuthorityUnavailable):
            authority.inspect_authority(alias, **self.policy)
        target = self.directory / "target"
        self.path.rename(target)
        self.path.symlink_to(target)
        self.rejected()
        ancestor = self.root / "ancestor-link"
        ancestor.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(authority.ReaderAuthorityUnavailable):
            authority.inspect_authority(ancestor / "authority", **self.policy)

    def test_writable_authority_file_directory_and_ancestor_are_rejected(self):
        for path in (self.path, self.directory, self.root):
            before = path.stat().st_mode & 0o777
            try:
                path.chmod(before | 0o022)
                self.rejected()
            finally:
                path.chmod(before)

    def test_hardlinks_and_nonregular_files_are_rejected_without_blocking(self):
        os.link(self.path, self.directory / "alias")
        self.rejected("FILE_UNTRUSTED")
        (self.directory / "alias").unlink()
        self.path.unlink()
        os.mkfifo(self.path, mode=0o600)
        self.rejected("FILE_UNTRUSTED")
        self.path.unlink()
        self.path.mkdir(mode=0o700)
        self.rejected("FILE_UNTRUSTED")

    def test_malformed_duplicate_unbounded_and_nonfinite_json_rejected(self):
        values = [b"", b"not json", b"\xff", b"[]", b"{" + b" " * (authority.MAX_BYTES + 1) + b"}",
                  b'{"schema_version":"x","schema_version":"y"}',
                  b'{"generation":NaN}', b'{"generation":Infinity}']
        for raw in values:
            with self.subTest(raw=raw[:40]):
                self.path.write_bytes(raw)
                self.rejected("DOCUMENT_INVALID")

    def test_exact_schema_identity_and_bounded_generation(self):
        for change, code in (({"unexpected": 1}, "DOCUMENT_INVALID"),
                             ({"authority_id": "wrong"}, "DOCUMENT_INVALID"),
                             ({"authority_id": "b" * 32}, "IDENTITY_MISMATCH"),
                             ({"generation": True}, "DOCUMENT_INVALID"),
                             ({"generation": 0}, "DOCUMENT_INVALID"),
                             ({"generation": 2**63}, "DOCUMENT_INVALID"),
                             ({"schema_version": "cutline.reader-authority.v2"}, "CONTRACT_UNSUPPORTED")):
            with self.subTest(change=change):
                self.write({**self.document, **change})
                self.rejected(code)
        value = dict(self.document)
        del value["generation"]
        self.write(value)
        self.rejected("DOCUMENT_INVALID")

    def test_unknown_v2_contract_and_missing_required_capability_refused(self):
        for required, code in (([], "DOCUMENT_INVALID"),
                               ([EXECUTION, EXECUTION], "DOCUMENT_INVALID"),
                               ([EXECUTION, 1], "DOCUMENT_INVALID"),
                               (["cutline.execution.v2"], "CONTRACT_UNSUPPORTED")):
            with self.subTest(required=required):
                self.write({**self.document, "required_contracts": required})
                self.rejected(code)
        self.write()
        self.rejected("CONTRACT_UNSUPPORTED", supported_contracts=frozenset((EXECUTION,)))
        self.rejected("CONTRACT_UNSUPPORTED", supported_contracts=frozenset(("cutline.execution.v2",)))

    def test_generation_and_contract_floor_cannot_be_weakened(self):
        self.rejected("AUTHORITY_WEAKENED", minimum_generation=4)
        self.rejected("AUTHORITY_WEAKENED", minimum_contracts=frozenset(("cutline.timeline.v1",)))
        token = self.read()
        for change in ({"generation": 2}, {"required_contracts": [EXECUTION]}):
            with self.subTest(change=change):
                self.write({**self.document, **change})
                with self.assertRaises(authority.ReaderAuthorityUnavailable) as error:
                    token.assert_current()
                self.assertEqual(error.exception.code, "AUTHORITY_WEAKENED")

    def test_atomic_replacement_even_identical_bytes_requires_reacquisition(self):
        token = self.read()
        replacement = self.directory / "replacement"
        replacement.write_bytes(self.path.read_bytes())
        replacement.chmod(0o600)
        os.replace(replacement, self.path)
        with self.assertRaises(authority.ReaderAuthorityUnavailable) as error:
            token.assert_current()
        self.assertEqual(error.exception.code, "AUTHORITY_CHANGED")
        self.read().assert_current()

    def test_stronger_floor_and_removed_file_are_not_silently_adopted(self):
        token = self.read()
        self.write({**self.document, "generation": 4})
        with self.assertRaises(authority.ReaderAuthorityUnavailable) as error:
            token.assert_current()
        self.assertEqual(error.exception.code, "AUTHORITY_CHANGED")
        self.path.unlink()
        with self.assertRaises(authority.ReaderAuthorityUnavailable):
            token.assert_current()

    def test_directory_replacement_during_read_is_detected(self):
        original_read = os.read
        changed = False
        def replace_directory(fd, count):
            nonlocal changed
            raw = original_read(fd, count)
            if not changed:
                changed = True
                self.directory.rename(self.root / "old-authority")
                self.directory.mkdir(mode=0o700)
                self.write()
            return raw
        with patch.object(authority.os, "read", side_effect=replace_directory):
            self.rejected("AUTHORITY_CHANGED")

    def test_file_replacement_during_read_is_detected(self):
        original_read = os.read
        changed = False
        def replace_file(fd, count):
            nonlocal changed
            raw = original_read(fd, count)
            if not changed:
                changed = True
                replacement = self.directory / "replacement"
                replacement.write_bytes(self.path.read_bytes())
                os.replace(replacement, self.path)
            return raw
        with patch.object(authority.os, "read", side_effect=replace_file):
            self.rejected("AUTHORITY_CHANGED")

    def test_relative_traversal_and_invalid_caller_policy_are_rejected(self):
        for directory in (Path("relative"), self.directory / ".." / "authority"):
            with self.assertRaises(authority.ReaderAuthorityUnavailable):
                authority.inspect_authority(directory, **self.policy)
        for change in ({"expected_owner": True}, {"expected_owner": -1},
                       {"minimum_generation": True}, {"minimum_generation": 0},
                       {"minimum_contracts": frozenset()}, {"supported_contracts": {EXECUTION}},
                       {"expected_identity": "invalid"}):
            with self.subTest(change=change):
                self.rejected("POLICY_INVALID", **change)

    def test_checker_has_no_store_sqlite_process_or_write_side_effect(self):
        # Deliberately NOT an actual Store/startup test; these traps establish
        # only this inert checker's own read-only behavior.
        data = self.root / "data"
        data.mkdir(mode=0o700)
        sentinel = data / "studio.sqlite3"
        sentinel.write_bytes(b"synthetic inert database sentinel")
        before = {str(p.relative_to(self.root)): p.read_bytes()
                  for p in self.root.rglob("*") if p.is_file()}
        original_open = os.open
        def readonly_open(path, flags, *args, **kwargs):
            self.assertFalse(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
            return original_open(path, flags, *args, **kwargs)
        with ExitStack() as stack:
            stack.enter_context(patch.object(authority.os, "open", side_effect=readonly_open))
            traps = [stack.enter_context(patch.object(module, name, side_effect=AssertionError("Mutation attempted")))
                     for module, name in ((sqlite3, "connect"), (subprocess, "Popen"),
                                          (os, "mkdir"), (os, "unlink"), (os, "rename"), (os, "replace"))]
            self.read().assert_current()
            self.rejected("IDENTITY_MISMATCH", expected_identity="b" * 32)
            for trap in traps:
                trap.assert_not_called()
        after = {str(p.relative_to(self.root)): p.read_bytes()
                 for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
