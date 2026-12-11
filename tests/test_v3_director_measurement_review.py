"""Independent offline coverage of director-only measurement provenance.

Actual journal and authenticated WSGI entry points use disposable workspaces.
Historical accepted/queued jobs retain the exact pre-correction director and
compiler source bytes; imported fixtures do not establish live model quality.
"""
from contextlib import contextmanager
import copy
import hashlib
import importlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from cutline.v3 import director_journal as journal
from cutline.v3.api import API_VERSION
from cutline.v3.director_execution import DirectorExecution, LineageError
from cutline.v3.execution import canonical
from historical_director_policy import predecessor_director_policy
import test_v3_director_journal as fixtures


class DirectorMeasurementReview(unittest.TestCase):
    setUp = fixtures.DirectorJournalTests.setUp
    context = fixtures.DirectorJournalTests.context
    payload = fixtures.DirectorJournalTests.payload
    job = fixtures.DirectorJournalTests.job
    call = fixtures.DirectorJournalTests.call
    counts = fixtures.DirectorJournalTests.counts

    def spoofed(self):
        candidate = copy.deepcopy(self.case["candidate"])
        candidate["manifest"]["audio"][0]["planned_duration_frames"] = 600
        candidate["manifest"]["audio"][0]["measured_duration_frames"] = 720
        return canonical(candidate)

    @contextmanager
    def original_policy(self):
        with predecessor_director_policy(self) as (old_director, old_execution):
            def compile_original(payload, *, capabilities, scope):
                # The source-bound compiler has its own frozen scope class.
                # Adapt only that trusted fixture identity, not the manifest.
                return old_execution.compile_execution(payload,
                    capabilities=capabilities,
                    scope=old_execution.TrustedScope(**scope.to_dict()))

            old_journal = importlib.import_module("cutline.v3.director_journal")
            with patch.object(old_journal, "compile_execution", compile_original), \
                    patch.object(self, "service", old_journal.DirectorJournal(self.store)):
                yield old_director, old_execution

    def test_authenticated_import_rejects_spoof_and_retains_original_evidence(self):
        raw = self.spoofed()
        body = {"api_version": API_VERSION, **self.payload(responses=[raw])}
        original, calls = journal.OfflineImportedResponses.__call__, []

        def counted(source, request):
            calls.append(request.attempt)
            return original(source, request)

        with patch.object(journal.OfflineImportedResponses, "__call__", counted):
            status, _, result = self.call("/api/v3/director/jobs", data=body)
        self.assertEqual(status, 201, result)
        self.assertEqual(result["state"], "rejected")
        self.assertEqual(calls, [1])
        issues = result["result"]["director_result"]["issues"]
        self.assertIn(("UNTRUSTED_AUDIO_MEASUREMENT", "$.manifest.audio[0].measured_duration_frames"),
                      [(issue["code"], issue["path"]) for issue in issues])
        route = "/api/v3/director/jobs/" + result["job_id"]
        status, _, evidence = self.call(route + "/evidence")
        self.assertEqual(status, 200)
        self.assertEqual(evidence["attempts"][0]["response"]["text"], raw)
        self.assertEqual(evidence["attempts"][0]["response"]["sha256"], hashlib.sha256(raw.encode()).hexdigest())
        counts = self.counts()
        with patch.object(journal.OfflineImportedResponses, "__call__", side_effect=AssertionError("No retry")):
            status, _, replay = self.call("/api/v3/director/jobs", data=body)
            self.assertEqual(status, 200)
            self.assertEqual(replay["job_id"], result["job_id"])
            self.assertEqual(self.call(route + "/resume", data={"api_version": API_VERSION})[2]["state"], "rejected")
        self.assertEqual(self.counts(), counts)
        self.assertEqual((counts["v3_runs"], counts["budget_records"]), (0, 0))

    def test_explicit_correction_retains_both_assessments_without_dispatch(self):
        raw = self.spoofed()
        body = {"api_version": API_VERSION, **self.payload(responses=[raw, self.raw])}
        status, _, result = self.call("/api/v3/director/jobs", data=body)
        self.assertEqual(status, 201, result)
        self.assertEqual(result["state"], "valid_draft", result)
        status, _, evidence = self.call("/api/v3/director/jobs/" + result["job_id"] + "/evidence")
        self.assertEqual(status, 200)
        self.assertEqual(len(evidence["attempts"]), 2)
        first, second = evidence["attempts"]
        self.assertEqual(first["response"]["text"], raw)
        self.assertIn("UNTRUSTED_AUDIO_MEASUREMENT", [i["code"] for i in first["assessment"]["issues"]])
        self.assertEqual(second["response"]["text"], self.raw)
        self.assertEqual(second["assessment"]["issues"], [])
        correction = json.loads(second["intent"]["request"]["user_message"])["correction"]
        self.assertEqual(correction["rejected_candidate"], raw)
        self.assertIsNone(result["result"]["director_result"]["manifest"]["audio"][0]["measured_duration_frames"])
        self.assertFalse(result["provider_dispatch_authorized"])
        self.assertEqual(result["provider_requests"], 0)
        self.assertEqual((self.counts()["v3_runs"], self.counts()["budget_records"]), (0, 0))

    def test_original_accepted_and_queued_jobs_stay_readable_without_reassessment(self):
        bridge = DirectorExecution(self.store)
        raw = self.spoofed()
        with self.original_policy() as (old_director, old_execution):
            queued = self.job(request="old-queued", responses=[raw])
            accepted_payload = self.payload(request="old-accepted", responses=[raw])
            accepted = self.service.create_job(accepted_payload)["job_id"]
            self.assertEqual(self.service.execute(accepted)["state"], "valid_draft")
            previous = self.service.view(accepted, include_evidence=True)
            pins = previous["pins"]
            self.assertEqual(pins["prompt_version"], "cutline.director.v3.1")
            self.assertEqual(pins["implementation_sha256"]["cutline.v3.director"],
                             hashlib.sha256(Path(old_director.__file__).read_bytes()).hexdigest())
            self.assertEqual(pins["implementation_sha256"]["cutline.v3.execution"],
                             hashlib.sha256(Path(old_execution.__file__).read_bytes()).hexdigest())
            self.assertEqual(self.service.view(queued)["state"], "queued")
        before, counts = self.legacy.db.read_bytes(), self.counts()
        with patch.object(journal.OfflineImportedResponses, "__call__", side_effect=AssertionError("No old-policy retry")):
            for job_id in (queued, accepted):
                self.assertEqual(self.service.execute(job_id)["state"], "policy_hold")
            current = self.service.view(accepted, include_evidence=True)
            self.assertEqual(self.service.create_job(accepted_payload), {"job_id": accepted, "replayed": True})
        self.assertIsNone(current["result"])
        self.assertEqual(current["recorded_outcome"], "valid_draft")
        self.assertEqual(current["recorded_result"], previous["recorded_result"])
        self.assertEqual(current["attempts"], previous["attempts"])
        self.assertEqual(current["pins"], pins)
        with self.assertRaises(LineageError) as held:
            bridge.prepare(accepted, {"request_id": "after-policy-change", "confirmed_offline": True})
        self.assertEqual(held.exception.code, "LINEAGE_RESULT_NOT_READY")
        self.assertEqual(self.counts(), counts)
        self.assertEqual(self.legacy.db.read_bytes(), before)

    def test_original_policy_loader_restores_package_and_imports_on_both_exits(self):
        package = importlib.import_module("cutline.v3")
        originals = {name: importlib.import_module("cutline.v3." + name) for name in ("director", "execution", "director_journal")}
        attributes = {name: getattr(package, name) for name in originals}
        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted):
                try:
                    with predecessor_director_policy(self) as (old_director, old_execution):
                        for name, module in (("director", old_director), ("execution", old_execution)):
                            self.assertIs(sys.modules["cutline.v3." + name], module)
                            self.assertIs(getattr(package, name), module)
                            self.assertIsNot(module, originals[name])
                            self.assertEqual(module.__name__, "cutline.v3." + name)
                        if interrupted:
                            raise RuntimeError("controlled fixture exit")
                except RuntimeError as error:
                    self.assertTrue(interrupted)
                    self.assertEqual(str(error), "controlled fixture exit")
                for name in originals:
                    self.assertIs(sys.modules["cutline.v3." + name], originals[name])
                    self.assertIs(getattr(package, name), attributes[name])


if __name__ == "__main__":
    unittest.main()
