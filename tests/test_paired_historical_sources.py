"""Identity and import isolation of the historical 5968acb6 pipe fixture."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from cutline import lifecycle_services as current
from tools import v3_paired_readiness_fixture as protocol


class PairedHistoricalSources(unittest.TestCase):
    def test_exact_historical_candidate_manifest_and_git_blob(self):
        self.assertEqual(protocol.CANDIDATE, "5968acb6cbbb0ecc172c5e46d9ff98fc4dba398a")
        self.assertEqual(protocol.DEPENDENCIES, {
            "cutline/reader_authority.py":"ee8df5e865e5ddb6ee09141467358246b8d08d1f2347f78d5d658c125d5994fc",
            "tools/v3_lifecycle_handshake_fixture.py":"8e2673930cae34dead04dbea91bff241bf4544bb3d75704c2b8282cfd35c82c5",
            "cutline/lifecycle_services.py":"d5fa2db11c2976e5c205955a4f48b4cf28e289d3e09a3c5e249b1f83a0e44247",
            "tests/test_lifecycle_services.py":"8c7aa0d017e2b0c2faffec9a18b410fe4d5c251c5a034beca83af36292158a99",
        })
        protocol.verify_dependencies()
        path, source = protocol._reviewed_bytes("cutline/lifecycle_services.py")
        self.assertEqual(path.relative_to(protocol.ROOT).as_posix(),
                         "tests/fixtures/paired_5968acb6/lifecycle_services.py.fixture")
        blob = b"blob " + str(len(source)).encode("ascii") + b"\0" + source
        self.assertEqual(hashlib.sha1(blob).hexdigest(), "e55538dfe4ec1ccda69477b07ab3280daeb6b2c7")

    def test_reference_binding_and_factory_share_exact_archive_not_public_module(self):
        make, binding = protocol._historical_bindings()
        self.assertEqual(Path(make.__code__.co_filename), protocol.ROOT/protocol._ARCHIVED_FACTORY)
        self.assertIs(binding.operation.__wrapped__.__globals__["create_isolated_fixture_lifecycle"], make)
        self.assertIsNot(current.create_isolated_fixture_lifecycle, make)
        self.assertIs(sys.modules["cutline.lifecycle_services"], current)
        self.assertEqual(Path(binding.operation.__wrapped__.__code__.co_filename), protocol.ROOT/"tests/test_lifecycle_services.py")
        self.assertNotIn("cutline._paired_factory_5968acb6", sys.modules)

    def test_modified_or_absent_archive_never_falls_back_to_live_file(self):
        _, original = protocol._reviewed_bytes(protocol._FACTORY)
        with tempfile.TemporaryDirectory() as temp, patch.object(protocol, "ROOT", Path(temp)):
            # The canonical current-code location deliberately has the OLD
            # matching content. The archive must remain the only source.
            canonical = Path(temp)/protocol._FACTORY
            canonical.parent.mkdir()
            canonical.write_bytes(original)
            archive = Path(temp)/protocol._ARCHIVED_FACTORY
            archive.parent.mkdir(parents=True)
            with self.assertRaisesRegex(protocol.ProtocolError, "unavailable"):
                protocol._historical_bindings()
            archive.symlink_to(canonical)
            with self.assertRaisesRegex(protocol.ProtocolError, "unavailable"):
                protocol._historical_bindings()
            archive.unlink()
            archive.write_bytes(b'raise AssertionError("unverified bytes executed")\n')
            with self.assertRaisesRegex(protocol.ProtocolError, "mismatch"):
                protocol._historical_bindings()

    def test_remaining_three_pins_are_still_checked_at_their_original_paths(self):
        originals = {name:protocol._reviewed_bytes(name)[1] for name in protocol.DEPENDENCIES}
        for name, raw in originals.items():
            if name == protocol._FACTORY:
                continue
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder, patch.object(protocol,"ROOT",Path(folder)):
                for other, source in originals.items():
                    path = Path(folder)/(protocol._ARCHIVED_FACTORY if other == protocol._FACTORY else other)
                    path.parent.mkdir(parents=True,exist_ok=True)
                    path.write_bytes(source if other != name else raw + b"\n")
                with self.assertRaisesRegex(protocol.ProtocolError,"dependency mismatch"):
                    protocol.verify_dependencies()

    def test_failed_reference_import_also_restores_canonical_module(self):
        actual_compile = compile
        def reject_reference(source, filename, mode):
            if filename == str(protocol.ROOT/protocol._BINDING):
                raise ValueError("fixture reference failed")
            return actual_compile(source, filename, mode)
        with patch("builtins.compile",side_effect=reject_reference),self.assertRaisesRegex(ValueError,"reference failed"):
            protocol._historical_bindings()
        self.assertIs(sys.modules["cutline.lifecycle_services"], current)


if __name__=="__main__":
    unittest.main()
