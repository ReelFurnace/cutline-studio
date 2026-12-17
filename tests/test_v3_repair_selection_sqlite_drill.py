from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from cutline.v3.continuity import ContinuityError
from cutline.v3.continuity_review_projection import HistoricalReviewPin, SelectedRepairReview
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.repair_selection_journal import (
    EMPTY_SELECTION_VERSION, RepairSelectionKey, event_document, prepare_clear, prepare_select,
)
from cutline.v3.repair_selection_sqlite_drill import (
    APPLICATION_ID, _SCHEMA, SyntheticRepairSelectionJournal,
)


class RepairSelectionSQLiteDrillTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "synthetic-selection.sqlite3"
        self.key = RepairSelectionKey(TrustedScope("fixture_owner", "fixture_workspace"),
                                      "reviewer_" + "1" * 64, "repair_edit_" + "2" * 32)
        prior = HistoricalReviewPin("00000000-0000-0000-0000-000000000001",
                                    "review_session_" + "3" * 32, "review_" + "4" * 32,
                                    "5" * 64, "6" * 64, "asset_" + "7" * 32, "8" * 64)
        self.choice = SelectedRepairReview("asset_" + "9" * 32, "a" * 64,
                                           "asset_" + "b" * 32, None, prior)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as cx:
            self.provision(cx)

    def provision(self, cx, *, raw_key=None):
        cx.execute("BEGIN IMMEDIATE")
        cx.execute(f"PRAGMA main.application_id={APPLICATION_ID}")
        for statement in _SCHEMA.values():
            cx.execute(statement)
        cx.execute("INSERT INTO repair_drill_identity VALUES (1,?)",
                   (canonical(asdict(self.key)) if raw_key is None else raw_key,))
        cx.execute("INSERT INTO repair_drill_head VALUES (1,0,NULL)")
        cx.commit()

    def connect(self):
        return sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=10, isolation_level=None)

    def select(self, head=None):
        return prepare_select(self.key, head=head,
                              expected=EMPTY_SELECTION_VERSION if head is None else head.version,
                              selected=self.choice)

    def test_two_independent_writers_have_exactly_one_successor(self):
        barrier = Barrier(2, timeout=10)
        commands = [self.select(), prepare_clear(self.key, head=None, expected=EMPTY_SELECTION_VERSION)]

        def compete(candidate):
            with closing(self.connect()) as cx:
                journal = SyntheticRepairSelectionJournal(cx, key=self.key)
                self.assertIsNone(journal.load_head(expected=EMPTY_SELECTION_VERSION))
                barrier.wait()
                try:
                    return journal.append(candidate)
                except ContinuityError as err:
                    return err.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(compete, commands)
        self.assertEqual([x for x in (first, second) if type(x) is str], ["REPAIR_SELECTION_STALE"])
        winner = first if type(first) is not str else second
        with closing(self.connect()) as reopened:
            bound = SyntheticRepairSelectionJournal(reopened, key=self.key)
            head = bound.load_head(expected=winner)
            self.assertIn(head, commands)
            self.assertEqual(reopened.execute("SELECT count(*) FROM repair_drill_events").fetchone(), (1,))

    def test_reopen_clear_aba_and_exact_replay_never_append_again(self):
        first = self.select()
        with closing(self.connect()) as cx:
            journal = SyntheticRepairSelectionJournal(cx, key=self.key)
            self.assertEqual(journal.append(first), first.version)
        second = prepare_clear(self.key, head=first, expected=first.version)
        with closing(self.connect()) as cx:
            journal = SyntheticRepairSelectionJournal(cx, key=self.key)
            self.assertEqual(journal.load_head(expected=first.version), first)
            journal.append(second)
            third = self.select(second)
            journal.append(third)
            for stale in (first, second, third):
                with self.assertRaises(ContinuityError) as error:
                    journal.append(stale)
                self.assertEqual(error.exception.code, "REPAIR_SELECTION_STALE")
            with self.assertRaises(ContinuityError):
                journal.load_head(expected=first.version)
            self.assertEqual(journal.load_head(expected=third.version), third)
            self.assertEqual(cx.execute("SELECT count(*) FROM repair_drill_events").fetchone(), (3,))

    def test_owner_and_unprovisioned_database_hold_without_install(self):
        other = replace(self.key, scope=TrustedScope("wrong_owner", self.key.scope.workspace_id))
        with closing(self.connect()) as cx:
            for request in (other,
                            replace(self.key, principal_id="reviewer_" + "0" * 64),
                            replace(self.key, edit_id="repair_edit_" + "0" * 32)):
                with self.assertRaises(ContinuityError) as error:
                    SyntheticRepairSelectionJournal(cx, key=request).load_head()
                self.assertEqual(error.exception.code, "REPAIR_DRILL_SCOPE")
            self.assertIsNone(SyntheticRepairSelectionJournal(cx, key=self.key).load_head())
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as cx:
            with self.assertRaises(ContinuityError) as error:
                SyntheticRepairSelectionJournal(cx, key=self.key).append(self.select())
            self.assertEqual(error.exception.code, "REPAIR_DRILL_SCHEMA")
            self.assertEqual(cx.execute("SELECT count(*) FROM sqlite_schema").fetchone(), (0,))

    def assert_empty_head(self, cx):
        self.assertEqual(cx.execute("SELECT generation,event_sha256 FROM repair_drill_head").fetchone(), (0, None))
        self.assertEqual(cx.execute("SELECT count(*) FROM repair_drill_events").fetchone(), (0,))
        self.assertFalse(cx.in_transaction)

    def test_correct_marker_does_not_allow_extra_missing_or_temp_schema(self):
        candidate = self.select()
        for altered in ("CREATE INDEX unexpected ON repair_drill_events(document_json)",
                        "DROP TRIGGER repair_drill_events_no_update",
                        "CREATE TEMP TABLE repair_drill_events (unrelated TEXT)"):
            with self.subTest(altered=altered), closing(sqlite3.connect(":memory:", isolation_level=None)) as cx:
                self.provision(cx)
                cx.execute(altered)
                self.assertEqual(cx.execute("PRAGMA main.application_id").fetchone(), (APPLICATION_ID,))
                journal = SyntheticRepairSelectionJournal(cx, key=self.key)
                with self.assertRaises(ContinuityError) as error:
                    journal.append(candidate)
                self.assertEqual(error.exception.code, "REPAIR_DRILL_SCHEMA")
                # Explicit main qualifier because the temp case shadows the name.
                self.assertEqual(cx.execute("SELECT count(*) FROM main.repair_drill_events").fetchone(), (0,))
                self.assertEqual(cx.execute("SELECT generation FROM main.repair_drill_head").fetchone(), (0,))
                self.assertFalse(cx.in_transaction)

    def test_unsafe_connection_settings_never_advance_head(self):
        for pragma in ("writable_schema", "ignore_check_constraints"):
            with self.subTest(pragma=pragma), closing(self.connect()) as cx:
                cx.execute(f"PRAGMA {pragma}=ON")
                self.assertEqual(cx.execute(f"PRAGMA {pragma}").fetchone(), (1,))
                journal = SyntheticRepairSelectionJournal(cx, key=self.key)
                with self.assertRaises(ContinuityError) as error:
                    journal.append(self.select())
                self.assertEqual(error.exception.code, "REPAIR_DRILL_CONNECTION")
                self.assert_empty_head(cx)

    def test_oversized_or_nontext_identity_never_advances_head(self):
        for raw in ("x" * (1024 * 1024), sqlite3.Binary(b"not-a-text-identity")):
            with closing(sqlite3.connect(":memory:", isolation_level=None)) as cx:
                self.provision(cx, raw_key=raw)
                journal = SyntheticRepairSelectionJournal(cx, key=self.key)
                with self.assertRaises(ContinuityError) as error:
                    journal.append(self.select())
                self.assertEqual(error.exception.code, "REPAIR_DRILL_SCOPE")
                self.assert_empty_head(cx)

    def test_oversized_or_nontext_head_and_history_fail_closed(self):
        selected = self.select()
        digest = selected.version.event_sha256
        raw = canonical(event_document(selected))
        oversized = "x" * (1024 * 1024)
        not_text = sqlite3.Binary(b"bad")
        for head_sha, event_sha, content in (
            (oversized, digest, raw), (not_text, digest, raw),
            (digest, oversized, raw), (digest, not_text, raw),
            (digest, digest, oversized), (digest, digest, not_text),
        ):
            with closing(sqlite3.connect(":memory:", isolation_level=None)) as cx:
                self.provision(cx)
                cx.execute("UPDATE repair_drill_head SET generation=1,event_sha256=?", (head_sha,))
                cx.execute("INSERT INTO repair_drill_events VALUES (1,?,?)", (event_sha, content))
                journal = SyntheticRepairSelectionJournal(cx, key=self.key)
                with self.assertRaises(ContinuityError) as invalid:
                    journal.append(self.select(selected))
                self.assertEqual(invalid.exception.code, "REPAIR_DRILL_HISTORY_HOLD")
                self.assertEqual(cx.execute("SELECT generation FROM repair_drill_head").fetchone(), (1,))
                self.assertEqual(cx.execute("SELECT count(*) FROM repair_drill_events").fetchone(), (1,))
                self.assertFalse(cx.in_transaction)

    def test_malformed_history_and_head_mismatch_both_hold(self):
        selected = self.select()
        with closing(self.connect()) as cx:
            journal = SyntheticRepairSelectionJournal(cx, key=self.key)
            # Simulate tampering from outside the cooperating writer; the raw
            # statement is confined to this fixture's explicitly synthetic DB.
            cx.execute("INSERT INTO repair_drill_events VALUES (?,?,?)",
                       (1, selected.version.event_sha256, canonical(event_document(selected)) + " "))
            with self.assertRaises(ContinuityError) as mismatch:
                journal.load_head()
            self.assertEqual(mismatch.exception.code, "REPAIR_DRILL_HISTORY_HOLD")
            cx.execute("UPDATE repair_drill_head SET generation=1,event_sha256=?",
                       (selected.version.event_sha256,))
            with self.assertRaises(ContinuityError) as invalid:
                journal.load_head()
            self.assertEqual(invalid.exception.code, "REPAIR_DRILL_HISTORY_HOLD")
            with self.assertRaises(sqlite3.IntegrityError):
                cx.execute("DELETE FROM repair_drill_events")

    def test_failed_append_rolls_back_both_event_and_head(self):
        selected = self.select()
        with closing(self.connect()) as cx:
            journal = SyntheticRepairSelectionJournal(cx, key=self.key)
            denied = False

            def reject_head_update(action, arg1, arg2, db, trigger):
                nonlocal denied
                if action == sqlite3.SQLITE_UPDATE and arg1 == "repair_drill_head":
                    denied = True
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            cx.set_authorizer(reject_head_update)
            try:
                with self.assertRaises(ContinuityError) as error:
                    journal.append(selected)
                self.assertTrue(denied)
                self.assertEqual(error.exception.code, "REPAIR_DRILL_STORAGE_HOLD")
            finally:
                cx.set_authorizer(None)
            self.assertIsNone(journal.load_head(expected=EMPTY_SELECTION_VERSION))
            self.assertEqual(cx.execute("SELECT count(*) FROM repair_drill_events").fetchone(), (0,))
            self.assertEqual(journal.append(selected), selected.version)
