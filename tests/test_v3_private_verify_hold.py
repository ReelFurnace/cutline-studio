"""Hosted actual worker claim and restart evidence for the private Verify hold."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from cutline.db import Conflict, Store
from cutline.v3.api import APIError, V3API
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical, compile_execution
from cutline.v3.private_verify_hold import (
    REASON, private_verify_handler, record_private_verify_hold, reopen_private_verify_hold,
)
from cutline.v3.registry import offline_profiles
from cutline.v3.render import offline_handlers
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from tools.v3_render_fixture import fixture_manifest


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "private Verify hold needs hosted actual offline media")
class PrivateVerifyHoldTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.network = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        self.legacy = Store(self.root / "workspace")
        self.scope = TrustedScope("owner", "default")
        self.store = V3Store(self.legacy, self.scope)
        planned = compile_execution(canonical(fixture_manifest(2)), capabilities=offline_profiles(), scope=self.scope)
        self.assertTrue(planned.valid, planned.issues)
        self.run = self.store.create(planned.revision, request_id="genuine-private-verify")
        self.contexts = []
        self.worker = self.make_worker(self.store)

    def make_worker(self, store):
        def capture(context, destination):
            self.contexts.append(context)
            return private_verify_handler(context, destination)
        handlers = offline_handlers()
        handlers["verify"] = capture
        return Worker(store, handlers=handlers)

    def saved(self):
        view = self.store.get_run(self.run)
        self.assertEqual(view["state"], "hold", view["public_error"])
        self.assertIn(REASON, view["public_error"])
        return self.contexts[-1].claim.attempt_id

    def test_actual_verify_hold_reopens_and_never_advertises_a_public_export(self):
        self.worker.run_until_idle(self.run)
        first = self.saved()
        reopened = V3Store(Store(self.legacy.root, require_existing=True), self.scope, initialize=False)
        receipt = reopen_private_verify_hold(reopened, self.run, first)
        self.assertEqual((receipt["verify_attempt_id"], receipt["status"], receipt["reason"]), (first, "hold", REASON))
        self.assertFalse(receipt["native_same_attempt_verified"])
        self.assertFalse(receipt["provider_dispatch_authorized"])
        for logical, pin in receipt["assets"].items():
            self.assertEqual(pin["asset_revision_id"], self.store.artifact_for_run(self.run, logical))
            self.assertNotEqual(pin["producer_attempt_id"], first)
        self.assertIsNone(reopened.artifact_for_run(self.run, "_verification"))
        api = V3API(self.legacy, self.scope, enabled=True)
        with self.assertRaises(APIError) as error:
            api.artifact(self.run, receipt["assets"]["_render"]["asset_revision_id"])
        self.assertEqual(error.exception.code, "EXPORT_UNAVAILABLE")
        self.assertIsNone(reopen_private_verify_hold(reopened, self.run, str(uuid4())))
        with self.assertRaises(Conflict):
            reopen_private_verify_hold(reopened, str(uuid4()), first)
        with self.assertRaises(Conflict):
            record_private_verify_hold(self.contexts[0])

        # Same run and byte-for-byte same predecessor assets, but a genuinely
        # new Verify claim receives its own record, never the original's.
        self.store.resume(self.run)
        self.make_worker(reopened).run_until_idle(self.run)
        second = self.saved()
        self.assertNotEqual(second, first)
        next_receipt = reopen_private_verify_hold(reopened, self.run, second)
        self.assertEqual(next_receipt["assets"], receipt["assets"])
        self.assertEqual(next_receipt["verify_attempt_id"], second)
        self.assertEqual(reopen_private_verify_hold(reopened, self.run, first), receipt)
        self.network.assert_not_called()

        # Same-size mutations of each real retained file are not accepted.
        assets = AssetStore(reopened)
        for logical in ("_captions", "_render"):
            asset = assets.get(receipt["assets"][logical]["asset_revision_id"])
            path = assets.path(asset, verify=True)
            original = path.read_bytes()
            try:
                path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
                with self.assertRaises(Conflict):
                    reopen_private_verify_hold(reopened, self.run, first)
            finally:
                path.write_bytes(original)
        self.assertEqual(reopen_private_verify_hold(reopened, self.run, first), receipt)
