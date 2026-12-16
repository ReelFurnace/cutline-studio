"""Real saved-plan DAG and worker asset handoff, not reference-conditioned video."""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import unittest

from cutline.db import Conflict
from cutline.workspaces import Workspaces
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical, digest_json
from cutline.v3.render import offline_handlers
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from test_v3_director_execution import BridgeFixture
import test_v3_director_journal as journal

FIXTURES = Path(__file__).parent / "fixtures" / "v3_director"
SPEC = json.loads((FIXTURES / "dependent_asset_handoff_v1.json").read_text())
PARENT = "video:" + SPEC["prerequisite_shot_id"]
CHILD = "video:" + SPEC["dependent_shot_id"]


class DependentAssetTests(BridgeFixture, unittest.TestCase):
    def setUp(self):
        journal.DirectorJournalTests.setUp(self)  # denies sockets; live disabled
        self.setup_bridge()
        self.assets = AssetStore(self.store)
        self.runs = []
        self.addCleanup(self.cancel_runs)

    def cancel_runs(self):
        for rid in self.runs:
            self.store.cancel(rid)
            self.store.recover_interrupted()
            Worker(self.store, handlers={}).run_until_idle(rid, max_ticks=20)
            self.assertEqual(self.store.get_run(rid)["state"], "cancelled")

    def admit_case(self, suffix="one"):
        source = (FIXTURES / SPEC["base_fixture"]).read_bytes()
        self.assertEqual(hashlib.sha256(source).hexdigest(), SPEC["base_fixture_sha256"])
        case = copy.deepcopy(json.loads(source)["case"])
        case["id"] = SPEC["case_id"]
        child = next(s for s in case["candidate"]["manifest"]["shots"] if s["id"] == SPEC["dependent_shot_id"])
        child["depends_on"] = SPEC["depends_on"]
        self.assertEqual(child["generation"]["mode"], SPEC["generation_mode"])
        self.assertEqual(child["generation"]["reference_asset_ids"], SPEC["reference_asset_ids"])
        self.brief = {k:v for k,v in case["brief"].items() if k != "sources"}
        self.sources = case["brief"]["sources"]
        job = self.ready(request="job-"+suffix, responses=[canonical(case["candidate"])])
        plan = self.post(f"/api/v3/director/jobs/{job}/execution-plans", self.confirmation("plan-"+suffix))
        rid = self.post(f"/api/v3/director/execution-plans/{plan['plan_id']}/admit", self.confirmation("admit-"+suffix))["id"]
        self.runs.append(rid)
        revision = self.store.load_revision(rid)
        self.assertEqual(revision.manifest, case["candidate"]["manifest"])
        self.assertEqual(revision.scope, TrustedScope("owner", "default"))
        node = next(n for n in revision.nodes if n.node_id == CHILD)
        self.assertEqual(node.dependencies, (PARENT,))
        self.assertEqual(node.request["shot"], child)
        self.assertFalse(self.bridge.lineage(rid)["provider_dispatch_authorized"])
        return rid

    def no_provider_exposure(self):
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_attempts WHERE receipt IS NOT NULL OR state IN ('dispatching','accepted','uncertain')").fetchone()[0], 0)
            for row in cx.execute("SELECT request_json FROM v3_attempts"):
                self.assertIs(json.loads(row[0])["provider_dispatch_authorized"], False)

    def claim_remaining_roots(self, rid):
        claims = []
        for _ in range(10):
            claim = self.store.claim_next(rid)
            if claim is None:
                break
            self.assertNotEqual(claim.node_id, CHILD)
            claims.append(claim)
        else:
            self.fail("Claim traversal did not reach blocked dependencies")
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_attempts WHERE run_id=? AND node_id=?", (rid, CHILD)).fetchone()[0], 0)
        return claims

    def test_uncompleted_parent_never_makes_child_claimable(self):
        rid = self.admit_case()
        claims = self.claim_remaining_roots(rid)
        self.assertEqual({c.node_id for c in claims}, {PARENT, "video:shot_3", "audio:voice_anticipation", "silence:silence_observation", "audio:voice_reveal"})
        self.assertIsNone(self.store.claim_next(rid))
        self.no_provider_exposure()

    def require_tools(self):
        # Do not report missing local media prerequisites as a passing skip.
        self.assertTrue(all(shutil.which(t) for t in ("ffmpeg", "ffprobe", "prlimit")), "Real offline media prerequisites are required")

    def test_actual_motion_parent_is_pinned_in_child_request_and_handler(self):
        self.require_tools()
        rid = self.admit_case()
        seen = []
        video = offline_handlers()["video"]
        def observe(context, destination):
            seen.append((context.node.node_id, dict(context.inputs), context.claim.attempt_id))
            return video(context, destination)
        worker = Worker(self.store, handlers={"video": observe})
        self.assertTrue(worker.tick(rid))
        parent = self.assets.get(self.store.artifact_for_run(rid, SPEC["prerequisite_shot_id"]))
        self.assertEqual(parent.metadata["fixture"], "moving_testsrc2")
        self.assertEqual(parent.producer_node_id, PARENT)
        self.assertEqual(parent.provenance, "synthetic_offline")
        self.assertTrue(worker.tick(rid))
        self.assertEqual([x[0] for x in seen], [PARENT, CHILD])
        self.assertEqual(seen[0][1], {})
        self.assertEqual(seen[1][1], {SPEC["prerequisite_shot_id"]: parent})
        with self.store.tx(False) as cx:
            row = cx.execute("SELECT request_json,request_digest FROM v3_attempts WHERE id=?", (seen[1][2],)).fetchone()
            producer = cx.execute("SELECT producer_attempt_id FROM v3_assets WHERE revision_id=?", (parent.revision_id,)).fetchone()[0]
        request = json.loads(row[0])
        self.assertEqual(producer, seen[0][2])
        self.assertEqual(request["execution_revision_id"], self.store.load_revision(rid).revision_id)
        self.assertEqual(row[1], digest_json(request))
        child_node = next(n for n in self.store.load_revision(rid).nodes if n.node_id == CHILD)
        self.assertEqual(request["node_digest"], digest_json(child_node.to_dict()))
        self.assertEqual(request["schema_version"], "cutline.node-request.v1")
        self.assertEqual(request["input_assets"], [{"revision_id": parent.revision_id, "sha256": parent.sha256,
            "kind": "video", "size_bytes": parent.size_bytes, "metadata_digest": digest_json(parent.metadata)}])
        self.assertIsNotNone(self.store.artifact_for_run(rid, SPEC["dependent_shot_id"]))
        self.no_provider_exposure()

    def test_other_run_same_logical_parent_and_foreign_scope_cannot_substitute(self):
        self.require_tools()
        original = self.admit_case("original")
        other = self.admit_case("other")
        self.assertTrue(Worker(self.store, handlers={"video": offline_handlers()["video"]}).tick(other))
        wrong = self.assets.get(self.store.artifact_for_run(other, SPEC["prerequisite_shot_id"]))
        claim = self.store.claim_next(original)
        self.assertEqual(claim.node_id, PARENT)
        # Same logical asset/node and even identical scene bytes are insufficient:
        # the accepted producer must belong to this exact run and attempt.
        self.assertEqual(wrong.asset_id, SPEC["prerequisite_shot_id"])
        with self.assertRaises(Conflict):
            self.store.complete(claim, wrong.revision_id)
        self.assertIsNone(self.store.artifact_for_run(original, SPEC["prerequisite_shot_id"]))
        self.claim_remaining_roots(original)
        catalog = Workspaces(self.legacy)
        workspace_id = catalog.create("Separate fixture workspace")
        foreign = V3Store(catalog.store(workspace_id), TrustedScope("owner", workspace_id))
        with self.assertRaises(Conflict):
            V3Store(self.legacy, TrustedScope("other", "default"))
        with self.assertRaises(Conflict):
            AssetStore(foreign).get(wrong.revision_id)
        with self.assertRaises(Conflict):
            AssetStore(foreign).path(wrong)
        with self.assertRaises(Conflict):
            foreign.load_revision(original)
        self.no_provider_exposure()
