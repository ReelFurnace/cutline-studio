"""Independent ordinary read/replay checks through the real authenticated API."""
import copy
import unittest
from unittest.mock import patch

from cutline.v3 import director_journal as journal
from cutline.v3.api import API_VERSION
import test_v3_director_journal as fixture


class DirectorJournalReadReview(unittest.TestCase):
    setUp = fixture.DirectorJournalTests.setUp
    context = fixture.DirectorJournalTests.context
    payload = fixture.DirectorJournalTests.payload
    job = fixture.DirectorJournalTests.job
    call = fixture.DirectorJournalTests.call
    counts = fixture.DirectorJournalTests.counts

    def test_authenticated_reads_preserve_an_unmatched_intent(self):
        job_id = self.job()
        with patch.object(journal.OfflineImportedResponses, "__call__", side_effect=SystemExit("fixture stopped after intent")):
            with self.assertRaises(SystemExit):
                self.service.execute(job_id)
        before = self.counts()
        self.assertEqual(before["v3_director_intents"], 1)
        self.assertEqual(before["v3_director_responses"], 0)
        with patch.object(journal.OfflineImportedResponses, "__call__", side_effect=AssertionError("Read/replay must not repeat an intent")) as source:
            for suffix in ("", "/evidence", ""):
                status, headers, value = self.call("/api/v3/director/jobs/" + job_id + suffix)
                self.assertEqual(status, 200, value)
                self.assertIn("no-store", headers["Cache-Control"])
                self.assertEqual(value["state"], "uncertain")
                self.assertEqual(len(value["attempts"]), 1)
                self.assertFalse(value["attempts"][0]["response_recorded"])
            status, _, value = self.call("/api/v3/director/jobs/" + job_id + "/resume", data={"api_version": API_VERSION})
            self.assertEqual(status, 200, value)
            self.assertEqual(value["state"], "uncertain")
            source.assert_not_called()
        self.assertEqual(before, self.counts())

    def test_api_replay_after_policy_change_retains_historical_evidence(self):
        payload = self.payload()
        job_id = self.service.create_job(payload)["job_id"]
        accepted = self.service.execute(job_id)
        self.assertEqual(accepted["state"], "valid_draft")
        before = self.counts()
        changed = copy.deepcopy(journal._pins())
        changed["policy"] = "fixture-next-policy"
        with patch.object(journal, "_pins", return_value=changed), patch.object(
                journal.OfflineImportedResponses, "__call__", side_effect=AssertionError("Policy hold must not invoke a source")) as source:
            status, _, value = self.call("/api/v3/director/jobs", data={"api_version": API_VERSION, **payload})
            self.assertEqual(status, 200, value)
            self.assertEqual(value["job_id"], job_id)
            self.assertTrue(value["replayed"])
            self.assertEqual(value["state"], "policy_hold")
            self.assertIsNone(value["result"])
            status, _, evidence = self.call("/api/v3/director/jobs/" + job_id + "/evidence")
            self.assertEqual(status, 200, evidence)
            self.assertEqual(evidence["recorded_result"], accepted["result"])
            self.assertEqual(evidence["source_context_sha256"], accepted["source_context_sha256"])
            self.assertEqual(evidence["response_provenance"], "caller_supplied")
            self.assertFalse(evidence["provider_dispatch_authorized"])
            source.assert_not_called()
        self.assertEqual(before, self.counts())
        self.assertEqual(before["v3_runs"], 0)
        self.assertEqual(before["budget_records"], 0)


if __name__ == "__main__":
    unittest.main()
