"""Host preflight reads real disposable review schemas without application imports."""
import hashlib
import json
import sqlite3
import unittest

from cutline.v3.review_service import ReviewService, _OBJECTS, _sql
import test_release_deploy as release
import test_v3_runtime as runtime


class ReviewHistoryPreflight(unittest.TestCase):
    def setUp(self):
        self.case = runtime.RuntimeTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.service = ReviewService(self.case.store)

    def test_exact_application_schema_matches_reviewed_host_fingerprint(self):
        objects = sorted((name, kind, _sql(sql)) for name, (kind, sql) in _OBJECTS.items())
        self.assertEqual(hashlib.sha256(json.dumps(objects, separators=(",", ":")).encode()).hexdigest(),
                         release.app.REVIEW_SCHEMA_FINGERPRINT)
        before = self.case.legacy.db.read_bytes()
        release.app.assert_idle(self.case.legacy.root, require_contract=True)
        self.assertEqual(self.case.legacy.db.read_bytes(), before)

    def test_supported_review_family_does_not_bypass_live_queue_hold(self):
        self.case.create()
        with self.assertRaisesRegex(RuntimeError, "queued or running"):
            release.app.assert_idle(self.case.legacy.root)

    def test_missing_or_changed_insert_guard_is_refused_intact(self):
        name = "v3_review_decisions_no_replace"
        with self.case.store.tx() as cx:
            cx.execute("DROP TRIGGER " + name)
        with self.assertRaisesRegex(RuntimeError, "review contract"):
            release.app.assert_idle(self.case.legacy.root)
        with self.case.store.tx() as cx:
            cx.execute("CREATE TRIGGER " + name + " BEFORE INSERT ON v3_review_decisions BEGIN SELECT 1; END")
        with self.assertRaisesRegex(RuntimeError, "review contract"):
            release.app.assert_idle(self.case.legacy.root)

    def test_partial_review_table_family_is_not_recreated(self):
        with self.case.store.tx() as cx:
            cx.execute("DROP TABLE v3_review_evidence")
        with self.assertRaisesRegex(RuntimeError, "Incomplete V3 schema"):
            release.app.assert_idle(self.case.legacy.root)
        with self.case.store.tx(False) as cx:
            self.assertIsNone(cx.execute("SELECT name FROM sqlite_master WHERE name='v3_review_evidence'").fetchone())

    def test_unknown_review_object_is_not_silently_accepted(self):
        with self.case.store.tx() as cx:
            cx.execute("CREATE INDEX v3_review_future ON v3_review_sessions(run_id)")
        with self.assertRaisesRegex(RuntimeError, "review contract"):
            release.app.assert_idle(self.case.legacy.root)

    def test_review_prefixed_non_table_without_review_family_is_refused_intact(self):
        with self.case.store.tx() as cx:
            for name in ("v3_review_decisions", "v3_review_evidence", "v3_review_sessions", "v3_review_schema"):
                cx.execute("DROP TABLE " + name)
        definitions = (
            "CREATE VIEW v3_review_future AS SELECT id FROM runs",
            "CREATE INDEX v3_review_future ON runs(topic)",
            "CREATE TRIGGER v3_review_future AFTER INSERT ON runs BEGIN SELECT 1; END",
        )
        for definition in definitions:
            with self.subTest(definition=definition):
                with self.case.store.tx() as cx:
                    cx.execute(definition)
                before = self.case.legacy.db.read_bytes()
                with self.assertRaisesRegex(RuntimeError, "Incomplete V3 review schema"):
                    release.app.assert_idle(self.case.legacy.root)
                self.assertEqual(self.case.legacy.db.read_bytes(), before)
                with self.case.store.tx() as cx:
                    cx.execute("DROP " + definition.split()[1] + " v3_review_future")

    def test_wrong_metadata_contract_or_scope_is_refused_with_original_schema(self):
        trigger = _OBJECTS["v3_review_schema_no_update"][1]
        for field, value in (("contract", "future-review"), ("scope", '{"account_id":"other","workspace_id":"default"}')):
            with self.subTest(field=field):
                with self.case.store.tx() as cx:
                    cx.execute("DROP TRIGGER v3_review_schema_no_update")
                    cx.execute("UPDATE v3_review_schema SET " + field + "=?", (value,))
                    cx.execute(trigger)
                with self.assertRaisesRegex(RuntimeError, "version or workspace"):
                    release.app.assert_idle(self.case.legacy.root)
                with self.case.store.tx() as cx:
                    cx.execute("DROP TRIGGER v3_review_schema_no_update")
                    cx.execute("UPDATE v3_review_schema SET contract=?,scope=?",
                               ("cutline.review-service.v1", self.service.scope_json))
                    cx.execute(trigger)

    def test_retained_review_with_missing_run_is_refused_without_repair(self):
        # Deliberately corrupt fixture, inserted with foreign keys disabled.
        # Host preflight must not infer that retained review history is disposable.
        with sqlite3.connect(self.case.legacy.db) as cx:
            cx.execute("INSERT INTO v3_review_sessions VALUES (?,?,?,?,?,?,?,?)",
                ("review_session_fixture", "missing-run", "fixture-reviewer", "request", "{}", "a" * 64, 1, 2))
        with self.assertRaisesRegex(RuntimeError, "missing owners"):
            release.app.assert_idle(self.case.legacy.root)
        with self.case.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_sessions").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
