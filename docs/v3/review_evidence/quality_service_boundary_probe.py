"""Independent offline probes for the frozen bcb5751 review service."""
import json
import sqlite3
import unittest
from cutline.v3.execution import canonical, digest_json
from cutline.v3.review_service import ReviewError, SESSION_SECONDS
import test_v3_review_service as service_tests
import test_v3_quality_report as rubric_tests


def replace_bypasses_history_guards(self):
    session = self.viewed(self.session())
    saved = self.submit(session)
    self.assertFalse(saved["quality_accepted"])
    replaced = []
    with self.legacy.tx() as cx:
        recursive = cx.execute("PRAGMA recursive_triggers").fetchone()[0]
        for table in ("v3_review_schema", "v3_review_sessions", "v3_review_evidence", "v3_review_decisions"):
            row = dict(cx.execute("SELECT * FROM " + table + " LIMIT 1").fetchone())
            if table == "v3_review_decisions":
                decision = json.loads(row["decision_json"])
                decision["creative_status"] = "pass"
                decision["quality_accepted"] = True
                row["decision_json"] = canonical(decision)
                row["decision_sha256"] = digest_json(decision)
            cx.execute("INSERT OR REPLACE INTO " + table + " (" + ",".join(row) + ") VALUES ("
                       + ",".join("?" for _ in row) + ")", tuple(row.values()))
            replaced.append(table)
    observed = self.service.session(self.run_id, session["session_id"])
    self.assertTrue(observed["quality_accepted"])
    self.assertEqual(observed["current_creative_status"], "pass")
    self.assertIn("SOURCE_CONTEXT_UNAVAILABLE", observed["review"]["decision"]["holds"])
    self.assertFalse(observed["production_qualified"])
    print(json.dumps({"probe":"sql_replace_history", "recursive_triggers":recursive,
        "replaced":replaced,"quality_accepted":observed["quality_accepted"],
        "holds":observed["review"]["decision"]["holds"],
        "scope":"normal SQLite writer through Store.tx; not a public API bypass"}), flush=True)


def partial_caption_evidence_does_not_certify_entire_export(self):
    self.use_fixture(True)
    session = self.session()
    frames = session["binding"]["context"]["frames"]
    for kind in ("full_playback", "audio_playback"):
        session = self.service.record_evidence(self.run_id, session["session_id"], self.evidence(session, kind))
    for index, (start, end) in enumerate(((0, frames//2), (frames//2, frames))):
        session = self.service.record_evidence(self.run_id, session["session_id"],
            self.evidence(session, "caption_comparison", request_id="part-"+str(index), start=start, end=end))
    decision = self.submit(session)
    caption = next(row for row in decision["review"]["decision"]["dimensions"] if row["dimension"] == "caption_accuracy")
    self.assertEqual((caption["status"], caption["gate_reason"]), ("inconclusive", "CAPTION_COMPARISON_REQUIRED"))
    self.assertFalse(decision["quality_accepted"])
    print(json.dumps({"probe":"partial_caption_records","caption_status":caption["status"],
                      "gate_reason":caption["gate_reason"]}), flush=True)


def expired_evidence_replay_preserves_readable_record(self):
    session = self.session()
    request = self.evidence(session)
    session = self.service.record_evidence(self.run_id, session["session_id"], request)
    self.now += SESSION_SECONDS
    with self.assertRaises(ReviewError) as error:
        self.service.record_evidence(self.run_id, session["session_id"], request)
    self.assertEqual(error.exception.code, "REVIEW_SESSION_EXPIRED")
    observed = self.service.session(self.run_id, session["session_id"])
    self.assertEqual(observed["evidence"], session["evidence"])
    self.assertEqual((observed["state"],observed["hold_reason"]), ("hold","REVIEW_SESSION_EXPIRED"))
    print(json.dumps({"probe":"expired_evidence_replay", "post_code":error.exception.code,
                      "retained_records":len(observed["evidence"])}), flush=True)


service_tests.ReviewServiceTests.test_independent_sql_replace_history_probe = replace_bypasses_history_guards
service_tests.ReviewServiceTests.test_independent_partial_caption_probe = partial_caption_evidence_does_not_certify_entire_export
service_tests.ReviewServiceTests.test_independent_expiry_retrieval_probe = expired_evidence_replay_preserves_readable_record
suite = unittest.TestSuite((
    unittest.defaultTestLoader.loadTestsFromTestCase(service_tests.ReviewServiceTests),
    unittest.defaultTestLoader.loadTestsFromModule(rubric_tests),
))
result = unittest.TextTestRunner(verbosity=2).run(suite)
raise SystemExit(0 if result.wasSuccessful() else 1)
