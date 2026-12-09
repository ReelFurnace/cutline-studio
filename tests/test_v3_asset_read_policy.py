"""Bounded regular-file policy at the shared artifact boundary."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.store import V3Store


class AssetReadPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = V3Store(Store(self.root / "studio"), TrustedScope("owner", "default"))
        self.assets = AssetStore(self.store)
        self.source = self.root / "source.json"
        self.source.write_text('{"schema_version":"fixture.regular-file.v1"}')

    def ingest(self, source=None, asset_id="fixture_input"):
        return self.assets.ingest(source or self.source, asset_id=asset_id, kind="json",
            metadata={"schema_version": "fixture.regular-file.v1"}, provenance="owned_import")

    def test_source_and_saved_artifact_open_nonblocking_before_regular_file_validation(self):
        saved = self.ingest()
        path = self.assets.path(saved)
        original_open, observed = os.open, []
        def capture(pathname, flags, *args, **kwargs):
            if Path(pathname) in (self.source, path):
                observed.append((Path(pathname), flags))
            return original_open(pathname, flags, *args, **kwargs)
        with patch("cutline.v3.assets.os.open", side_effect=capture):
            self.assertEqual(self.assets.path(saved, verify=False), path)
            self.assertEqual(self.assets.path(saved, verify=True), path)
            self.ingest(asset_id="second_regular_input")
        self.assertEqual(len(observed), 3)
        for pathname, flags in observed:
            with self.subTest(path=pathname.name):
                self.assertEqual(flags & (os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC),
                                 os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)

    def test_directory_source_is_rejected_without_registering_an_asset(self):
        directory = self.root / "nonregular_source"
        directory.mkdir()
        with self.assertRaises(Conflict):
            self.ingest(directory)
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_assets").fetchone()[0], 0)
        self.assertEqual(list(self.assets.directory.iterdir()), [])

    def test_registered_path_that_is_no_longer_regular_is_rejected_for_both_read_modes(self):
        saved = self.ingest()
        path = self.assets.path(saved)
        path.unlink()
        path.mkdir()
        for verify in (False, True):
            with self.subTest(verify=verify), self.assertRaises(Conflict):
                self.assets.path(saved, verify=verify)
        self.assertEqual(self.assets.get(saved.revision_id), saved)

    def test_changed_size_and_hash_are_refused_without_rewriting_revision(self):
        saved = self.ingest()
        path = self.assets.path(saved)
        original = path.read_bytes()
        path.write_bytes(original + b" ")
        with self.assertRaises(Conflict):
            self.assets.path(saved, verify=False)
        path.write_bytes(b"x" * len(original))
        with self.assertRaises(Conflict):
            self.assets.path(saved, verify=True)
        self.assertEqual(self.assets.get(saved.revision_id), saved)


if __name__ == "__main__":
    unittest.main()
