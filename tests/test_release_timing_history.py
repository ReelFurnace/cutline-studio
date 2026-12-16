"""Read-only timing-history rollout and exact predecessor reader invariants.

All stores/media are disposable local fixtures. No host, registry, container,
provider or network operation is permitted by these tests.
"""
import builtins
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import uuid

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.director_journal import DirectorJournal
from cutline.v3.integration import api_for
from cutline.v3.media_probe import MediaError, ToolRunner, probe_video
from cutline.v3.render import offline_handlers
from cutline.v3.review_service import ReviewService
from cutline.v3.timing_revisions import TimingService, _OBJECTS
from cutline.v3.worker import Worker
from historical_v3_reader import predecessor_modules
from tools.v3_measured_timing_fixture import decisions
from tools.v3_render_fixture import fixture_manifest
import test_release_deploy as release
import test_v3_runtime as runtime


def timing_snapshot(legacy):
    with legacy.tx(False) as cx:
        return {"rows": {name: [tuple(row) for row in cx.execute("SELECT * FROM " + name + " ORDER BY rowid")]
                          for name in ("v3_timing_schema", "v3_timing_plans")},
                "objects": [tuple(row) for row in cx.execute("SELECT name,type,tbl_name,sql FROM sqlite_master "
                    "WHERE name GLOB 'v3_timing_*' OR tbl_name GLOB 'v3_timing_*' ORDER BY name")]}


class TimingHistoryPreflight(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("No network in host preflight tests")))

    def case(self):
        case = runtime.RuntimeTests(); case.setUp(); self.addCleanup(case.doCleanups)
        case.timing = TimingService(case.store)
        return case

    def held(self, legacy, reason):
        before = legacy.db.read_bytes()
        with self.assertRaisesRegex(RuntimeError, reason):
            release.app.assert_idle(legacy.root, require_contract=True)
        self.assertEqual(legacy.db.read_bytes(), before)

    def test_exact_ten_objects_and_combined_director_review_contracts_are_read_only(self):
        case = self.case()
        DirectorJournal(case.store); ReviewService(case.store)
        with case.legacy.tx(False) as cx:
            objects = sorted((n, k, t, " ".join(s.strip().rstrip(";").split()) if s else None)
                             for n, k, t, s in cx.execute("SELECT name,type,tbl_name,sql FROM sqlite_master "
                                 "WHERE name GLOB 'v3_timing_*' OR tbl_name GLOB 'v3_timing_*'"))
        self.assertEqual(len(objects), 10)
        self.assertEqual(hashlib.sha256(json.dumps(objects, separators=(",", ":")).encode()).hexdigest(),
                         release.app.TIMING_SCHEMA_FINGERPRINT)
        self.assertEqual(release.app.DIRECTOR_SCHEMA_FINGERPRINT,
                         "57ee85bb4c15ae69892b9ffb1c19ab5df0dc903dad5986cddcd9b9f57c016d5c")
        before = case.legacy.db.read_bytes()
        original_import = builtins.__import__
        def no_application_import(name, *args, **kwargs):
            if name == "cutline" or name.startswith("cutline."):
                raise AssertionError("The host must not import application policy")
            return original_import(name, *args, **kwargs)
        with patch("builtins.__import__", side_effect=no_application_import), \
                patch.object(release.app, "invoke") as invoke, \
                patch.object(release.app, "write_production_file") as write:
            release.app.assert_idle(case.legacy.root, require_contract=True)
        invoke.assert_not_called(); write.assert_not_called()
        self.assertEqual(case.legacy.db.read_bytes(), before)

    def test_legacy_database_never_gains_timing_history(self):
        with tempfile.TemporaryDirectory() as temporary:
            legacy = Store(temporary)
            before = legacy.db.read_bytes()
            release.app.assert_idle(legacy.root, require_contract=True)
            self.assertEqual(legacy.db.read_bytes(), before)
            with legacy.tx(False) as cx:
                self.assertIsNone(cx.execute("SELECT 1 FROM sqlite_master WHERE name GLOB 'v3_timing_*'").fetchone())

    def test_missing_altered_guards_and_changed_table_hold_without_recreation(self):
        for statement in ("DROP TRIGGER v3_timing_plans_no_replace", "DROP TRIGGER v3_timing_schema_no_update",
                          "ALTER TABLE v3_timing_plans ADD COLUMN future_authority TEXT"):
            with self.subTest(statement=statement):
                case = self.case()
                with case.legacy.tx() as cx:
                    cx.execute(statement)
                self.held(case.legacy, "timing contract")
        case = self.case()
        with case.legacy.tx() as cx:
            cx.execute("DROP TRIGGER v3_timing_plans_no_replace")
            cx.execute("CREATE TRIGGER v3_timing_plans_no_replace BEFORE INSERT ON v3_timing_plans BEGIN SELECT 1; END")
        self.held(case.legacy, "timing contract")

    def test_unknown_prefixed_and_unprefixed_attached_objects_hold(self):
        for statement in ("CREATE VIEW v3_timing_future AS SELECT id FROM v3_timing_plans",
                          "CREATE INDEX unfamiliar_lookup ON v3_timing_plans(created)",
                          "CREATE TRIGGER unfamiliar_guard BEFORE INSERT ON v3_timing_plans BEGIN SELECT 1; END",
                          "CREATE INDEX v3_timing_future ON runs(topic)"):
            with self.subTest(statement=statement):
                case = self.case()
                with case.legacy.tx() as cx:
                    cx.execute(statement)
                self.held(case.legacy, "timing contract")

    def test_orphan_prefix_objects_without_timing_family_hold(self):
        for statement in ("CREATE TABLE v3_timing_future(value TEXT)",
                          "CREATE TABLE V3_TIMING_FUTURE(value TEXT)",
                          "CREATE VIEW v3_timing_future AS SELECT id FROM runs",
                          "CREATE VIEW V3_TIMING_FUTURE AS SELECT id FROM runs",
                          "CREATE INDEX v3_timing_future ON runs(topic)",
                          "CREATE INDEX V3_TIMING_FUTURE ON runs(topic)",
                          "CREATE TRIGGER V3_TIMING_FUTURE AFTER INSERT ON runs BEGIN SELECT 1; END",
                          "CREATE TRIGGER v3_timing_future AFTER INSERT ON runs BEGIN SELECT 1; END"):
            with self.subTest(statement=statement), tempfile.TemporaryDirectory() as temporary:
                legacy = Store(temporary)
                with legacy.tx() as cx:
                    cx.execute(statement)
                self.held(legacy, "Unknown V3 schema|Incomplete V3 timing schema")

    def test_partial_family_or_missing_execution_and_spending_history_hold(self):
        for table in ("v3_timing_plans", "v3_timing_schema", "v3_assets", "v3_nodes", "v3_spend_events"):
            with self.subTest(table=table):
                case = self.case()
                with case.legacy.tx() as cx:
                    cx.execute("DROP TABLE " + table)
                self.held(case.legacy, "Incomplete V3 schema")

    def test_metadata_version_contract_and_exact_scope_remain_pinned(self):
        cases = (("version", 999), ("contract", "future-timing"), ("scope", '{"account_id":"another","workspace_id":"default"}'),
                 ("scope", '{ "account_id": "owner", "workspace_id": "default" }'), ("scope", "[]"))
        for column, value in cases:
            with self.subTest(column=column, value=value):
                case = self.case()
                with case.legacy.tx() as cx:
                    # Model an unsupported restored row while retaining the
                    # exact declared schema. This disposable connection only.
                    cx.execute("PRAGMA ignore_check_constraints=ON")
                    cx.execute("DROP TRIGGER v3_timing_schema_no_update")
                    cx.execute("UPDATE v3_timing_schema SET " + column + "=?", (value,))
                    cx.execute(_OBJECTS["v3_timing_schema_no_update"][1])
                self.held(case.legacy, "version or workspace")
        case = self.case()
        with case.legacy.tx() as cx:
            cx.execute("DROP TRIGGER v3_timing_schema_no_delete")
            cx.execute("DELETE FROM v3_timing_schema")
            cx.execute(_OBJECTS["v3_timing_schema_no_delete"][1])
        self.held(case.legacy, "version or workspace")

    def test_missing_parent_run_or_execution_revision_is_retained_and_held(self):
        for retain_run in (False, True):
            with self.subTest(retain_run=retain_run):
                case = self.case()
                parent = str(uuid.uuid4())
                # A disposable partial restore, not an application proposal.
                with sqlite3.connect(case.legacy.db) as cx:
                    if retain_run:
                        cx.execute("INSERT INTO v3_runs(id,revision_id,request_id,request_digest,state) "
                                   "VALUES (?, 'missing-revision', 'restored-request', 'digest', 'hold')", (parent,))
                    cx.execute("INSERT INTO v3_timing_plans VALUES ('plan',?,'request','digest','{}','hash',1)", (parent,))
                self.held(case.legacy, "missing owners")

    def test_valid_timing_family_cannot_hide_queued_work_or_original_receipt(self):
        case = self.case()
        run = case.create()
        self.held(case.legacy, "V3 run is queued or running")
        claim = case.store.claim_next(run)
        case.store.record_fixture_dispatch(claim)
        case.store.accept_fixture(claim, "original_offline_receipt")
        self.held(case.legacy, "operation or receipt remains unresolved")
        self.assertEqual(case.store.get_run(run)["nodes"][0]["state"], "accepted")

    def test_valid_timing_family_cannot_hide_asset_review_or_director_guard_loss(self):
        for trigger in ("v3_assets_no_replace_v1", "v3_review_decisions_no_replace", "v3_director_jobs_no_replace"):
            with self.subTest(trigger=trigger):
                case = self.case()
                DirectorJournal(case.store); ReviewService(case.store)
                with case.legacy.tx() as cx:
                    cx.execute("DROP TRIGGER " + trigger)
                self.held(case.legacy, "asset-history contract|review contract|director contract")


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")), "Actual local media tools required")
class TimingPredecessorReaders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = tempfile.TemporaryDirectory()
        cls.motion = Path(cls.source.name) / "calibration.mp4"
        ToolRunner().run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
            "testsrc2=size=160x240:rate=24:duration=15", "-an", "-c:v", "libx264", "-preset", "ultrafast",
            "-threads", "2", "-pix_fmt", "yuv420p", str(cls.motion)], cwd=cls.motion.parent)
        cls.metadata = probe_video(cls.motion)

    @classmethod
    def tearDownClass(cls):
        cls.source.cleanup()

    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("No network in predecessor fixtures")))
        self.enterContext(patch.dict(os.environ, {"PATH": os.environ.get("PATH", os.defpath),
            "CUTLINE_V3_OFFLINE": "1", "CUTLINE_ENABLE_LIVE": "0"}, clear=True))
        self.temporary = tempfile.TemporaryDirectory(); self.addCleanup(self.temporary.cleanup)
        self.legacy = Store(Path(self.temporary.name) / "studio")
        self.studio = Studio(self.legacy, "local-fixture-only")
        self.api = api_for(self.studio, None, "default", self.legacy)
        self.store, self.assets = self.api.store, self.api.assets
        self.source_asset = self.assets.ingest(self.motion, asset_id="original_calibration", kind="video",
                                              metadata=self.metadata, provenance="synthetic_offline")
        self.manifest = fixture_manifest(2)
        parent = self.api.preview({"api_version": API_VERSION, "mode": "offline", "manifest": self.manifest,
                                  "asset_bindings": {s["id"]: self.source_asset.revision_id for s in self.manifest["shots"]}})
        self.parent = self.api.admit({"api_version": API_VERSION, "plan_id": parent["plan_id"],
                                     "request_id": "original", "confirmed_offline": True})["id"]
        handlers = offline_handlers()
        def hold_parent(*_):
            raise MediaError("EDITORIAL_FIXTURE_HOLD", "Retain this local fixture for an explicit edit.")
        handlers["timeline"] = hold_parent
        Worker(self.store, handlers=handlers).run_until_idle(self.parent)
        self.assertEqual(self.store.get_run(self.parent)["state"], "hold")
        self.service = TimingService(self.store, admission=self.api.admission)
        request = decisions(self.manifest, parent["digest"], [270, 180], request_id="explicit-edit",
                            reason="Keep the original nine-second observation; shorten the second to six seconds with explicitly shortened quiet coverage.")
        request["silence"][0]["duration_frames"] = 450
        request["silence"][0]["reason"] = "Explicitly choose fifteen seconds of quiet over the revised two-shot edit."
        self.plan = self.service.preview(self.parent, request)
        self.assertEqual(self.plan["timeline"]["duration_frames"], 450)

    def assert_no_spending(self):
        with self.legacy.tx(False) as cx:
            for table in ("budget_records", "v3_spend_reservations"):
                self.assertEqual(cx.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_attempts WHERE transport!='local'").fetchone()[0], 0)

    def test_exact_predecessor_preserves_unadmitted_history_and_has_no_timing_routes_or_consumer(self):
        before = timing_snapshot(self.legacy)
        original_run = self.store.get_run(self.parent)
        release.app.assert_idle(self.legacy.root, require_contract=True)
        with predecessor_modules(self) as (old_api, old_integration):
            legacy = Store(self.legacy.root, require_existing=True)
            api = old_api.V3API(legacy, old_api.TrustedScope(**self.store.scope.to_dict()), enabled=True)
            for method, path in (("get", "/api/v3/runs/" + self.parent + "/timing-plans"),
                                 ("get", "/api/v3/timing-plans/" + self.plan["plan_id"]),
                                 ("post", "/api/v3/timing-plans/" + self.plan["plan_id"] + "/admit")):
                with self.subTest(path=path), self.assertRaises(old_api.APIError) as caught:
                    getattr(api, method)(path, {}) if method == "post" else api.get(path)
                self.assertEqual((caught.exception.status, caught.exception.code), (404, "NOT_FOUND"))
            worker = old_integration.WorkspaceWorker(self.studio, None, "default", legacy)
            with patch.object(worker.legacy, "run", side_effect=AssertionError("No legacy work admitted")):
                self.assertFalse(worker.tick()); self.assertFalse(worker.tick())
            self.assertEqual(api.store.get_run(self.parent), original_run)
            self.assertEqual(len(api.store.list_runs()), 1)
        self.assertEqual(timing_snapshot(self.legacy), before)
        self.assertTrue(self.service.get(self.plan["plan_id"])["current_binding"])
        self.assert_no_spending()

    def test_exact_predecessor_executes_the_existing_child_contract_without_regenerating_sources(self):
        body = {"request_id": "admitted-edit", "confirmed_offline": True}
        child = self.service.admit(self.plan["plan_id"], body)["id"]
        history = timing_snapshot(self.legacy)
        parent = self.store.get_run(self.parent)
        with self.assertRaisesRegex(RuntimeError, "V3 run is queued or running"):
            release.app.assert_idle(self.legacy.root, require_contract=True)
        with predecessor_modules(self) as (old_api, old_integration):
            scope = old_api.TrustedScope(**self.store.scope.to_dict())
            api = old_api.V3API(Store(self.legacy.root, require_existing=True), scope, enabled=True)
            worker = old_integration.WorkspaceWorker(self.studio, None, "default", self.legacy)
            worker.v3.handlers.update(video=lambda *_: self.fail("Original video must be reused"),
                                      audio=lambda *_: self.fail("No speech purchase/synthesis is allowed"))
            for _ in range(20):
                if not worker.tick():
                    break
            run = api.store.get_run(child)
            self.assertEqual(run["state"], "review", run)
            self.assertEqual(api.store.get_run(self.parent), parent)
            self.assertEqual(api.store.create(old_api.ExecutionRevision.from_dict(self.plan["execution"]), request_id="admitted-edit"), child)
            timeline_asset = api.assets.get(api.store.artifact_for_run(child, "_timeline"))
            self.assertEqual(json.loads(api.assets.path(timeline_asset, verify=True).read_text()), self.plan["timeline"])
            output = api.artifact(child, api.store.artifact_for_run(child, "_render"))
            self.assertEqual(probe_video(output.path)["frame_count"], 450)
            for logical, source in self.plan["sources"].items():
                self.assertEqual(api.store.artifact_for_run(child, logical), source["revision_id"])
        self.assertEqual(timing_snapshot(self.legacy), history)
        self.assertEqual(self.service.admit(self.plan["plan_id"], body)["id"], child)
        before = self.legacy.db.read_bytes()
        release.app.assert_idle(self.legacy.root, require_contract=True)
        self.assertEqual(self.legacy.db.read_bytes(), before)
        self.assert_no_spending()


if __name__ == "__main__":
    unittest.main()
