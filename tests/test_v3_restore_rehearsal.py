"""Ordinary isolated recovery tests; never opens a configured or user volume."""
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from cutline.v3.store import POLL_DELAYS
from cutline.legacy_polling import RecoveryCursor
from cutline.v3.provider_adapters import PollPolicy
from tools.v3_restore_rehearsal import FixtureTransport, _response
from tools.v3_restore_inventory import (RecoveryError, backup, create_fixture_controls, digest,
    file_record, inventory, read_database, read_json, restore, save_new, verify_backup)
from tools.v3_restore_rehearsal import (Fixture, LEGACY_RECEIPT, V3_ATTEMPT, V3_RECEIPT, UNKNOWN_ATTEMPT,
    capture_tail, offline_environment, operation_census, reconcile, recover_original_operations,
    release_compatibility, verify_exports)


class Interrupted(BaseException):
    pass


class RestoreFixtures(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="cutline-recovery-test-")
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.network = self.enterContext(offline_environment())
        self.fixture = Fixture(self.directory / "source", actual_media=False)
        self.controls = self.directory / "controls"
        create_fixture_controls(self.controls)
        self.snapshot = self.directory / "snapshot"
        self.backup = self.fixture.snapshot_during_requests(self.snapshot)
        self.tail_path = self.directory / "tail.json"
        self.tail = capture_tail(self.fixture, self.snapshot, self.backup["manifest_sha256"], self.tail_path)
        self.destination = self.directory / "restored"

    def restore(self, destination=None, **kwargs):
        return restore(self.snapshot, destination or self.destination, self.backup["manifest_sha256"],
                       self.fixture.contract, controls=self.controls,
                       image_labels=self.fixture.contract["required_image_labels"], **kwargs)

    def reconcile(self, **kwargs):
        return reconcile(self.destination, self.tail_path, expected_tail=self.tail,
                         checkpoint_digest=self.backup["manifest_sha256"], contract=self.fixture.contract,
                         controls=self.controls, image_labels=self.fixture.contract["required_image_labels"], **kwargs)

    def test_actual_post_snapshot_receipts_reservations_and_catalog_restore(self):
        before = operation_census(self.snapshot / "data", self.fixture.contract)
        pending = [row for row in before if (row["kind"] == "legacy" and row.get("run_id") == self.fixture.ids["legacy_post"] and row.get("step") == "shot 1") or row.get("attempt_id") == V3_ATTEMPT]
        self.assertEqual(len(pending), 2)
        self.assertTrue(all(row["state"] == "dispatching" for row in pending))
        self.assertTrue(all(row.get("receipt_ref", row.get("request_id")) is None for row in pending))
        restored = self.restore()
        self.assertEqual(restored["inventory_sha256"], self.backup["inventory_sha256"])
        self.assertEqual(len(self.fixture.contract["catalog"]), 3)
        report = self.reconcile()
        self.assertEqual(report["legacy_receipt"], LEGACY_RECEIPT)
        self.assertEqual(report["v3_receipt"], V3_RECEIPT)
        self.assertEqual(report["new_provider_submissions"], 0)
        self.assertEqual(operation_census(self.destination / "data", self.fixture.contract), read_json(self.tail_path)["operation_census"])
        before_replay = inventory(self.destination / "data", self.fixture.contract)
        self.assertEqual(self.reconcile(), report)
        self.assertEqual(inventory(self.destination / "data", self.fixture.contract), before_replay)
        self.assertEqual(self.network.call_count, 0)

    def test_tail_digest_completeness_and_unknown_requests_hold_before_replay(self):
        self.restore()
        before = inventory(self.destination / "data", self.fixture.contract)
        original = self.tail_path.read_bytes()
        self.tail_path.write_bytes(original + b" ")  # JSON whitespace is not authority; semantic digest is unchanged.
        changed = read_json(self.tail_path)
        changed["exhaustive_for_fixture"] = False
        self.tail_path.write_text(json.dumps(changed))
        with self.assertRaisesRegex(RecoveryError, "RECEIPT_TAIL_UNTRUSTED"):
            self.reconcile()
        self.assertEqual(inventory(self.destination / "data", self.fixture.contract), before)
        self.tail_path.write_bytes(original)
        rid = self.fixture._paid_run("A later operation absent from the backup")
        self.fixture._paid_shot(rid)
        self.fixture.store.transition(rid, "shot 1", "uncertain", reason="Later fixture operation")
        self.fixture.store.hold(rid, "New external liability remains held")
        self.tail_path.unlink()
        self.tail = capture_tail(self.fixture, self.snapshot, self.backup["manifest_sha256"], self.tail_path)
        with self.assertRaisesRegex(RecoveryError, "POST_SNAPSHOT_OPERATION_HOLD"):
            self.reconcile()
        self.assertEqual(inventory(self.destination / "data", self.fixture.contract), before)
        self.assertTrue(any(row.get("run_id") == rid for row in read_json(self.tail_path)["operation_census"]))

    def test_changed_completion_markers_hold_before_constructors_or_receipt_writes(self):
        self.restore()
        before = inventory(self.destination / "data", self.fixture.contract)
        changes = {
            "RESTORE_HOLD.json": {"snapshot": "0" * 64, "schema_version": "unknown",
                                  "provider_dispatch_authorized": True, "extra": "unrecognized"},
            "verified.json": {"snapshot": "0" * 64, "schema_version": "unknown",
                              "inventory_sha256": "0" * 64, "dispatch_held": False, "extra": "unrecognized"},
            "snapshot-manifest.json": {"dispatch_held": False},
        }
        for filename, fields in changes.items():
            path = self.destination / filename
            original = path.read_bytes()
            for key, value in fields.items():
                with self.subTest(filename=filename, field=key):
                    changed = json.loads(original)
                    changed[key] = value
                    path.write_text(json.dumps(changed))
                    with patch("tools.v3_restore_rehearsal.open_restored", side_effect=AssertionError("Evidence must be checked first")):
                        with self.assertRaisesRegex(RecoveryError, "RESTORE_EVIDENCE_MISMATCH"):
                            self.reconcile()
                    self.assertEqual(inventory(self.destination / "data", self.fixture.contract), before)
                    self.assertFalse((self.destination / "reconciled.json").exists())
                    path.write_bytes(original)
        # Boolean authority fields must not accept JSON numbers as aliases.
        hold = self.destination / "RESTORE_HOLD.json"
        original = hold.read_bytes()
        value = json.loads(original)
        value["provider_dispatch_authorized"] = 0
        hold.write_text(json.dumps(value))
        with self.assertRaisesRegex(RecoveryError, "RESTORE_EVIDENCE_MISMATCH"):
            self.reconcile()
        hold.write_bytes(original)
        self.reconcile()

    def test_restore_marker_paths_and_missing_snapshot_evidence_are_held(self):
        self.restore()
        before = inventory(self.destination / "data", self.fixture.contract)
        for filename in ("RESTORE_HOLD.json", "verified.json", "snapshot-manifest.json"):
            with self.subTest(filename=filename):
                path = self.destination / filename
                saved = self.directory / ("retained-" + filename)
                path.rename(saved)
                with self.assertRaisesRegex(RecoveryError, "RESTORE_NOT_VERIFIED"):
                    self.reconcile()
                path.symlink_to(saved)
                with self.assertRaisesRegex(RecoveryError, "UNSAFE_FILE"):
                    self.reconcile()
                path.unlink()
                saved.rename(path)
        self.assertEqual(inventory(self.destination / "data", self.fixture.contract), before)
        self.assertFalse((self.destination / "reconciled.json").exists())

    def test_reconciliation_interruptions_keep_receipt_and_retry_without_duplicates(self):
        self.restore()
        for boundary in ("legacy_receipt", "legacy_observed", "v3_acknowledged", "v3_observed", "v3_receipt", "restored_dispatch_hold"):
            with self.subTest(boundary=boundary):
                def interrupt(point):
                    if point == boundary:
                        raise Interrupted()
                with self.assertRaises(Interrupted):
                    self.reconcile(checkpoint=interrupt)
                self.assertTrue((self.destination / "RESTORE_HOLD.json").is_file())
                self.assertFalse((self.destination / "reconciled.json").exists())
        self.reconcile()
        with read_database(self.destination / "data" / "studio.sqlite3") as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM legacy_video_poll_acceptance WHERE receipt=?", (LEGACY_RECEIPT,)).fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT dispatch_count,receipt FROM v3_provider_attempts WHERE attempt_id=?", (V3_ATTEMPT,)).fetchone()[:], (1, V3_RECEIPT))
            self.assertEqual(cx.execute("SELECT state,ceiling FROM v3_spend_reservations WHERE attempt_id=?", (UNKNOWN_ATTEMPT,)).fetchone()[:], ("uncertain", 10))

    def test_incomplete_backup_and_disk_failure_preserve_source_and_cannot_restore(self):
        source = inventory(self.fixture.root, self.fixture.contract)
        for point in ("database:0", "before_manifest"):
            destination = self.directory / ("failed-" + point.replace(":", "-"))
            def full(boundary):
                if boundary == point:
                    raise OSError("fixture disk full")
            with self.assertRaises(OSError):
                backup(self.fixture.root, destination, self.fixture.contract, checkpoint=full)
            self.assertFalse((destination / "manifest.json").exists())
            with self.assertRaises(OSError):
                verify_backup(destination, self.backup["manifest_sha256"], self.fixture.contract)
            self.assertEqual(inventory(self.fixture.root, self.fixture.contract), source)

    def test_interrupted_restore_is_held_and_never_overwrites_an_existing_copy(self):
        snapshot_digest = digest(read_json(self.snapshot / "manifest.json"))
        def fail(point):
            if point == "file:0":
                raise OSError("fixture disk full")
        with self.assertRaises(OSError):
            self.restore(checkpoint=fail)
        self.assertTrue((self.destination / "RESTORE_HOLD.json").exists())
        self.assertFalse((self.destination / "verified.json").exists())
        with self.assertRaises(FileExistsError):
            self.restore()
        with self.assertRaisesRegex(RecoveryError, "RESTORE_NOT_VERIFIED"):
            self.reconcile()
        self.assertEqual(digest(read_json(self.snapshot / "manifest.json")), snapshot_digest)
        self.restore(self.directory / "fresh-retry")

    def test_missing_corrupt_or_extra_backup_bytes_are_not_accepted(self):
        entry = next(row for row in read_json(self.snapshot / "manifest.json")["payload"] if row["path"].endswith("script.json"))
        path = self.snapshot / "data" / entry["path"]
        original = path.read_bytes()
        path.write_bytes(b"corrupt")
        with self.assertRaisesRegex(RecoveryError, "BACKUP_FILE_CORRUPT"):
            self.restore()
        path.unlink()
        with self.assertRaisesRegex(RecoveryError, "BACKUP_PAYLOAD_MISMATCH"):
            self.restore()
        path.write_bytes(original)
        extra = self.snapshot / "data" / "not-in-inventory.txt"
        extra.write_text("unverified fixture bytes")
        with self.assertRaisesRegex(RecoveryError, "BACKUP_PAYLOAD_MISMATCH"):
            self.restore()
        extra.unlink()
        self.restore()

    def test_unknown_schema_catalog_omission_and_missing_pin_hold_without_repair(self):
        self.restore()
        data = self.destination / "data"
        db = data / "studio.sqlite3"
        with sqlite3.connect(db) as cx:
            cx.execute("CREATE TABLE v3_future_fixture_version (version INTEGER)")
        before = file_record(db)
        with self.assertRaisesRegex(RecoveryError, "SCHEMA_COMPATIBILITY_HOLD"):
            inventory(data, self.fixture.contract)
        self.assertEqual(file_record(db), before)
        second = self.directory / "second"
        self.restore(second)
        member = second / "data" / "members" / self.fixture.member_id / "studio.sqlite3"
        member.rename(member.with_suffix(".retained"))
        with self.assertRaises((RecoveryError, OSError)):
            inventory(second / "data", self.fixture.contract)
        third = self.directory / "third"
        self.restore(third)
        with sqlite3.connect(third / "data" / "studio.sqlite3") as cx:
            cx.execute("DELETE FROM cutline_provider_versions WHERE id=?", (self.fixture.key_pin,))
        with self.assertRaisesRegex(RecoveryError, "ORIGINAL_PIN_UNAVAILABLE"):
            inventory(third / "data", self.fixture.contract)

    def test_receipt_commit_before_ledger_interruption_recovers_same_reservation(self):
        self.restore()
        with patch("cutline.v3.costing.BudgetLedger.record_outcome", side_effect=Interrupted):
            with self.assertRaises(Interrupted):
                self.reconcile()
        with read_database(self.destination / "data" / "studio.sqlite3") as cx:
            self.assertEqual(cx.execute("SELECT receipt FROM v3_provider_attempts WHERE attempt_id=?", (V3_ATTEMPT,)).fetchone()[0], V3_RECEIPT)
            self.assertEqual(cx.execute("SELECT state,receipt_ref FROM v3_spend_reservations WHERE attempt_id=?", (V3_ATTEMPT,)).fetchone()[:], ("dispatching", None))
        self.reconcile()
        self.assertEqual(operation_census(self.destination / "data", self.fixture.contract), read_json(self.tail_path)["operation_census"])

    def test_post_snapshot_suggestion_exposure_is_not_silently_omitted(self):
        self.restore()
        self.fixture.store.reserve_topic_suggestion(10)
        self.tail_path.unlink()
        self.tail = capture_tail(self.fixture, self.snapshot, self.backup["manifest_sha256"], self.tail_path)
        with self.assertRaisesRegex(RecoveryError, "POST_SNAPSHOT_OPERATION_HOLD"):
            self.reconcile()
        self.assertTrue(any(row["kind"] == "account_suggestion_spend" for row in read_json(self.tail_path)["operation_census"]))

    def test_epoch_loss_or_incapable_image_holds_before_creating_target(self):
        for name in ("asset-history-v1", "budget-contract-v1", "helper-protocol", "paid-activation-required-v1"):
            with self.subTest(name=name):
                path = self.controls / name
                original = path.read_bytes()
                path.write_bytes(b"unknown\n")
                with self.assertRaisesRegex(RecoveryError, "PROTECTED_EPOCH_HOLD"):
                    self.restore()
                self.assertFalse(self.destination.exists())
                path.write_bytes(original)
        labels = dict(self.fixture.contract["required_image_labels"])
        del labels["io.reelfurnace.cutline.asset-history"]
        with self.assertRaisesRegex(RecoveryError, "INCOMPATIBLE_RECOVERY_IMAGE"):
            restore(self.snapshot, self.destination, self.backup["manifest_sha256"], self.fixture.contract,
                    controls=self.controls, image_labels=labels)
        self.restore()
        (self.controls / "asset-history-v1").unlink()
        with self.assertRaises(OSError):
            self.reconcile()

    def test_missing_tail_keeps_restored_history_inspectable_and_held(self):
        self.restore()
        before = inventory(self.destination / "data", self.fixture.contract)
        self.tail_path.unlink()
        with self.assertRaises(OSError):
            self.reconcile()
        self.assertEqual(inventory(self.destination / "data", self.fixture.contract), before)
        self.assertTrue(read_json(self.destination / "RESTORE_HOLD.json")["provider_dispatch_authorized"] is False)

    def test_busy_snapshot_fence_is_not_bypassed(self):
        fd = os.open(self.fixture.root / "account-budget.lock", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(RecoveryError, "SNAPSHOT_BUSY"):
                backup(self.fixture.root, self.directory / "busy-copy", self.fixture.contract)
        finally:
            os.close(fd)

    def test_symlink_artifact_does_not_escape_inventory(self):
        self.restore()
        data = self.destination / "data"
        artifact = data / self.fixture.ids["legacy_post"] / "script.json"
        artifact.unlink()
        artifact.symlink_to(self.fixture.root / self.fixture.ids["legacy_post"] / "script.json")
        with self.assertRaisesRegex(RecoveryError, "UNSAFE_FILE"):
            inventory(data, self.fixture.contract)


class SchedulerRestore(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sockets = self.enterContext(offline_environment())
        self.fixture = Fixture(self.root / "source", actual_media=False, include_scheduler=True)
        self.rid = self.fixture.ids["v3_cohort"]
        self.contract = self.fixture.contract
        self.controls, self.dest = self.root / "controls", self.root / "restored"
        create_fixture_controls(self.controls)
        self.saved = self.fixture.snapshot_during_requests(self.root / "snapshot")["manifest_sha256"]
        self.kwargs = dict(checkpoint_digest=self.saved, contract=self.contract, controls=self.controls,
                           image_labels=self.contract["required_image_labels"])
        restore(self.root / "snapshot", self.dest, self.saved, self.contract,
                controls=self.controls, image_labels=self.kwargs["image_labels"])

    def history(self):
        with self.fixture.member.tx(False) as cx:
            return tuple(cx.execute("SELECT count(*),max(created) FROM v3_events WHERE run_id=? AND kind='poll_claim'",
                                    (self.rid,)).fetchone())

    def assert_read_hold(self, code):
        path = self.root / "rejected-tail.json"
        tail = capture_tail(self.fixture, self.root / "snapshot", self.saved, path)
        before = inventory(self.dest / "data", self.contract)
        with patch("tools.v3_restore_rehearsal.open_restored") as opened:
            with self.assertRaisesRegex(RecoveryError, code):
                reconcile(self.dest, path, expected_tail=tail, **self.kwargs)
            opened.assert_not_called()
        self.assertFalse((self.dest / "reconciled.json").exists())
        self.assertEqual(inventory(self.dest / "data", self.contract), before)
        self.assertEqual(self.sockets.call_count, 0)

    def test_real_post_snapshot_adapter_poll_holds_before_open(self):
        f = self.fixture
        before = operation_census(f.root, f.contract)
        transport = FixtureTransport(_response(V3_RECEIPT))
        f.adapter(transport, now=f.now+30).poll(V3_ATTEMPT)
        self.assertEqual([r["method"] for r in transport.calls], ["GET"])
        self.assertEqual(f.journal._row(V3_ATTEMPT)["poll_count"], 1)
        self.assertEqual(before, operation_census(f.root, f.contract))
        self.assert_read_hold("V3_READ_HISTORY_HOLD")

    def test_file_read_intent_after_snapshot_holds(self):
        f = self.fixture
        f.journal.read_intent(V3_ATTEMPT, "file", f.now + 30, PollPolicy())
        self.assert_read_hold("V3_READ_HISTORY_HOLD")

    def test_download_read_intent_after_snapshot_holds(self):
        f = self.fixture
        f.journal.read_intent(V3_ATTEMPT, "download", f.now + 30, PollPolicy())
        self.assert_read_hold("V3_READ_HISTORY_HOLD")

    def test_terminal_observation_after_snapshot_holds(self):
        f = self.fixture
        f.adapter(FixtureTransport(_response(V3_RECEIPT, "failed")), now=f.now+30).poll(V3_ATTEMPT)
        self.assertEqual(f.journal._row(V3_ATTEMPT)["phase"], "failed")
        self.assert_read_hold("V3_READ_HISTORY_HOLD")

    def test_restored_deadline_changed_holds(self):
        with sqlite3.connect(self.dest / "data" / "studio.sqlite3") as cx:
            cx.execute("UPDATE v3_provider_attempts SET deadline_at=deadline_at+1 WHERE attempt_id=?", (V3_ATTEMPT,))
        self.assert_read_hold("V3_READ_HISTORY_HOLD")

    def test_preexisting_legacy_accepted_read_holds(self):
        f = self.fixture
        cursor = RecoveryCursor(f.store, clock=lambda: f.now+30, poll_delay=0)
        row = cursor.get(f.ids["legacy_accepted"], "shot 1", "fixture-accepted-earlier")
        cursor.before_read(row, "poll")
        self.assert_read_hold("OTHER_READ_HISTORY_HOLD")

    def test_new_legacy_accepted_read_holds(self):
        f = self.fixture
        cursor = RecoveryCursor(f.store, clock=lambda: f.now+30, poll_delay=0)
        row = cursor.get(f.ids["legacy_post"], "shot 1", LEGACY_RECEIPT)
        cursor.before_read(row, "poll")
        self.assert_read_hold("LEGACY_READ_HISTORY_HOLD")

    def test_polls_after_snapshot_cannot_restore_a_fresh_backoff_or_budget(self):
        f = self.fixture
        baseline = inventory(self.dest / "data", self.contract)
        original = operation_census(f.root, self.contract)
        for expected in range(1, len(POLL_DELAYS) + 1):
            count, last = self.history()
            self.assertEqual(count, expected)
            delay = POLL_DELAYS[count] if count < len(POLL_DELAYS) else 100
            with patch("cutline.v3.store.time.time", return_value=last + delay + .99):
                f.scheduler.tick(self.rid)
            self.assertEqual(self.history(), (count, last))
            with patch("cutline.v3.store.time.time", return_value=last + delay + 1):
                f.scheduler.tick(self.rid)
            self.assertEqual(self.history()[0], min(count + 1, len(POLL_DELAYS)))
            if expected in (1, len(POLL_DELAYS)):
                # Both a newer single poll and an exhausted cursor have
                # identical spend/receipt identities to the retained snapshot.
                self.assertEqual(operation_census(f.root, self.contract), original)
                tail_path = self.root / f"tail-{expected}.json"
                tail = capture_tail(f, self.root / "snapshot", self.saved, tail_path)
                with patch("tools.v3_restore_rehearsal.open_restored") as opened:
                    with self.assertRaisesRegex(RecoveryError, "POST_SNAPSHOT_GRAPH_HOLD"):
                        reconcile(self.dest, tail_path, expected_tail=tail, **self.kwargs)
                    with self.assertRaisesRegex(RecoveryError, "RECONCILIATION_REQUIRED"):
                        recover_original_operations(self.dest, f, self.contract, tail_path=tail_path,
                            expected_tail=tail, checkpoint_digest=self.saved, controls=self.controls)
                    opened.assert_not_called()
                self.assertEqual(inventory(self.dest / "data", self.contract), baseline)
                self.assertFalse((self.dest / "reconciled.json").exists())
        self.assertEqual(self.sockets.call_count, 0)

    def test_synthetic_approval_cannot_mask_missing_byok_or_another_scope(self):
        import copy
        without = copy.deepcopy(self.contract)
        without["synthetic_plans"] = {}
        with self.assertRaisesRegex(RecoveryError, "ORIGINAL_V3_PIN_UNAVAILABLE"):
            inventory(self.dest / "data", without)
        wrong = copy.deepcopy(self.contract)
        directory = next(iter(wrong["synthetic_plans"]))
        wrong["synthetic_plans"][directory][self.rid]["approval"] = "0"*64
        with self.assertRaisesRegex(RecoveryError, "SYNTHETIC_PLAN_HOLD"):
            inventory(self.dest / "data", wrong)
        with sqlite3.connect(self.dest / "data" / "studio.sqlite3") as cx:
            cx.execute("UPDATE v3_spend_reservations SET credential_version='synthetic-pin-1' WHERE attempt_id=?",
                       (V3_ATTEMPT,))
        with self.assertRaisesRegex(RecoveryError, "ORIGINAL_V3_PIN_UNAVAILABLE"):
            inventory(self.dest / "data", self.contract)

    def test_unknown_schema_is_not_a_successful_queue_hold(self):
        # Root queue is already held. A separate child schema rejection
        # must not be masked by the recursive helper's first refusal.
        child = self.fixture.child.root.relative_to(self.fixture.root)
        with sqlite3.connect(self.dest / "data" / child / "studio.sqlite3") as cx:
            cx.execute("CREATE TABLE v3_plan_lineage_future (id TEXT)")
        with self.assertRaisesRegex(RecoveryError, "UNEXPECTED_QUEUE_HOLD"):
            release_compatibility(self.dest / "data", self.contract)


class ActualMediaRestore(unittest.TestCase):
    def test_real_legacy_and_v3_exports_original_receipt_recovery_and_roll_forward(self):
        with tempfile.TemporaryDirectory(prefix="cutline-real-restore-") as tmp, offline_environment() as network:
            root = Path(tmp)
            fixture = Fixture(root / "source", actual_media=True, include_scheduler=True)
            controls = root / "controls"
            create_fixture_controls(controls)
            saved = fixture.snapshot_during_requests(root / "snapshot")
            tail = capture_tail(fixture, root / "snapshot", saved["manifest_sha256"], root / "tail.json")
            restored = root / "restored"
            restore(root / "snapshot", restored, saved["manifest_sha256"], fixture.contract,
                    controls=controls, image_labels=fixture.contract["required_image_labels"])
            reconcile(restored, root / "tail.json", expected_tail=tail, checkpoint_digest=saved["manifest_sha256"],
                      contract=fixture.contract, controls=controls, image_labels=fixture.contract["required_image_labels"])
            compatibility = release_compatibility(restored / "data", fixture.contract)
            self.assertEqual(set(compatibility["hold_reasons"]), {".", "members/" + fixture.member_id})
            self.assertEqual(compatibility["incapable_rollback"], "held")
            checked = verify_exports(restored / "data", fixture.contract)
            self.assertEqual({row["kind"] for row in checked["exports"]}, {"legacy", "v3"})
            self.assertEqual(len(checked["rebuilt"]), 1)
            self.assertEqual(checked["rebuilt"][0]["run_id"], fixture.ids["legacy_completed"])
            self.assertIn(fixture.ids["v3_timing_child"], {row["run_id"] for row in checked["exports"]})
            result = recover_original_operations(restored, fixture, fixture.contract, tail_path=root / "tail.json",
                expected_tail=tail, checkpoint_digest=saved["manifest_sha256"], controls=controls)
            self.assertEqual(result["new_provider_submissions"], 0)
            self.assertEqual(result["legacy_receipt_polls"], 1)
            self.assertEqual(result["v3_receipt_polls"], 1)
            self.assertFalse(result["paid_live_enabled"])
            self.assertEqual(result["uncertain_ceiling_cents"], 10)
            self.assertEqual(network.call_count, 0)
            with read_database(restored / "data" / "studio.sqlite3") as cx:
                self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_sessions").fetchone()[0], 1)
                exported = cx.execute("SELECT run_id,node_id,asset_revision_id FROM v3_nodes WHERE kind='render' AND state='done'").fetchone()
                wrong = cx.execute("SELECT asset_revision_id FROM v3_nodes WHERE kind='timeline' AND state='done'").fetchone()[0]
            with sqlite3.connect(restored / "data" / "studio.sqlite3") as cx:
                child = fixture.ids["v3_timing_child"]
                sources = cx.execute("SELECT node_id,asset_revision_id FROM v3_nodes "
                                     "WHERE run_id=? AND kind='video' ORDER BY node_id", (child,)).fetchall()
                self.assertEqual(len(sources), 2)
                cx.execute("UPDATE v3_nodes SET asset_revision_id=? WHERE run_id=? AND node_id=?",
                           (sources[1][1], child, sources[0][0]))
                cx.execute("UPDATE v3_attempts SET asset_revision_id=? WHERE run_id=? AND node_id=?",
                           (sources[1][1], child, sources[0][0]))
            with self.assertRaisesRegex(RecoveryError, "EXPORT_OWNER_MISMATCH"):
                inventory(restored / "data", fixture.contract)
            with sqlite3.connect(restored / "data" / "studio.sqlite3") as cx:
                for table in ("v3_nodes", "v3_attempts"):
                    cx.execute("UPDATE " + table + " SET asset_revision_id=? WHERE run_id=? AND node_id=?",
                               (sources[0][1], child, sources[0][0]))
                cx.execute("UPDATE v3_nodes SET asset_revision_id=? WHERE run_id=? AND node_id=?", (wrong, exported[0], exported[1]))
            with self.assertRaisesRegex(RecoveryError, "EXPORT_OWNER_MISMATCH"):
                inventory(restored / "data", fixture.contract)


if __name__ == "__main__":
    unittest.main()
