"""Independent business-invariant checks for the frozen continuity correction.

Only disposable fixture workspaces are used. No forensic script, provider
transport, user data, or production mutation is involved.
"""
import fcntl
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.v3 import asset_history
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.store import V3Store
import test_v3_asset_history as history_fixtures
import test_v3_continuity as reference_fixtures


def refuse_network(test):
    guard = patch("socket.socket", side_effect=AssertionError("Review tests cannot contact a provider"))
    guard.start()
    test.addCleanup(guard.stop)


class ReferenceAuthorityReview(unittest.TestCase):
    image = reference_fixtures.ContinuityTests.image
    review = reference_fixtures.ContinuityTests.review
    populate = reference_fixtures.ContinuityTests.populate
    bind = reference_fixtures.ContinuityTests.bind
    assertCode = reference_fixtures.ContinuityTests.assertCode

    def setUp(self):
        reference_fixtures.ContinuityTests.setUp(self)
        refuse_network(self)

    def revisions(self):
        with self.store.tx(False) as cx:
            return [tuple(row) for row in cx.execute("SELECT revision_id,sha256 FROM v3_assets ORDER BY revision_id")]

    def test_explicit_reapproval_extends_withdrawal_without_reviving_old_binding(self):
        self.populate()
        old_binding = self.bind()
        old = self.approvals["alice_and_cup"]
        _, original = self.service._load(old.revision_id, "reference")
        withdrawal = self.service.withdraw_reference(old.revision_id, principal=self.principal,
            statement="Synthetic fixture approval withdrawn for a new review.")
        before_retry = self.revisions()
        self.assertCode("APPROVAL_CHANGED", lambda: self.service.withdraw_reference(
            old.revision_id, principal=self.principal,
            statement="Synthetic fixture approval withdrawn for a new review."))
        self.assertEqual(self.revisions(), before_retry, "a stale retry must not add or replace authority")
        renewed = self.service.review_reference(self.bible.revision_id,
            self.media["alice_and_cup"].revision_id, principal=self.principal,
            decision="approved", rights_basis="owner_attested",
            statement="Explicit new synthetic fixture review after withdrawal.",
            evidence_revisions=(self.evidence.revision_id,), subjects=original["subjects"],
            expected_previous=withdrawal.revision_id)
        _, current = self.service._load(renewed.revision_id, "reference")
        self.assertEqual(current["previous_approval"], withdrawal.revision_id)
        self.assertEqual(self.service._latest(self.media["alice_and_cup"].revision_id), renewed.revision_id)
        self.assertCode("REFERENCE_APPROVAL_SUPERSEDED", lambda: self.service.revalidate(old_binding.asset.revision_id))
        self.approvals["alice_and_cup"] = renewed
        new_binding = self.bind()
        self.assertEqual(self.service.revalidate(new_binding.asset.revision_id).document, new_binding.document)
        self.assertEqual(self.service._load(old.revision_id, "reference")[1], original)
        self.assertEqual(self.service._load(withdrawal.revision_id, "reference")[1]["decision"], "revoked")
        self.assertFalse(new_binding.document["dispatch_authorized"])
        self.assertFalse(new_binding.document["conditioning_executable"])


class AssetContractReview(unittest.TestCase):
    ingest = history_fixtures.AssetHistoryTests.ingest
    snapshot = history_fixtures.AssetHistoryTests.snapshot

    def setUp(self):
        history_fixtures.AssetHistoryTests.setUp(self)
        refuse_network(self)

    def test_fresh_graph_preserves_preexisting_legacy_receipt_and_budget(self):
        legacy = Store(self.root/"legacy-only")
        rid = legacy.create("Original retained legacy fixture", "Kore", "live", 500)
        with legacy.tx() as cx:
            cx.execute("UPDATE runs SET state='running' WHERE id=?", (rid,))
        legacy.step(rid, "shot 1", 11, "gemini_omni", 56)
        legacy.dispatch(rid, "shot 1")
        legacy.transition(rid, "shot 1", "accepted", receipt="retained-offline-operation")
        def legacy_rows():
            with legacy.tx(False) as cx:
                return {table: [tuple(row) for row in cx.execute("SELECT * FROM "+table)]
                        for table in ("runs", "steps", "budget_records", "events")}
        before = legacy_rows()
        fresh = V3Store(legacy, TrustedScope("owner", "default"))
        with fresh.tx(False) as cx:
            asset_history.validate(cx)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_assets").fetchone()[0], 0)
        self.assertEqual(legacy_rows(), before)

    def test_missing_nonasset_graph_guard_refuses_reopen_without_constructor_repair(self):
        self.ingest()
        with self.legacy.tx() as cx:
            cx.execute("DROP TRIGGER v3_attempt_receipt_immutable")
        before = self.snapshot()
        with self.assertRaises(Conflict):
            V3Store(self.legacy, self.scope)
        self.assertEqual(self.snapshot(), before)

    def test_provider_and_reference_review_locks_hold_offline_inspection(self):
        self.ingest()
        before = self.snapshot()
        work = self.assets.private_directory("work")
        for path in (self.legacy.root/"v3-provider.lock", work/"continuity-review.lock"):
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.subTest(lock=path.name), self.assertRaises(Conflict):
                    asset_history.inspect_offline(self.legacy, self.scope)
            finally:
                os.close(fd)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(asset_history.inspect_offline(self.legacy, self.scope)["contract_installed"])

    def test_growth_during_verification_is_refused_with_one_bounded_sentinel_byte(self):
        saved = self.ingest()
        path = self.assets.path(saved)
        original_fdopen = os.fdopen
        reads = []
        class GrowingReader:
            def __init__(self, file):
                self.file = file
            def __enter__(self):
                self.file.__enter__()
                return self
            def __exit__(self, *args):
                return self.file.__exit__(*args)
            def fileno(self):
                return self.file.fileno()
            def read(self, size):
                if not reads:
                    with path.open("ab") as output:
                        output.write(b"synthetic growth during verification")
                raw = self.file.read(size)
                reads.append((size, len(raw)))
                return raw
        def fdopen(fd, *args, **kwargs):
            file = original_fdopen(fd, *args, **kwargs)
            return GrowingReader(file) if Path(os.readlink(f"/proc/self/fd/{fd}")) == path else file
        with patch("cutline.v3.assets.os.fdopen", side_effect=fdopen), self.assertRaises(Conflict):
            self.assets.path(saved, verify=True)
        self.assertEqual(reads, [(saved.size_bytes+1, saved.size_bytes+1)])
        self.assertEqual(self.assets.get(saved.revision_id), saved)


if __name__ == "__main__":
    unittest.main()
