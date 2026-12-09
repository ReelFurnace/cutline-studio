"""Independent ordinary recovery invariants, using only disposable fixtures."""
import json
import sqlite3
import unittest
from unittest.mock import patch

from cutline.v3.costing import BudgetLedger
from cutline.v3.provider_adapters import ProviderJournal
from tools import v3_restore_rehearsal as rehearsal
from tools.v3_restore_inventory import RecoveryError, inventory, read_database, read_json
import test_v3_restore_rehearsal as fixtures


class IndependentRestoreReview(unittest.TestCase):
    def case(self):
        case = fixtures.RestoreFixtures()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def assert_marker_held_before_open(self, case):
        before = inventory(case.destination / "data", case.fixture.contract)
        with patch.object(rehearsal, "open_restored", wraps=rehearsal.open_restored) as opened:
            with self.assertRaises((RecoveryError, OSError)):
                case.reconcile()
        opened.assert_not_called()
        self.assertEqual(inventory(case.destination / "data", case.fixture.contract), before)
        self.assertFalse((case.destination / "reconciled.json").exists())

    def test_each_restore_marker_must_bind_the_expected_checkpoint_before_receipt_writes(self):
        for filename in ("verified.json", "RESTORE_HOLD.json"):
            with self.subTest(filename=filename):
                case = self.case(); case.restore()
                path = case.destination / filename
                value = read_json(path)
                value["snapshot"] = "0" * 64
                path.write_text(json.dumps(value))
                self.assert_marker_held_before_open(case)

    def test_restore_marker_schema_and_paid_hold_semantics_are_required(self):
        changes = (
            ("verified.json", "dispatch_held", False),
            ("verified.json", "schema_version", "unsupported-recovery-v2"),
            ("RESTORE_HOLD.json", "provider_dispatch_authorized", True),
            ("RESTORE_HOLD.json", "schema_version", "unsupported-recovery-v2"),
        )
        for filename, field, value in changes:
            with self.subTest(filename=filename, field=field):
                case = self.case(); case.restore()
                path = case.destination / filename
                changed = read_json(path); changed[field] = value
                path.write_text(json.dumps(changed))
                self.assert_marker_held_before_open(case)

    def test_truncated_verification_marker_does_not_count_as_verified_restore(self):
        case = self.case(); case.restore()
        (case.destination / "verified.json").write_bytes(b'{"schema_version":')
        self.assert_marker_held_before_open(case)

    def test_verification_marker_must_not_follow_a_link_to_another_copy(self):
        case = self.case(); case.restore()
        path = case.destination / "verified.json"
        retained = case.directory / "separately-retained-marker.json"
        retained.write_bytes(path.read_bytes())
        path.unlink(); path.symlink_to(retained)
        self.assert_marker_held_before_open(case)

    def test_post_backup_member_spending_is_not_hidden_by_owner_receipt_replay(self):
        case = self.case(); case.restore()
        before = inventory(case.destination / "data", case.fixture.contract)
        case.fixture.member.reserve_topic_suggestion(10)
        tail_path = case.directory / "member-tail.json"
        tail = rehearsal.capture_tail(case.fixture, case.snapshot, case.backup["manifest_sha256"], tail_path)
        census = read_json(tail_path)["operation_census"]
        self.assertTrue(any(row["directory"] == "members/" + case.fixture.member_id
                            and row["kind"] == "account_suggestion_spend" for row in census))
        with patch.object(rehearsal, "open_restored", wraps=rehearsal.open_restored) as opened:
            with self.assertRaisesRegex(RecoveryError, "POST_SNAPSHOT_OPERATION_HOLD"):
                rehearsal.reconcile(case.destination, tail_path, expected_tail=tail,
                    checkpoint_digest=case.backup["manifest_sha256"], contract=case.fixture.contract,
                    controls=case.controls, image_labels=case.fixture.contract["required_image_labels"])
        opened.assert_not_called()
        self.assertEqual(inventory(case.destination / "data", case.fixture.contract), before)
        self.assertFalse((case.destination / "reconciled.json").exists())

    def test_uncatalogued_database_holds_inventory_without_initialization(self):
        case = self.case(); case.restore()
        extra = case.destination / "data" / "uncatalogued.sqlite3"
        with sqlite3.connect(extra) as cx:
            cx.execute("CREATE TABLE retained_fixture_note (value TEXT)")
            cx.execute("INSERT INTO retained_fixture_note VALUES ('preserve this copy')")
        before = extra.read_bytes()
        with self.assertRaisesRegex(RecoveryError, "CATALOG_DATABASE_MISMATCH"):
            inventory(case.destination / "data", case.fixture.contract)
        self.assertEqual(extra.read_bytes(), before)

    def test_restored_original_read_deadline_does_not_restart_after_reconciliation(self):
        case = self.case(); case.restore()
        with read_database(case.snapshot / "data" / "studio.sqlite3") as cx:
            original = cx.execute("SELECT deadline_at,dispatch_count FROM v3_provider_attempts WHERE attempt_id=?",
                                  (rehearsal.V3_ATTEMPT,)).fetchone()
        case.reconcile()
        store, _, versioned = rehearsal.open_restored(case.destination / "data")
        ledger = BudgetLedger(store, "owner/default")
        journal = ProviderJournal(versioned, ledger)
        before = ledger.inspect(rehearsal.V3_ATTEMPT)
        transport = rehearsal.FixtureTransport()
        outcome = case.fixture.adapter(transport, journal=journal, now=original[0] + 1).poll(rehearsal.V3_ATTEMPT)
        self.assertEqual(outcome["error_code"], "OPERATION_DEADLINE")
        self.assertEqual(transport.calls, [])
        current = journal._row(rehearsal.V3_ATTEMPT)
        self.assertEqual((current["deadline_at"], current["dispatch_count"]), tuple(original))
        self.assertEqual(current["receipt"], rehearsal.V3_RECEIPT)
        self.assertEqual(current["poll_count"], 0)
        self.assertEqual(ledger.inspect(rehearsal.V3_ATTEMPT), before)
        self.assertEqual(ledger.inspect(rehearsal.UNKNOWN_ATTEMPT)["state"], "uncertain")


if __name__ == "__main__":
    unittest.main()
