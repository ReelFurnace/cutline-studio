"""Fresh offline-import correction; authentic saved records are never reinterpreted."""
import copy
import json
import unittest
from unittest.mock import patch

from cutline.v3 import director_journal as journal
from cutline.v3.execution import canonical
from historical_director_policy import pre_executable_policy
from test_v3_director_execution import BridgeFixture
import test_v3_director_journal as fixtures


class DirectorExecutableCorrection(BridgeFixture, unittest.TestCase):
    def setUp(self):
        fixtures.DirectorJournalTests.setUp(self)
        self.setup_bridge()

    def long_narration(self):
        candidate = copy.deepcopy(self.case["candidate"])
        candidate["manifest"]["audio"][0]["text"] = " ".join(f"Beat {n}." for n in range(1, 34))
        return canonical(candidate)

    def submit(self, *responses, request="fresh"):
        return self.post("/api/v3/director/jobs", self.payload(request=request, responses=list(responses)))

    def test_route_keeps_failed_attempt_then_prepares_corrected_result(self):
        raw = self.long_narration()
        job = self.submit(raw, self.raw)
        self.assertEqual((job["state"], len(job["attempts"])), ("valid_draft", 2))
        base = "/api/v3/director/jobs/" + job["job_id"]
        evidence = json.loads(self.call(base + "/evidence")["body"])
        first, second = evidence["attempts"]
        self.assertEqual(first["response"]["text"], raw)
        self.assertEqual(second["response"]["text"], self.raw)
        issues = first["assessment"]["issues"]
        self.assertEqual([(i["code"], i["path"], i["item_id"]) for i in issues],
                         [("UTTERANCE_LIMIT", "$.audio[0].text", "audio_voice")])
        self.assertIn("Split the narration", issues[0]["action"])
        correction = json.loads(second["intent"]["request"]["user_message"])["correction"]
        self.assertEqual((correction["findings"], correction["rejected_candidate"]), (issues, raw))
        self.assertEqual(second["assessment"]["issues"], [])
        plan = self.post(base + "/execution-plans", self.confirmation("prepare-corrected"))
        self.assertTrue(plan["plan_id"])
        self.assertFalse(job["provider_dispatch_authorized"])
        self.assertEqual(job["provider_requests"], 0)
        counts = self.counts()
        with patch.object(journal.OfflineImportedResponses, "__call__", side_effect=AssertionError("no retries")):
            self.assertEqual(self.submit(raw, self.raw)["job_id"], job["job_id"])
            self.assertEqual(self.post(base + "/resume", {})["attempts"], job["attempts"])
        self.assertEqual(self.counts(), counts)
        self.assertEqual((counts["v3_runs"], counts["budget_records"]), (0, 0))

    def test_exhausted_repairable_findings_never_yield_preview_or_purchase(self):
        job = self.submit(self.long_narration(), self.long_narration(), self.long_narration())
        self.assertEqual((job["state"], len(job["attempts"])), ("rejected", 3))
        issues = job["result"]["director_result"]["issues"]
        self.assertEqual([i["code"] for i in issues], ["UTTERANCE_LIMIT", "CORRECTION_EXHAUSTED"])
        self.assertTrue(all(i["action"] for i in issues))
        self.assertFalse(self.bridge.review(job["job_id"])["can_prepare"])
        self.assertEqual((self.counts()["v3_director_responses"], self.counts()["v3_runs"],
                          self.counts()["budget_records"]), (3, 0, 0))

    def test_editable_ordering_hold_never_consumes_a_correction_or_reorders_input(self):
        candidate = copy.deepcopy(self.case["candidate"])
        track = candidate["manifest"]["timeline"]["video"]
        track[0], track[1] = track[1], track[0]
        original = canonical(candidate)
        job = self.submit(original, self.raw)
        self.assertEqual((job["state"], len(job["attempts"])), ("valid_draft", 1))
        self.assertIn("VIDEO_PLACEMENT_ORDER", [i["code"] for i in job["result"]["execution_binding"]["issues"]])
        self.assertFalse(self.bridge.review(job["job_id"])["can_prepare"])
        self.assertEqual(self.service.view(job["job_id"], include_evidence=True)["attempts"][0]["response"]["text"], original)

    def test_intentional_trim_remains_an_editable_draft_not_an_implicit_rewrite(self):
        # Even with a local synth-limit finding, a consciously trimmed draft can
        # stay draft-only rather than consuming correction responses on playback.
        candidate = json.loads(self.long_narration())
        m = candidate["manifest"]
        m["audio"][0]["planned_duration_frames"] += 1
        m["timeline"]["audio"][0]["source_in_frame"] = 1
        job = self.submit(canonical(candidate), self.raw)
        self.assertEqual((job["state"], len(job["attempts"])), ("valid_draft", 1))
        self.assertEqual(job["result"]["director_result"]["manifest"], m)
        binding = job["result"]["execution_binding"]
        self.assertFalse(binding["valid_offline_structure"])
        self.assertIn("SPEECH_TRIM_UNVERIFIED", [i["code"] for i in binding["issues"]])
        self.assertFalse(self.bridge.review(job["job_id"])["can_prepare"])
        self.assertEqual((job["provider_requests"], self.counts()["budget_records"]), (0, 0))

    def test_current_aggregate_work_limit_is_a_bounded_finding_not_spend_authority(self):
        from dataclasses import replace
        from cutline.v3 import plan_assessment
        old = plan_assessment.ENVELOPE
        with patch.object(plan_assessment, "ENVELOPE", replace(old, source_pixel_frames=1)):
            job = self.submit(self.raw, self.raw)
            self.assertEqual((job["state"], len(job["attempts"])), ("rejected", 2))
            issues = job["result"]["director_result"]["issues"]
            self.assertEqual([i["code"] for i in issues], ["PLAN_SOURCE_WORK_LIMIT", "CORRECTION_EXHAUSTED"])
            self.assertEqual(job["pins"]["offline_assessment"],
                             plan_assessment.policy_pin(journal.REGISTRY_VERSION, plan_assessment.ENVELOPE))
            self.assertFalse(self.bridge.review(job["job_id"])["can_prepare"])
        # A changed policy cannot silently reinterpret the old attempts.
        self.assertEqual(self.service.execute(job["job_id"])["state"], "policy_hold")
        self.assertEqual((self.counts()["v3_runs"], self.counts()["budget_records"]), (0, 0))

    def test_original_accepted_rejected_and_queued_snapshots_survive_without_new_assessment(self):
        payloads = [self.payload(request="prior-" + k, responses=inputs) for k, inputs in (
            ("accept", [self.long_narration(), self.raw]), ("reject", ["not a plan"]), ("queue", [self.raw]))]
        with pre_executable_policy(self) as previous:
            old = previous.DirectorJournal(self.store)
            ids = [old.create_job(data)["job_id"] for data in payloads]
            for idx in (0, 1):
                old.execute(ids[idx])
            snapshots = [old.view(i, include_evidence=True) for i in ids]
            self.assertEqual([r["state"] for r in snapshots], ["valid_draft", "rejected", "queued"])
            self.assertEqual(len(snapshots[0]["attempts"]), 1)
        db, counts = self.legacy.db.read_bytes(), self.counts()
        with patch.object(journal.DirectorJournal, "_evaluate", side_effect=AssertionError("no revalidation")), \
             patch.object(journal.OfflineImportedResponses, "__call__", side_effect=AssertionError("no dispatch")):
            for job_id, payload, before in zip(ids, payloads, snapshots):
                self.assertEqual(self.post("/api/v3/director/jobs", payload)["job_id"], job_id)
                base = "/api/v3/director/jobs/" + job_id
                self.assertEqual(self.post(base + "/resume", {})["state"], "policy_hold")
                after = json.loads(self.call(base + "/evidence")["body"])
                for key in ("request", "pins", "attempts", "recorded_outcome", "recorded_result"):
                    self.assertEqual(after[key], before[key], key)
                self.assertFalse(self.bridge.review(job_id)["can_prepare"])
        self.assertEqual(self.counts(), counts)
        self.assertEqual(self.legacy.db.read_bytes(), db)
