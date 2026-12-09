"""Independent persistence probes for corrected durable review history.

The inherited fixture utilities generate disposable local MP4s with sockets
denied. Attestations are simulated; no human quality approval is claimed.
"""
import json
import sqlite3
import unittest

from cutline.v3.execution import canonical, digest_json
from cutline.v3.review_service import ReviewService, SESSION_SECONDS
import test_v3_review_service as fixtures


TABLES = ("v3_review_schema", "v3_review_sessions", "v3_review_evidence", "v3_review_decisions")


@unittest.skipIf(getattr(fixtures.ReviewServiceTests, "__unittest_skip__", False),
                 getattr(fixtures.ReviewServiceTests, "__unittest_skip_why__", "Actual local media tools required"))
class ReviewCorrectionTests(unittest.TestCase):
    # Reuse actual artifact generation and request helpers, without inheriting
    # the implementation author's tests or duplicating their assertions.
    setUpClass = classmethod(fixtures.ReviewServiceTests.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.ReviewServiceTests.tearDownClass.__func__)
    setUp = fixtures.ReviewServiceTests.setUp
    use_fixture = fixtures.ReviewServiceTests.use_fixture
    session = fixtures.ReviewServiceTests.session
    evidence = fixtures.ReviewServiceTests.evidence
    viewed = fixtures.ReviewServiceTests.viewed
    ratings = fixtures.ReviewServiceTests.ratings
    submit = fixtures.ReviewServiceTests.submit
    error = fixtures.ReviewServiceTests.error

    def snapshot(self):
        with self.legacy.tx(False) as cx:
            self.assertEqual(cx.execute("PRAGMA recursive_triggers").fetchone()[0], 0)
            return {table: [dict(row) for row in cx.execute(
                "SELECT rowid AS physical_rowid,* FROM " + table + " ORDER BY rowid")]
                for table in TABLES}

    def schema(self):
        with self.legacy.tx(False) as cx:
            return [tuple(row) for row in cx.execute(
                "SELECT name,type,sql FROM sqlite_master WHERE name GLOB 'v3_review_*' ORDER BY name")]

    @staticmethod
    def insert(cx, table, row, command="INSERT OR REPLACE"):
        cx.execute(command + " INTO " + table + " (" + ",".join(row) + ") VALUES (" +
                   ",".join("?" for _ in row) + ")", tuple(row.values()))

    def blocked_insert(self, table, row):
        before, schema = self.snapshot(), self.schema()
        for command in ("INSERT OR REPLACE", "REPLACE"):
            with self.subTest(command=command, table=table):
                # Catch inside the transaction: assert the failing statement
                # itself leaves history intact, not merely outer rollback.
                with self.legacy.tx() as cx:
                    with self.assertRaisesRegex(sqlite3.IntegrityError, "Review history cannot be replaced"):
                        self.insert(cx, table, row, command)
                    self.assertEqual(cx.execute("SELECT 1").fetchone()[0], 1)
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(self.schema(), schema)

    def corrupt_row(self, table, row_id, fields):
        """Model a damaged restored DB, then restore the exact trigger SQL.

        This is separate from the ordinary-writer collision probes. Application
        endpoints do not provide arbitrary SQL or permission to alter guards.
        """
        with self.legacy.tx() as cx:
            name = table + "_no_update"
            guard = cx.execute("SELECT sql FROM sqlite_master WHERE name=?", (name,)).fetchone()[0]
            cx.execute("DROP TRIGGER " + name)
            cx.execute("UPDATE " + table + " SET " + ",".join(key + "=?" for key in fields) + " WHERE id=?",
                       (*fields.values(), row_id))
            cx.execute(guard)

    def assert_history_hold(self, session, request):
        for function, arguments in (
            (self.service.session, (self.run_id, session["session_id"])),
            (self.service.history, (self.run_id,)),
            (self.service.submit, (self.run_id, session["session_id"], request)),
        ):
            with self.subTest(operation=function.__name__):
                self.error("REVIEW_HISTORY_HOLD", function, *arguments)

    def test_original_four_table_replacement_probe_now_refused_with_guards_unchanged(self):
        session = self.viewed(self.session())
        request = self.ratings(session)
        saved = self.submit(session, request)
        before = self.snapshot()
        for table in TABLES:
            row = {key: value for key, value in before[table][0].items() if key != "physical_rowid"}
            if table == "v3_review_decisions":
                forged = json.loads(row["decision_json"])
                forged.update(creative_status="pass", quality_accepted=True)
                row.update(decision_json=canonical(forged), decision_sha256=digest_json(forged))
            self.blocked_insert(table, row)
        same_session = self.session()
        self.assertEqual(same_session["session_id"], session["session_id"])
        self.assertTrue(same_session["replayed"])
        same_evidence = self.service.record_evidence(
            self.run_id, session["session_id"], self.evidence(session))
        self.assertEqual(same_evidence["evidence"], session["evidence"])
        self.assertTrue(same_evidence["replayed"])
        replay = self.submit(session, request)
        self.assertEqual(replay["review"], saved["review"])
        self.assertTrue(replay["replayed"])
        self.assertFalse(replay["quality_accepted"])
        self.assertIn("SOURCE_CONTEXT_UNAVAILABLE", replay["review"]["decision"]["holds"])
        self.assertIn("SYNTHETIC_MEDIA_ONLY", replay["review"]["decision"]["holds"])
        self.assertEqual(self.snapshot(), before)
        fresh = self.session("fresh-after-raw-sql-attacks")
        self.assertNotEqual(fresh["session_id"], session["session_id"])

    def test_one_replacement_cannot_delete_two_rows_via_primary_and_alternate_unique_keys(self):
        for request_id in ("first", "second"):
            self.submit(self.viewed(self.session(request_id)))
        for table in TABLES[1:]:
            rows = self.snapshot()[table]
            first = rows[0]
            second = next(row for row in rows if row["id"] != first["id"] and
                (table != "v3_review_evidence" or row["session_id"] != first["session_id"]))
            hybrid = {key: value for key, value in first.items() if key != "physical_rowid"}
            if table == "v3_review_sessions":
                for key in ("run_id", "principal_id", "request_id"):
                    hybrid[key] = second[key]
            elif table == "v3_review_evidence":
                for key in ("session_id", "request_id"):
                    hybrid[key] = second[key]
            else:
                hybrid["session_id"] = second["session_id"]
            self.assertNotEqual(hybrid["id"], second["id"])
            self.blocked_insert(table, hybrid)

    def test_physical_rowid_aliases_cannot_bypass_noncolliding_logical_keys(self):
        self.submit(self.viewed(self.session()))
        unused = self.session("unused-for-physical-key-probes")
        for table in TABLES[1:]:
            row = self.snapshot()[table][0]
            for alias in ("rowid", "_rowid_", "oid"):
                with self.subTest(table=table, alias=alias):
                    forged = {key: value for key, value in row.items() if key != "physical_rowid"}
                    forged.update(id="new-physical-probe-" + alias, request_id="new-request-" + alias)
                    if table != "v3_review_sessions":
                        forged["session_id"] = unused["session_id"]
                    forged[alias] = row["physical_rowid"]
                    self.blocked_insert(table, forged)

    def test_later_collision_rolls_back_entire_multirow_statement_without_resetting_transaction(self):
        self.submit(self.viewed(self.session()))
        unused = self.session("unused-for-multirow-probe")
        for table in TABLES[1:]:
            before = self.snapshot()
            original = {key: value for key, value in before[table][0].items() if key != "physical_rowid"}
            new = dict(original, id="new-multirow-record", request_id="new-multirow-request")
            if table != "v3_review_sessions":
                new["session_id"] = unused["session_id"]
            # Check the original statement's atomicity, while the connection
            # remains usable and its enclosing transaction is allowed to commit.
            with self.legacy.tx() as cx:
                columns, placeholders = ",".join(original), ",".join("?" for _ in original)
                with self.assertRaisesRegex(sqlite3.IntegrityError, "Review history cannot be replaced"):
                    cx.execute("INSERT OR REPLACE INTO " + table + " (" + columns + ") VALUES (" +
                               placeholders + "),(" + placeholders + ")", (*new.values(), *original.values()))
                self.assertIsNone(cx.execute("SELECT 1 FROM " + table + " WHERE id=?", (new["id"],)).fetchone())
            self.assertEqual(self.snapshot(), before)
        fresh = self.viewed(self.session("normal-after-multirow-refusal"))
        self.assertEqual(self.submit(fresh)["state"], "submitted")

    def test_saved_acceptance_cannot_be_forged_with_new_decision_or_binding_checksums(self):
        session = self.viewed(self.session())
        request = self.ratings(session)
        self.submit(session, request)
        before, schema = self.snapshot(), self.schema()
        decision_row = before["v3_review_decisions"][0]
        session_row = before["v3_review_sessions"][0]
        forged = json.loads(decision_row["decision_json"])
        forged.update(creative_status="pass", quality_accepted=True, production_qualified=True)
        for change_binding in (False, True):
            with self.subTest(change_binding=change_binding):
                self.corrupt_row("v3_review_decisions", decision_row["id"], {
                    "decision_json": canonical(forged), "decision_sha256": digest_json(forged)})
                if change_binding:
                    binding = json.loads(session_row["binding_json"])
                    binding["factual_intent"] = "fiction"
                    binding["context"].update(nonfiction=False, source_map_complete=True)
                    binding["holds"] = []
                    self.corrupt_row("v3_review_sessions", session_row["id"], {
                        "binding_json": canonical(binding), "binding_sha256": digest_json(binding)})
                self.assertEqual(self.schema(), schema)
                self.assert_history_hold(session, request)
        with self.legacy.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

    def test_changed_evidence_with_new_checksum_cannot_retain_old_passing_dimensions(self):
        session = self.viewed(self.session())
        request = self.ratings(session)
        before = self.submit(session, request)
        passed = next(row for row in before["review"]["decision"]["dimensions"] if row["dimension"] == "motion_intent")
        self.assertEqual(passed["status"], "pass")
        evidence = next(row for row in self.snapshot()["v3_review_evidence"]
                        if json.loads(row["document_json"])["kind"] == "full_playback")
        altered = json.loads(evidence["document_json"])
        altered.update(kind="temporal_segment", end_frame=1)
        original_request = self.evidence(session)
        original_request.update(kind="temporal_segment", end_frame=1)
        self.corrupt_row("v3_review_evidence", evidence["id"], {
            "document_json": canonical(altered), "document_sha256": digest_json(altered),
            "request_digest": digest_json(original_request)})
        self.assert_history_hold(session, request)

    def test_old_populated_schema_without_any_insert_guards_is_held_and_never_reset(self):
        session = self.viewed(self.session())
        self.submit(session)
        with self.legacy.tx() as cx:
            for table in TABLES:
                cx.execute("DROP TRIGGER " + table + "_no_replace")
        before, schema = self.snapshot(), self.schema()
        self.error("REVIEW_SCHEMA_HOLD", ReviewService, self.store)
        self.error("REVIEW_SCHEMA_HOLD", self.service.session, self.run_id, session["session_id"])
        self.error("REVIEW_SCHEMA_HOLD", self.service.history, self.run_id)
        self.error("REVIEW_SCHEMA_HOLD", self.service.submit, self.run_id, session["session_id"], self.ratings(session))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.schema(), schema)

    def test_prior_partial_caption_probe_still_requires_complete_comparison(self):
        self.use_fixture(True)
        session = self.session()
        frames = session["binding"]["context"]["frames"]
        for kind in ("full_playback", "audio_playback"):
            session = self.service.record_evidence(self.run_id, session["session_id"], self.evidence(session, kind))
        for index, (start, end) in enumerate(((0, frames // 2), (frames // 2, frames))):
            session = self.service.record_evidence(self.run_id, session["session_id"], self.evidence(
                session, "caption_comparison", request_id="partial-" + str(index), start=start, end=end))
        decision = self.submit(session)
        caption = next(row for row in decision["review"]["decision"]["dimensions"] if row["dimension"] == "caption_accuracy")
        self.assertEqual((caption["status"], caption["gate_reason"]), ("inconclusive", "CAPTION_COMPARISON_REQUIRED"))
        self.assertFalse(decision["quality_accepted"])

    def test_prior_expired_evidence_probe_preserves_saved_record_and_refuses_write(self):
        session = self.session()
        request = self.evidence(session)
        session = self.service.record_evidence(self.run_id, session["session_id"], request)
        self.now += SESSION_SECONDS
        self.error("REVIEW_SESSION_EXPIRED", self.service.record_evidence, self.run_id, session["session_id"], request)
        observed = self.service.session(self.run_id, session["session_id"])
        self.assertEqual(observed["evidence"], session["evidence"])
        self.assertEqual((observed["state"], observed["hold_reason"]), ("hold", "REVIEW_SESSION_EXPIRED"))
        self.assertFalse(observed["quality_accepted"])


if __name__ == "__main__":
    unittest.main()
