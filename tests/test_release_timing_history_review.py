"""Independent ordinary compatibility checks for the frozen timing host change.

Only disposable local stores and calibration media are used. The shared fixture
denies sockets, and the historical worker must never generate replacement media.
"""
import copy
from dataclasses import asdict
import importlib
import inspect
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.v3.director_journal import DirectorJournal, OfflineImportedResponses
from cutline.v3.execution import canonical, compile_execution
from cutline.v3.media_probe import probe_video
from cutline.v3.timing_revisions import TimingService
from historical_v3_reader import PREDECESSOR, predecessor_modules
import test_release_deploy as release
import test_release_director_history as director_host
import test_release_timing_history as timing_host
import test_v3_director as corpus
import test_v3_runtime as runtime


class TimingHostReaderReview(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("No network in independent reader checks")))

    def test_historical_loader_restores_canonical_imports_after_success_or_exception(self):
        names = ("costing", "execution", "asset_history", "assets", "store", "worker", "timeline", "render", "review_service", "api", "integration")
        package = importlib.import_module("cutline.v3")
        originals = {name: importlib.import_module("cutline.v3." + name) for name in names}
        attributes = {name: getattr(package, name) for name in names}
        private = {key: value for key, value in sys.modules.items() if key.startswith("cutline.v3._predecessor_")}

        for fail in (False, True):
            with self.subTest(interrupted=fail):
                try:
                    with predecessor_modules(self) as (api, integration):
                        self.assertIs(api.BudgetLedger, sys.modules["cutline.v3.costing"].BudgetLedger)
                        self.assertIsNot(api.BudgetLedger, originals["costing"].BudgetLedger)
                        old_exec = sys.modules["cutline.v3.execution"]
                        old_store = sys.modules["cutline.v3.store"]
                        self.assertIs(old_store.ExecutionRevision, old_exec.ExecutionRevision)
                        self.assertIsNot(api.compile_execution, originals["execution"].compile_execution)
                        self.assertIs(old_store.asset_history, package.asset_history)
                        old_worker = sys.modules["cutline.v3.worker"]
                        old_review = sys.modules["cutline.v3.review_service"]
                        old_timeline = sys.modules["cutline.v3.timeline"]
                        old_render = sys.modules["cutline.v3.render"]
                        self.assertEqual(Path(old_timeline.__file__), PREDECESSOR / "timeline.py")
                        self.assertIsNot(old_timeline.compile_timeline, originals["timeline"].compile_timeline)
                        self.assertIs(old_render.compile_timeline, old_timeline.compile_timeline)
                        self.assertIs(old_review.validate_timeline, old_timeline.validate_timeline)
                        self.assertIs(integration.offline_handlers, old_render.offline_handlers)
                        self.assertIs(api.V3Store, old_store.V3Store)
                        self.assertIs(integration.V3Store, old_store.V3Store)
                        self.assertIs(old_worker.V3Store, old_store.V3Store)
                        self.assertIs(old_review.V3Store, old_store.V3Store)
                        old_assets = sys.modules["cutline.v3.assets"]
                        self.assertIsNot(old_assets.AssetRevision, originals["assets"].AssetRevision)
                        self.assertIs(api.AssetStore, old_assets.AssetStore)
                        self.assertIs(package.assets, old_assets)
                        self.assertIs(integration.Worker, old_worker.Worker)
                        self.assertIs(api.ReviewService, old_review.ReviewService)
                        self.assertIsNot(old_store, originals["store"])
                        self.assertNotIn("precondition", inspect.signature(old_store.V3Store.create).parameters)
                        if fail:
                            raise RuntimeError("ordinary interrupted compatibility fixture")
                except RuntimeError as error:
                    self.assertTrue(fail)
                    self.assertEqual(str(error), "ordinary interrupted compatibility fixture")
                for name in names:
                    self.assertIs(sys.modules["cutline.v3." + name], originals[name])
                    self.assertIs(getattr(package, name), attributes[name])
                self.assertEqual({key: value for key, value in sys.modules.items()
                                  if key.startswith("cutline.v3._predecessor_")}, private)

    def test_trimmed_graph_from_the_original_compiler_remains_readable(self):
        case = runtime.RuntimeTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        draft = json.loads(runtime.draft())
        draft["audio"][0]["planned_duration_frames"] += 1
        draft["timeline"]["audio"][0]["source_in_frame"] = 1
        raw = canonical(draft)
        with predecessor_modules(self) as (api, _):
            scope = api.TrustedScope(**case.scope.to_dict())
            old = api.compile_execution(raw, capabilities=runtime.CAPABILITIES, scope=scope)
            self.assertTrue(old.valid, old.issues)
            rid = api.V3Store(case.legacy, scope).create(old.revision, request_id="historical-offset")
            document = old.revision.to_dict()
        current = compile_execution(raw, capabilities=runtime.CAPABILITIES, scope=case.scope)
        self.assertEqual([i.code for i in current.issues], ["SPEECH_TRIM_UNVERIFIED"])
        self.assertIsNone(current.revision)
        before = case.legacy.db.read_bytes()
        self.assertEqual(case.store.load_revision(rid).to_dict(), document)
        self.assertEqual(case.store.get_run(rid)["state"], "queued")
        self.assertEqual(case.legacy.db.read_bytes(), before)

    def test_historical_reader_cannot_open_another_authenticated_account_scope(self):
        case = runtime.RuntimeTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        TimingService(case.store)
        before = case.legacy.db.read_bytes()
        with predecessor_modules(self) as (api, _):
            with self.assertRaises(Conflict):
                api.V3API(case.legacy, api.TrustedScope("different-account", "default"), enabled=True)
        self.assertEqual(case.legacy.db.read_bytes(), before)
        # The modern reader remains usable after the bounded old import ends.
        TimingService(case.store)
        self.assertEqual(case.legacy.db.read_bytes(), before)


class CombinedPlanningHistoryReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        timing_host.TimingPredecessorReaders.setUpClass()

    @classmethod
    def tearDownClass(cls):
        timing_host.TimingPredecessorReaders.tearDownClass()

    def test_old_worker_completes_admitted_timing_edit_and_preserves_all_director_states(self):
        case = timing_host.TimingPredecessorReaders()
        case.setUp()
        self.addCleanup(case.doCleanups)
        journal = DirectorJournal(case.store)
        sample = copy.deepcopy(corpus.CORPUS["cases"][0])
        context = journal.create_context({"request_id": "source-context", "sources": sample["brief"]["sources"]})
        brief = {key: value for key, value in sample["brief"].items() if key != "sources"}

        def job(name, responses):
            return journal.create_job({"request_id": name, "mode": "offline_import", "brief": brief,
                "source_context_revision_id": context["revision_id"], "responses": responses})["job_id"]

        raw = canonical(sample["candidate"])
        completed = job("completed", ["invalid JSON retained as rejection", raw])
        self.assertEqual(journal.execute(completed)["state"], "valid_draft")
        queued = job("queued", [raw])
        uncertain = job("uncertain", [raw])
        with patch.object(OfflineImportedResponses, "__call__", side_effect=RuntimeError("fixture callback interrupted")):
            self.assertEqual(journal.execute(uncertain)["state"], "uncertain")

        body = {"request_id": "combined-admitted-edit", "confirmed_offline": True}
        child = case.service.admit(case.plan["plan_id"], body)["id"]
        director_before = director_host.DirectorHistoryPreflight().snapshot(case.legacy)
        timing_before = timing_host.timing_snapshot(case.legacy)
        parent_before = case.store.get_run(case.parent)
        sources_before = {name: case.assets.get(source["revision_id"])
                          for name, source in case.plan["sources"].items()}
        with self.assertRaisesRegex(RuntimeError, "V3 run is queued or running"):
            release.app.assert_idle(case.legacy.root, require_contract=True)

        with predecessor_modules(self) as (api_module, integration):
            scope = api_module.TrustedScope(**case.store.scope.to_dict())
            old_api = api_module.V3API(Store(case.legacy.root, require_existing=True), scope, enabled=True)
            for path in ("/api/v3/director/jobs/" + uncertain,
                         "/api/v3/timing-plans/" + case.plan["plan_id"]):
                with self.subTest(path=path), self.assertRaises(api_module.APIError) as caught:
                    old_api.get(path)
                self.assertEqual((caught.exception.status, caught.exception.code), (404, "NOT_FOUND"))
            worker = integration.WorkspaceWorker(case.studio, None, "default", case.legacy)
            worker.v3.handlers.update(video=lambda *_: self.fail("Reuse the exact retained video"),
                                      audio=lambda *_: self.fail("Do not synthesize or purchase audio"))
            with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("Do not replay director work")), \
                    patch.object(worker.legacy, "run", side_effect=AssertionError("No legacy work was admitted")):
                for _ in range(20):
                    if not worker.tick():
                        break
                self.assertFalse(worker.tick())
            self.assertEqual(old_api.store.get_run(child)["state"], "review")
            self.assertEqual(old_api.store.get_run(case.parent), parent_before)
            for name, source in sources_before.items():
                self.assertEqual(old_api.store.artifact_for_run(child, name), source.revision_id)
                old_source = old_api.assets.get(source.revision_id)
                self.assertIs(type(old_source), sys.modules["cutline.v3.assets"].AssetRevision)
                self.assertIsNot(type(old_source), type(source))
                # The Python dataclass identities intentionally differ across
                # readers. Verify every persisted field and use the archived
                # reader's own value for its exact retained-byte check.
                self.assertEqual(asdict(old_source), asdict(source))
                old_api.assets.path(old_source, verify=True)
            artifact = old_api.artifact(child, old_api.store.artifact_for_run(child, "_render"))
            self.assertEqual(probe_video(artifact.path)["frame_count"], 450)

        self.assertEqual(director_host.DirectorHistoryPreflight().snapshot(case.legacy), director_before)
        self.assertEqual(timing_host.timing_snapshot(case.legacy), timing_before)
        self.assertEqual(journal.view(completed)["state"], "valid_draft")
        self.assertEqual(journal.view(queued)["state"], "queued")
        self.assertEqual(journal.view(uncertain)["state"], "uncertain")
        self.assertEqual(case.service.admit(case.plan["plan_id"], body)["id"], child)
        case.assert_no_spending()
        before = case.legacy.db.read_bytes()
        release.app.assert_idle(case.legacy.root, require_contract=True)
        self.assertEqual(case.legacy.db.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
