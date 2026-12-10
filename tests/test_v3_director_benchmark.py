"""Offline admission and worker requests for the versioned directing corpus."""
import json
import unittest

from cutline.v3.execution import canonical, digest_json
from cutline.v3.worker import Worker
from test_v3_director import CORPUS
from test_v3_director_execution import BridgeFixture
import test_v3_director_journal as journal_fixtures


class DirectorBenchmarkTests(BridgeFixture, unittest.TestCase):
    def setUp(self):
        journal_fixtures.DirectorJournalTests.setUp(self)
        self.setup_bridge()

    def test_corpus_preserves_directing_choices_in_worker_requests(self):
        for case in CORPUS["cases"]:
            with self.subTest(case=case["id"]):
                self.check_case(case)

        self.assertEqual(self.lineage_counts()["v3_runs"], len(CORPUS["cases"]))
        self.assertEqual(self.lineage_counts()["budget_records"], 0)

    def check_case(self, case):
        case_id = case["id"]
        candidate = case["candidate"]
        manifest = candidate["manifest"]
        self.brief = {key: value for key, value in case["brief"].items() if key != "sources"}
        self.sources = case["brief"]["sources"]
        context = self.context(f"source-{case_id}")
        job_id = self.ready(context=context, request=f"job-{case_id}", responses=[canonical(candidate)])
        plan = self.prepare(job_id, request=f"plan-{case_id}")
        run_id = self.admit(plan, request=f"admit-{case_id}")["id"]

        revision = self.store.load_revision(run_id)
        self.assertEqual(revision.manifest, manifest)
        self.assertEqual(revision.mode, "offline")
        lineage = self.bridge.lineage(run_id)
        self.assertEqual(lineage["job_id"], job_id)
        self.assertEqual(lineage["binding"]["source_context_revision_id"], context["revision_id"])
        self.assertEqual(lineage["binding"]["claims_sha256"], digest_json(candidate["claims"]))
        self.assertFalse(lineage["factual_approval"])
        self.assertFalse(lineage["provider_dispatch_authorized"])

        sources = {f"video:{shot['id']}": ("shot", shot) for shot in manifest["shots"]}
        for audio in manifest["audio"]:
            kind = "audio" if audio["kind"] == "narration" else "silence"
            sources[f"{kind}:{audio['id']}"] = ("audio", audio)
        logical_ids = {item["id"]: node_id for node_id, (_, item) in sources.items()}
        nodes = {node.node_id: node for node in revision.nodes}
        self.assertEqual(nodes.keys(), sources.keys() | {
            "compile:timeline", "render:video", "render:captions", "verify:export"})
        for node_id, (source_type, item) in sources.items():
            node = nodes[node_id]
            self.assertEqual(node.request[source_type], item)
            self.assertEqual(node.request["provenance"], "synthetic_offline")
            self.assertEqual(node.dependencies, tuple(logical_ids[dep] for dep in item["depends_on"]))
        self.assertCountEqual(nodes["compile:timeline"].dependencies, sources)
        self.assertEqual(nodes["render:video"].dependencies, ("compile:timeline",))
        self.assertEqual(nodes["render:captions"].dependencies, ("compile:timeline",))
        self.assertCountEqual(nodes["verify:export"].dependencies, ("render:video", "render:captions"))

        # Claim roots without creating media. Dependent nodes must await real input assets.
        ready_nodes = {node_id for node_id, (_, item) in sources.items() if not item["depends_on"]}
        for _ in range(len(ready_nodes)):
            claim = self.store.claim_next(run_id)
            self.assertIsNotNone(claim)
            self.assertIn(claim.node_id, ready_nodes)
            ready_nodes.remove(claim.node_id)
            with self.store.tx(False) as cx:
                record = cx.execute("SELECT request_json FROM v3_attempts WHERE id=?", (claim.attempt_id,)).fetchone()
            request = json.loads(record[0])
            self.assertEqual(request["node_digest"], digest_json(nodes[claim.node_id].to_dict()))
            self.assertEqual(request["execution_revision_id"], revision.revision_id)
            self.assertEqual(request["input_assets"], [])
            self.assertFalse(request["provider_dispatch_authorized"])
            self.assertIsNone(claim.receipt)
        self.assertIsNone(self.store.claim_next(run_id))
        self.store.cancel(run_id)
        self.assertFalse(Worker(self.store, handlers={}).tick(run_id))
        self.assertEqual(self.store.get_run(run_id)["state"], "cancelled")
