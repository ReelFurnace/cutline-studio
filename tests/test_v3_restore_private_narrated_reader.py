"""The genuine restore-only graph facade cannot gain a private worker mode."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cutline.db import Store
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.private_claimed_revision import CLAIMED_EXPORT_COMPILER, compile_private_claimed_export
from cutline.v3.private_narrated_revision import NARRATED_EXPORT_COMPILER, compile_private_narrated_export
from cutline.v3.registry import offline_profiles
from cutline.v3.speech_execution import compile_pinned_speech
from cutline.v3.store import UnsupportedSavedRevision, V3Store
from tools.v3_render_fixture import fixture_manifest
from tools.v3_restore_inventory import RecoveryError, _GraphReader, _verify_ownership


class RestorePrivateNarratedReaderTests(unittest.TestCase):
    def test_archive_reader_keeps_historical_graphs_and_holds_opaque_private_compilers(self):
        workspace = Path(self.enterContext(TemporaryDirectory())) / "offline"
        legacy = Store(workspace, allow_legacy_key=False)
        scope = TrustedScope("owner", "default")
        default = V3Store(legacy, scope)
        reader = _GraphReader(scope)
        inputs = {"capabilities": offline_profiles(), "scope": scope}
        ordinary = compile_pinned_speech(canonical(fixture_manifest(2)), caption_evidence=True, **inputs)
        self.assertTrue(ordinary.valid, ordinary.issues)
        normal_id = default.create(ordinary.revision, request_id="ordinary-archive-control")
        with default.tx(False) as cx:
            self.assertEqual(reader._read_revision(cx, normal_id), ordinary.revision)
            self.assertEqual(len(reader._verified_graph_rows(cx, normal_id)), len(ordinary.revision.nodes))
            _verify_ownership(cx, scope, {})

        silent = V3Store(legacy, scope, private_claimed_worker=True)
        claimed = compile_private_claimed_export(canonical(fixture_manifest(2)), **inputs)
        self.assertTrue(claimed.valid, claimed.issues)
        claimed_id = silent.create(claimed.revision, request_id="private-archive-silent")
        self.assertEqual(silent.load_revision(claimed_id), claimed.revision)
        private = [(claimed_id, CLAIMED_EXPORT_COMPILER)]
        voiced = fixture_manifest(2, speech_metadata={"sample_count": 24_000, "sample_rate": 24_000})
        voiced["audio"][0]["text"] = "The morning light is here."
        narrated = V3Store(legacy, scope, private_narrated_worker=True)
        speech = compile_private_narrated_export(canonical(voiced), **inputs)
        self.assertTrue(speech.valid, speech.issues)
        narrated_id = narrated.create(speech.revision, request_id="private-archive-narrated")
        self.assertEqual(narrated.load_revision(narrated_id), speech.revision)
        private.append((narrated_id, NARRATED_EXPORT_COMPILER))
        with default.tx(False) as cx:
            for run_id, compiler in private:
                with self.subTest(compiler=compiler):
                    with self.assertRaises(UnsupportedSavedRevision):
                        reader._verified_graph_rows(cx, run_id)
                    # Even adding a similarly named attribute to the borrowed
                    # facade cannot turn it into an admitted concrete worker.
                    reader._private_compiler = compiler
                    with self.assertRaises(UnsupportedSavedRevision):
                        reader._read_revision(cx, run_id)
            self.assertEqual(reader._read_revision(cx, normal_id), ordinary.revision)
            with self.assertRaisesRegex(RecoveryError, "^EXECUTION_IDENTITY_HOLD$"):
                _verify_ownership(cx, scope, {})
