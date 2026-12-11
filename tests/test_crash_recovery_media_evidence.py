"""Real quiescent temporary media trees; no service, data mount, media tool or provider."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import crash_media_evidence_fixture as media

CANARY = b"preselected synthetic canary frames"
TARGET = "acct-a/ws-1/new.bin"


@unittest.skipUnless(sys.platform.startswith("linux") and hasattr(os, "O_PATH"), "Linux fd evidence")
class Evidence(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "media"
        for scope in ("acct-a/ws-1", "acct-a/ws-2", "acct-b/ws-1"):
            folder = self.root / scope
            folder.mkdir(parents=True)
            (folder / "old.bin").write_bytes(b"sample in " + scope.encode())
        self.fd = os.open(self.root, os.O_DIRECTORY | os.O_RDONLY)
        self.addCleanup(os.close, self.fd)
        self.before = media.capture(self.fd)

    def add(self, value=CANARY, path=TARGET):
        (self.root / path).write_bytes(value)

    def check(self, **overrides):
        args = dict(workspace="acct-a/ws-1", expected_path=TARGET,
                    size=len(CANARY), sha256=hashlib.sha256(CANARY).hexdigest())
        media.require_only_canary(self.before, media.capture(self.fd), **{**args, **overrides})

    def test_one_exact_new_file_and_all_original_files(self):
        self.add()
        self.check()

    def test_cross_snapshot_content_detected_even_if_same_size_and_mtime(self):
        self.add()
        path = self.root / "acct-b/ws-1/old.bin"
        original = path.stat()
        path.write_bytes(b"X" * original.st_size)
        os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
        # A comparison of content, independently of metadata rejection.
        key = ("acct-b", "ws-1", "old.bin")
        new = dict(media.capture(self.fd).items)[key]
        self.assertNotEqual(dict(self.before.items)[key].digest, new.digest)
        with self.assertRaises(media.Hold): self.check()

    def test_missing_extra_removed_files_and_directories_refused(self):
        with self.assertRaises(media.Hold): self.check()
        self.add()
        stray = self.root / "acct-a/ws-1/extra"
        stray.mkdir()
        with self.assertRaises(media.Hold): self.check()
        stray.rmdir()
        stray.write_bytes(b"unlogged")
        with self.assertRaises(media.Hold): self.check()
        stray.unlink()
        (self.root / "acct-a/ws-2/old.bin").unlink()
        with self.assertRaises(media.Hold): self.check()

    def test_existing_file_not_canary_and_hash_not_self_certifying(self):
        with self.assertRaises(media.Hold): self.check(expected_path="acct-a/ws-1/old.bin")
        self.add(value=b"X" * len(CANARY))
        with self.assertRaises(media.Hold): self.check()
        self.add()
        with self.assertRaises(media.Hold): self.check(size=True)
        with self.assertRaises(media.Hold): self.check(sha256="unknown")

    def test_foreign_scope_and_unsafe_relative_path_refused(self):
        self.add()
        for value in ("../new.bin", "/acct-a/ws-1/new.bin", "acct-a/ws-1/../ws-1/new.bin",
                      "acct-a//ws-1/new.bin", "acct-b/ws-1/new.bin"):
            with self.subTest(value=value), self.assertRaises(media.Hold):
                self.check(expected_path=value)
        with self.assertRaises(media.Hold): self.check(workspace="acct-a/ws-2")

    def test_links_and_fifo_refused_even_outside_selected_scope(self):
        target = self.root / "acct-b/ws-1/other"
        for create in (lambda: target.symlink_to("/does-not-exist"), lambda: os.mkfifo(target),
                       lambda: os.link(self.root / "acct-a/ws-1/old.bin", target)):
            create()
            with self.assertRaises(media.Hold): media.capture(self.fd)
            target.unlink()

    def test_observed_mutation_between_passes_refused(self):
        original = media._scan
        def mutate_after_first(fd):
            result = original(fd)
            if not (self.root / TARGET).exists(): self.add()
            return result
        with patch.object(media, "_scan", side_effect=mutate_after_first):
            with self.assertRaises(media.Hold): media.capture(self.fd)

    def test_different_root_even_with_copied_files_refused(self):
        from shutil import copytree
        second = self.root.with_name("other-media")
        copytree(self.root, second)
        (second / TARGET).write_bytes(CANARY)
        with media.opened(second, os.O_DIRECTORY | os.O_RDONLY) as other:
            with self.assertRaises(media.Hold):
                media.require_only_canary(self.before, media.capture(other), workspace="acct-a/ws-1",
                                          expected_path=TARGET, size=len(CANARY),
                                          sha256=hashlib.sha256(CANARY).hexdigest())

    def test_bounded_capture_fails_closed(self):
        with patch.object(media, "MAX_BYTES", 2), self.assertRaises(media.Hold):
            media.capture(self.fd)
        with patch.object(media, "MAX_ENTRIES", 2), self.assertRaises(media.Hold):
            media.capture(self.fd)
