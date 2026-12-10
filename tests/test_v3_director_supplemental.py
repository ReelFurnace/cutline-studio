"""Supplemental authored timing shape at the real offline saved-plan boundary.

Sockets are denied by the inherited fixture setup. Planned frame placements are
not acoustic measurements, generated provider outputs, or creative approval.
"""
import copy
import hashlib
import json
from pathlib import Path
import unittest

from cutline.v3.execution import canonical, digest_json
from cutline.v3.api import API_VERSION
from historical_director_policy import predecessor_director_policy
from test_v3_director import RecordingModel, profiles
from cutline.v3.director import plan_draft
import test_v3_director_benchmark as benchmark
from test_v3_director_execution import BridgeFixture
import test_v3_director_journal as journal

FIXTURES = Path(__file__).parent / "fixtures" / "v3_director"
SUPPLEMENT = json.loads((FIXTURES / "supplemental_midstory_silence_v1.json").read_text())


class SupplementalDirectorTests(BridgeFixture, unittest.TestCase):
    def setUp(self):
        journal.DirectorJournalTests.setUp(self)
        self.setup_bridge()

    # Exercise the same authenticated WSGI service used by the UI for both
    # saving a bound execution plan and explicitly admitting that saved plan.
    def prepare(self, job_id=None, request="supplement-plan"):
        return self.post(f"/api/v3/director/jobs/{job_id}/execution-plans", self.confirmation(request))

    def admit(self, plan=None, request="supplement-admit"):
        return self.post(f"/api/v3/director/execution-plans/{plan['plan_id']}/admit", self.confirmation(request))

    def test_original_corpus_and_supplement_provenance_are_pinned(self):
        self.assertEqual(hashlib.sha256((FIXTURES / "corpus.json").read_bytes()).hexdigest(), SUPPLEMENT["base_corpus_sha256"])
        self.assertEqual(len(json.loads((FIXTURES / "corpus.json").read_text())["cases"]), 12)
        self.assertEqual(SUPPLEMENT["fixture_version"], "cutline.director.supplement.v1")
        case = SUPPLEMENT["case"]
        self.assertEqual(case["provenance"], "hand_authored_fixture")
        # Keep the authored v3.1 evidence intact; check today's prompt separately.
        with predecessor_director_policy(self) as (historical, _):
            self.assert_supplement_draft(case, historical.plan_draft,
                                         "cutline.director.v3.1", case["prompt_digest"])
        self.assert_supplement_draft(case, plan_draft, "cutline.director.v3.2",
                                     "5e1c375969c7c74ea6de94eed9ad474d004718fa41f57ca95a0e0364065fd2dc")

    def assert_supplement_draft(self, case, planner, version, prompt_digest):
        model = RecordingModel([canonical(case["candidate"])])
        result = planner(case["brief"], model=model, capabilities=profiles(), provenance="hand_authored_fixture")
        self.assertEqual(result.outcome, "valid_draft", result.to_dict())
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(model.calls[0].prompt_version, version)
        self.assertEqual(model.calls[0].prompt_digest, prompt_digest)
        self.assertEqual(result.manifest_digest, case["manifest_digest"])
        self.assertFalse(result.dispatch_authorized)

    def test_two_distinct_narration_intervals_and_midstory_silence_survive_saved_plan_admission(self):
        case = SUPPLEMENT["case"]
        # Reuse all twelve-corpus lineage/graph/durable-root-request assertions,
        # but route saved-plan and admission through actual WSGI above.
        benchmark.DirectorBenchmarkTests.check_case(self, case)
        with self.store.tx(False) as cx:
            run_id = cx.execute("SELECT id FROM v3_runs").fetchone()[0]
            rows = cx.execute("SELECT request_json FROM v3_attempts").fetchall()
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_attempts WHERE receipt IS NOT NULL").fetchone()[0], 0)
        revision = self.store.load_revision(run_id)
        manifest = revision.manifest
        self.assertEqual(manifest, case["candidate"]["manifest"])
        self.assertEqual(manifest["duration_policy"]["minimum_frames"], 900)
        self.assertGreaterEqual(manifest["timeline"]["duration_frames"], 900)
        audio = manifest["timeline"]["audio"]
        self.assertEqual([(a["audio_id"], a["start_frame"], a["duration_frames"], a["source_in_frame"]) for a in audio],
                         [("voice_anticipation", 0, 360, 0), ("silence_observation", 360, 180, 0), ("voice_reveal", 540, 360, 0)])
        self.assertEqual([(v["shot_id"], v["start_frame"], v["duration_frames"], v["source_in_frame"]) for v in manifest["timeline"]["video"]],
                         [("shot_1", 0, 300, 0), ("shot_2", 300, 300, 0), ("shot_3", 600, 300, 0)])
        self.assertEqual([(a["kind"], a["planned_duration_frames"], a["measured_duration_frames"]) for a in manifest["audio"]],
                         [("narration", 360, None), ("silence", 180, None), ("narration", 360, None)])
        self.assertNotEqual(manifest["audio"][0]["text"], manifest["audio"][2]["text"])
        self.assertTrue(manifest["audio"][0]["text"] and manifest["audio"][2]["text"])
        self.assertEqual(manifest["audio"][1]["text"], "")
        for entry, cut in ((audio[0], 300), (audio[2], 600)):
            self.assertLess(entry["start_frame"], cut)
            self.assertGreater(entry["start_frame"] + entry["duration_frames"], cut)
        self.assertEqual(len(rows), 6)  # 3 motion + 2 narration + 1 silence roots.
        requests = [json.loads(row[0]) for row in rows]
        self.assertEqual({r["node_digest"] for r in requests},
                         {digest_json(n.to_dict()) for n in revision.nodes if not n.dependencies})
        self.assertTrue(all(not r["provider_dispatch_authorized"] for r in requests))
        self.assertEqual(self.lineage_counts()["budget_records"], 0)
        self.assertEqual(self.store.get_run(run_id)["state"], "cancelled")

    def test_plan_below_explicit_minimum_is_rejected_before_admission(self):
        case = copy.deepcopy(SUPPLEMENT["case"])
        for policy in (case["brief"]["duration_policy"], case["candidate"]["manifest"]["duration_policy"]):
            policy["minimum_frames"] = policy["target_frames"] = 930
        model = RecordingModel([canonical(case["candidate"])])
        rejected = plan_draft(case["brief"], model=model, capabilities=profiles(), provenance="hand_authored_fixture")
        self.assertIn("DURATION_POLICY", [issue.code for issue in rejected.issues])
        self.brief = {k:v for k,v in case["brief"].items() if k != "sources"}
        self.sources = case["brief"]["sources"]
        job_id = self.job(request="below-minimum", responses=[canonical(case["candidate"])])
        result = self.service.execute(job_id)
        self.assertNotEqual(result["state"], "valid_draft", result)
        response = self.call(f"/api/v3/director/jobs/{job_id}/execution-plans", method="POST",
                             body={"api_version": API_VERSION, **self.confirmation("blocked-plan")})
        self.assertEqual(response["status"], 409, response)
        self.assertEqual(json.loads(response["body"])["code"], "LINEAGE_RESULT_NOT_READY")
        self.assertEqual(self.lineage_counts()["v3_runs"], 0)
        self.assertEqual(self.lineage_counts()["budget_records"], 0)
