"""Real, local-only saved Director export benchmark. No live inference.

Run all 12 (slow, isolated) with PYTHONPATH=.:tests python3 -B tests/director_media_benchmark.py
The two listening-gap regressions use this same path during normal test discovery.
"""
import json
import unittest

from cutline.v3.execution import canonical, digest_json
from cutline.v3.render import offline_handlers
from cutline.v3.timeline import read_timeline
from cutline.v3.worker import Worker
from test_v3_director_execution import BridgeFixture
import test_v3_director_journal as journal
from tools.v3_measured_timing_fixture import corpus, decisions


class SavedMediaFixture(BridgeFixture):
    def setUp(self):
        # New database, cleared environment, live disabled and sockets denied.
        journal.DirectorJournalTests.setUp(self)
        self.setup_bridge()

    def prepare(self, job_id=None, request="supplement-plan"):
        return self.post(f"/api/v3/director/jobs/{job_id}/execution-plans", self.confirmation(request))

    def admit(self, plan=None, request="supplement-admit"):
        return self.post(f"/api/v3/director/execution-plans/{plan['plan_id']}/admit", self.confirmation(request))

    def asset(self, run_id, logical_id):
        asset = self.api.assets.get(self.store.artifact_for_run(run_id, logical_id))
        return asset, self.api.assets.path(asset, verify=True)

    def measured_edit(self, root, revision, edit):
        # Reuse the already authored decisions, never select edits from runtime measurements.
        sources = {n.asset_id: self.asset(root, n.asset_id)[0].revision_id
                   for n in revision.nodes if n.kind in ("video", "audio")}
        request = decisions(revision.manifest, revision.digest, edit["video_frames"], reason=edit["reason"])
        proposal = self.post(f"/api/v3/runs/{root}/timing-plans", request)
        self.assertFalse(proposal["provider_dispatch_authorized"])
        child = self.post(f"/api/v3/director/timing-plans/{proposal['plan_id']}/admit",
                          self.confirmation("measured"))["id"]

        def forbid(*args, **kwargs):
            self.fail("Timing edit requested replacement media")

        handlers = {**offline_handlers(), "audio": forbid, "video": forbid}
        Worker(self.store, handlers=handlers).run_until_idle(child)
        for name, original in sources.items():
            self.assertEqual(self.asset(child, name)[0].revision_id, original)
        self.assertEqual(self.store.get_run(root)["state"], "hold")
        return child

    def replay(self, case, *, expected_samples, expect_hold, edit=None):
        manifest = case["candidate"]["manifest"]
        self.brief = {k: v for k, v in case["brief"].items() if k != "sources"}
        context = self.post("/api/v3/director/contexts", {"request_id": "sources", "sources": case["brief"]["sources"]})
        job = self.post("/api/v3/director/jobs", self.payload(context=context, responses=[canonical(case["candidate"])]))
        self.assertEqual(job["state"], "valid_draft")
        evidence = self.service.view(job["job_id"], include_evidence=True)
        self.assertEqual(len(evidence["attempts"]), 1)
        self.assertEqual(evidence["provider_requests"], 0)
        self.assertFalse(evidence["provider_dispatch_authorized"])
        attempt = evidence["attempts"][0]
        self.assertEqual(attempt["response"]["sha256"], digest_json(case["candidate"]))
        root = self.admit(self.prepare(job["job_id"]))["id"]
        revision = self.store.load_revision(root)
        self.assertEqual(revision.mode, "offline")
        self.assertEqual(revision.manifest, manifest)
        Worker(self.store, handlers=offline_handlers()).run_until_idle(root)
        original = self.store.get_run(root)
        if expect_hold:
            self.assertEqual(original["state"], "hold", original)
            self.assertIn("SPEECH_TIMING_HOLD", original["public_error"])
        else:
            self.assertEqual(original["state"], "review", original)
        samples = []
        for audio in manifest["audio"]:
            if audio["kind"] == "narration":
                meta = self.asset(root, audio["id"])[0].metadata
                self.assertEqual((meta["sample_rate"], meta["voice"]), (16000, "offline-flite-slt"))
                samples.append(meta["sample_count"])
        self.assertEqual(samples, expected_samples)
        active = self.measured_edit(root, revision, edit) if edit else root
        lineage = self.bridge.lineage(active)
        self.assertEqual(lineage["origin"]["root_run_id"], root)
        self.assertFalse(lineage["provider_dispatch_authorized"])
        self.assertFalse(lineage["factual_approval"])
        with self.store.tx(False) as db:
            attempts = db.execute("SELECT transport, receipt, request_json FROM v3_attempts").fetchall()
        self.assertTrue(attempts)
        for transport, receipt, request in attempts:
            self.assertEqual(transport, "local")
            self.assertIsNone(receipt)
            self.assertFalse(json.loads(request)["provider_dispatch_authorized"])
        self.assertEqual(self.lineage_counts()["budget_records"], 0)
        result = {"id": case["id"], "original": original["state"], "local_attempts": len(attempts),
                  "prompt_digest": attempt["intent"]["request"]["prompt_digest"],
                  "response_sha256": attempt["response"]["sha256"], "samples": samples,
                  "spoken_frames": [(n * 30 + 15999) // 16000 for n in samples], "explicit_edit": bool(edit)}
        if expect_hold and not edit:
            return result, None
        run = self.store.get_run(active)
        self.assertEqual(run["state"], "review", run)
        timeline = read_timeline(self.asset(active, "_timeline")[1])
        report = json.loads(self.asset(active, "_verification")[1].read_text())
        self.assertEqual(report["artifact_sha256"], self.asset(active, "_render")[0].sha256)
        self.assertEqual(report["technical_status"], "pass")
        self.assertEqual(report["creative_status"], "not_reviewed")
        expected_frames = sum(edit["video_frames"]) if edit else manifest["timeline"]["duration_frames"]
        self.assertEqual(report["video"]["frame_count"], expected_frames)
        if manifest["duration_policy"]["minimum_frames"] is not None:
            self.assertGreaterEqual(expected_frames, manifest["duration_policy"]["minimum_frames"])
        self.assertEqual([a["duration_frames"] for a in timeline["audio"] if a["kind"] == "narration"],
                         result["spoken_frames"])
        if not samples:
            self.assertEqual((report["audio"]["peak_sample"], timeline["captions"]), (0, []))
        result.update(frames=expected_frames, cues=len(timeline["captions"]),
                      technical=report["technical_status"], creative=report["creative_status"])
        return result, timeline


if __name__ == "__main__":
    class OriginalCase(SavedMediaFixture, unittest.TestCase):
        def __init__(self, case, edit):
            super().__init__()
            self.original_case, self.edit = case, edit

        def __str__(self):
            return self.original_case["id"]

        def runTest(self):
            samples = [self.edit["speech_samples"]] if self.edit else []
            result, _ = self.replay(self.original_case, expected_samples=samples,
                                    expect_hold=bool(self.edit), edit=self.edit)
            print(canonical(result), flush=True)

    cases, edits = corpus()
    suite = unittest.TestSuite(OriginalCase(c, edits["cases"].get(c["id"])) for c in cases["cases"])
    if suite.countTestCases() != 12 or len(edits["cases"]) != 10:
        raise ValueError("Expected the versioned twelve-case benchmark and ten editorial decisions")
    raise SystemExit(not unittest.TextTestRunner().run(suite).wasSuccessful())
