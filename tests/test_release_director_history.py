"""Read-only rollout recognition of the bounded offline director journal.

Only disposable stores and retained exact predecessor source are exercised.
The helper is not installed and no container, registry or provider is contacted.
"""
import builtins
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.director_journal import DirectorJournal, OfflineImportedResponses, _OBJECTS, _expected_schema
from cutline.v3.review_service import ReviewService
from cutline.v3.store import V3Store
import test_release_deploy as release
import test_v3_director_journal as journal
import test_v3_runtime as runtime


ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = ROOT / "tests/fixtures/director_predecessor_cf460ca"
TABLES = tuple(name for name, (kind, _) in _OBJECTS.items() if kind == "table")


class DirectorHistoryPreflight(unittest.TestCase):
    def case(self):
        case = journal.DirectorJournalTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def assert_held_unchanged(self, store, reason):
        before = store.db.read_bytes()
        with self.assertRaisesRegex(RuntimeError, reason):
            release.app.assert_idle(store.root, require_contract=True)
        self.assertEqual(store.db.read_bytes(), before)

    def snapshot(self, store):
        with store.tx(False) as cx:
            return {
                "rows": {name: [tuple(row) for row in cx.execute("SELECT * FROM " + name + " ORDER BY rowid")]
                         for name in TABLES},
                "objects": [tuple(row) for row in cx.execute(
                    "SELECT name,type,tbl_name,sql FROM sqlite_master "
                    "WHERE name GLOB 'v3_director_*' OR tbl_name GLOB 'v3_director_*' ORDER BY name")],
            }

    def test_exact_runtime_and_host_fingerprint_include_all_37_objects(self):
        objects = sorted((name, *spec) for name, spec in _expected_schema().items())
        self.assertEqual(len(objects), 37)
        self.assertEqual(hashlib.sha256(json.dumps(objects, separators=(",", ":")).encode()).hexdigest(),
                         release.app.DIRECTOR_SCHEMA_FINGERPRINT)
        case = self.case()
        before = case.legacy.db.read_bytes()
        release.app.assert_idle(case.legacy.root, require_contract=True)
        self.assertEqual(case.legacy.db.read_bytes(), before)

    def test_retained_completed_queued_and_uncertain_imports_stay_read_only(self):
        case = self.case()
        finished = case.job(request="finished", responses=["invalid JSON", case.raw])
        self.assertEqual(case.service.execute(finished)["state"], "valid_draft")
        case.job(request="queued")
        uncertain = case.job(request="uncertain")
        with patch.object(OfflineImportedResponses, "__call__", side_effect=RuntimeError("local fixture unavailable")):
            self.assertEqual(case.service.execute(uncertain)["state"], "uncertain")
        ReviewService(case.store)
        before = case.legacy.db.read_bytes()
        original_import = builtins.__import__

        def no_application_import(name, *args, **kwargs):
            if name == "cutline" or name.startswith("cutline."):
                raise AssertionError("Host preflight must not import the application")
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=no_application_import), \
                patch.object(release.app, "invoke") as invoke, \
                patch.object(release.app, "write_production_file") as write:
            release.app.assert_idle(case.legacy.root, require_contract=True)
        invoke.assert_not_called(); write.assert_not_called()
        self.assertEqual(case.legacy.db.read_bytes(), before)

    def test_interrupted_final_local_intent_is_retained_without_automatic_retry(self):
        class Interrupted(BaseException):
            pass
        case = self.case()
        job_id = case.job()
        with patch.object(OfflineImportedResponses, "__call__", side_effect=Interrupted):
            with self.assertRaises(Interrupted):
                case.service.execute(job_id)
        self.assertEqual(case.service.view(job_id)["state"], "uncertain")
        before = self.snapshot(case.legacy)
        with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("Do not retry")):
            release.app.assert_idle(case.legacy.root, require_contract=True)
        self.assertEqual(self.snapshot(case.legacy), before)
        self.assertEqual(case.counts()["budget_records"], 0)

    def test_request_rejected_before_attempt_is_a_complete_terminal_history(self):
        case = self.case()
        case.brief = {}
        job_id = case.job()
        self.assertEqual(case.service.execute(job_id)["state"], "invalid_request")
        self.assertEqual(case.counts()["v3_director_intents"], 0)
        self.assertEqual(case.counts()["v3_director_results"], 1)
        before = case.legacy.db.read_bytes()
        release.app.assert_idle(case.legacy.root, require_contract=True)
        self.assertEqual(case.legacy.db.read_bytes(), before)

    def test_legacy_only_database_does_not_gain_a_journal(self):
        with TemporaryDirectory() as temp:
            store = Store(temp)
            before = store.db.read_bytes()
            release.app.assert_idle(store.root, require_contract=True)
            self.assertEqual(store.db.read_bytes(), before)
            with store.tx(False) as cx:
                self.assertIsNone(cx.execute("SELECT name FROM sqlite_master WHERE name GLOB 'v3_director_*'").fetchone())

    def test_missing_or_changed_guard_and_altered_table_are_held_intact(self):
        changes = (
            "DROP TRIGGER v3_director_intents_no_replace",
            "DROP TRIGGER v3_director_results_no_update",
            "ALTER TABLE v3_director_contexts ADD COLUMN future_authority TEXT",
        )
        for change in changes:
            with self.subTest(change=change):
                case = self.case()
                with case.legacy.tx() as cx:
                    cx.execute(change)
                self.assert_held_unchanged(case.legacy, "director contract")
        case = self.case()
        with case.legacy.tx() as cx:
            cx.execute("DROP TRIGGER v3_director_jobs_no_replace")
            cx.execute("CREATE TRIGGER v3_director_jobs_no_replace BEFORE INSERT ON v3_director_jobs BEGIN SELECT 1; END")
        self.assert_held_unchanged(case.legacy, "director contract")

    def test_partial_journal_or_missing_core_dependency_is_not_recreated(self):
        for table in ("v3_director_results", "v3_assets", "v3_spend_events"):
            with self.subTest(table=table):
                case = self.case()
                with case.legacy.tx() as cx:
                    cx.execute("DROP TABLE " + table)
                self.assert_held_unchanged(case.legacy, "Incomplete V3 schema")

    def test_prefixed_and_unprefixed_attached_unknown_objects_are_held(self):
        statements = (
            "CREATE VIEW v3_director_future AS SELECT id FROM v3_director_contexts",
            "CREATE INDEX unrelated_lookup ON v3_director_contexts(created)",
            "CREATE TRIGGER unrelated_guard BEFORE INSERT ON v3_director_jobs BEGIN SELECT 1; END",
            "CREATE INDEX v3_director_future ON runs(topic)",
        )
        for statement in statements:
            with self.subTest(statement=statement):
                case = self.case()
                with case.legacy.tx() as cx:
                    cx.execute(statement)
                self.assert_held_unchanged(case.legacy, "director contract")

    def test_orphan_prefixed_objects_without_journal_are_held_intact(self):
        statements = (
            "CREATE TABLE v3_director_future(value TEXT)",
            "CREATE VIEW v3_director_future AS SELECT id FROM runs",
            "CREATE INDEX v3_director_future ON runs(topic)",
            "CREATE TRIGGER v3_director_future AFTER INSERT ON runs BEGIN SELECT 1; END",
        )
        for statement in statements:
            with self.subTest(statement=statement), TemporaryDirectory() as temp:
                store = Store(temp)
                with store.tx() as cx:
                    cx.execute(statement)
                self.assert_held_unchanged(store, "Unknown V3 schema|Incomplete V3 director schema")

    def test_wrong_metadata_contract_scope_or_missing_singleton_is_held(self):
        changes = (
            ("UPDATE v3_director_schema SET contract=?", ("future-director",)),
            ("UPDATE v3_director_schema SET scope=?", ('{"account_id":"another","workspace_id":"default"}',)),
            ("UPDATE v3_director_schema SET scope=?", ('{ "account_id": "owner", "workspace_id": "default" }',)),
            ("DELETE FROM v3_director_schema", ()),
        )
        for statement, parameters in changes:
            with self.subTest(statement=statement, parameters=parameters):
                case = self.case()
                guard = "v3_director_schema_no_delete" if statement.startswith("DELETE") else "v3_director_schema_no_update"
                with case.legacy.tx() as cx:
                    cx.execute("DROP TRIGGER " + guard)
                    cx.execute(statement, parameters)
                    cx.execute(_OBJECTS[guard][1])
                self.assert_held_unchanged(case.legacy, "version or workspace")

    def test_missing_context_job_intent_and_result_owners_are_refused(self):
        fixtures = (
            ("v3_director_contexts", ("context", "request", "digest", "missing", "{}", "hash", 1)),
            ("v3_director_jobs", ("job", "request", "digest", "missing", "{}", "hash", 1)),
            ("v3_director_intents", ("intent", "missing", 1, "{}", "hash", 1)),
            ("v3_director_responses", ("missing", "{}", "hash", 1)),
            ("v3_director_assessments", ("missing", "{}", "hash", 1)),
            ("v3_director_results", ("missing", "{}", "hash", 1)),
        )
        for table, values in fixtures:
            with self.subTest(table=table):
                case = self.case()
                # Disposable incomplete restore fixture, using SQLite's default
                # foreign-key setting. The helper must retain it without repair.
                with sqlite3.connect(case.legacy.db) as cx:
                    cx.execute("INSERT INTO " + table + " VALUES (" + ",".join("?" for _ in values) + ")", values)
                self.assert_held_unchanged(case.legacy, "missing owners")

    def test_assessment_requires_its_response_even_when_intent_exists(self):
        case = self.case()
        job_id = case.job()
        with case.legacy.tx() as cx:
            cx.execute("INSERT INTO v3_director_intents VALUES ('intent',?,1,'{}','hash',1)", (job_id,))
            cx.execute("INSERT INTO v3_director_assessments VALUES ('intent','{}','hash',1)")
        self.assert_held_unchanged(case.legacy, "missing owners")

    def test_terminal_result_requires_all_attempt_receipts_and_assessments(self):
        for with_response in (False, True):
            with self.subTest(with_response=with_response):
                case = self.case()
                job_id = case.job()
                with case.legacy.tx() as cx:
                    cx.execute("INSERT INTO v3_director_intents VALUES ('intent',?,1,'{}','hash',1)", (job_id,))
                    if with_response:
                        cx.execute("INSERT INTO v3_director_responses VALUES ('intent','{}','hash',1)")
                    cx.execute("INSERT INTO v3_director_results VALUES (?,'{}','hash',1)", (job_id,))
                self.assert_held_unchanged(case.legacy, "missing earlier evidence")

    def test_later_correction_cannot_hide_a_gap_or_unassessed_prior_intent(self):
        for ordinals in ((2,), (1, 3), (1, 2)):
            with self.subTest(ordinals=ordinals):
                case = self.case()
                job_id = case.job()
                with case.legacy.tx() as cx:
                    for ordinal in ordinals:
                        cx.execute("INSERT INTO v3_director_intents VALUES (?,?,?,'{}','hash',1)",
                                   ("intent" + str(ordinal), job_id, ordinal))
                self.assert_held_unchanged(case.legacy, "attempt order is incomplete|missing earlier evidence")

    def test_supported_director_family_cannot_hide_graph_queue_or_receipt_hold(self):
        case = runtime.RuntimeTests(); case.setUp(); self.addCleanup(case.doCleanups)
        DirectorJournal(case.store)
        run = case.create()
        self.assert_held_unchanged(case.legacy, "V3 run is queued or running")
        claim = case.store.claim_next(run)
        case.store.record_fixture_dispatch(claim)
        case.store.accept_fixture(claim, "retained_offline_receipt")
        self.assert_held_unchanged(case.legacy, "operation or receipt remains unresolved")

    def test_supported_director_family_cannot_hide_changed_asset_or_review_guard(self):
        for trigger in ("v3_assets_no_replace_v1", "v3_review_decisions_no_replace"):
            with self.subTest(trigger=trigger):
                case = self.case()
                ReviewService(case.store)
                with case.legacy.tx() as cx:
                    cx.execute("DROP TRIGGER " + trigger)
                self.assert_held_unchanged(case.legacy, "asset-history contract|review contract")

    def predecessor_modules(self):
        record = json.loads((PREDECESSOR / "sha256.json").read_text())
        self.assertEqual(record["commit"], "cf460ca6fecb66b89ab6065f825752e204fa2328")
        for name, entry in record["copied"].items():
            self.assertEqual(hashlib.sha256((PREDECESSOR / name).read_bytes()).hexdigest(), entry["sha256"])
        for name, expected in record["unchanged"].items():
            self.assertEqual(hashlib.sha256((ROOT / name).read_bytes()).hexdigest(), expected,
                             "The tested predecessor dependency changed; preserve its historical source before extending compatibility: " + name)

        def load(name, filename):
            spec = importlib.util.spec_from_file_location(name, PREDECESSOR / filename)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            self.addCleanup(sys.modules.pop, name, None)
            spec.loader.exec_module(module)
            return module

        api = load("cutline.v3._director_predecessor_api", "api.py")
        with patch.dict(sys.modules, {"cutline.v3.api": api}):
            integration = load("cutline.v3._director_predecessor_integration", "integration.py")
        return api, integration

    def test_exact_predecessor_readers_preserve_complete_journal_and_omit_its_routes(self):
        case = self.case()
        job_id = case.job()
        case.service.execute(job_id)
        old_api, _ = self.predecessor_modules()
        before = self.snapshot(case.legacy)
        legacy = Store(case.legacy.root, require_existing=True)
        V3Store(legacy, case.store.scope)
        api = old_api.V3API(legacy, case.store.scope, enabled=True)
        for method, path in (("get", "/api/v3/director/jobs"),
                             ("get", "/api/v3/director/jobs/" + job_id),
                             ("post", "/api/v3/director/jobs/" + job_id + "/resume")):
            with self.subTest(method=method, path=path), self.assertRaises(old_api.APIError) as caught:
                getattr(api, method)(path, {}) if method == "post" else api.get(path)
            self.assertEqual(caught.exception.code, "NOT_FOUND")
            self.assertEqual(caught.exception.status, 404)
        self.assertEqual(self.snapshot(legacy), before)
        self.assertEqual(api.get("/api/v3/runs")["runs"], [])

    def test_exact_predecessor_worker_does_not_dispatch_or_replay_retained_local_intent(self):
        class Interrupted(BaseException):
            pass
        case = self.case()
        job_id = case.job()
        with patch.object(OfflineImportedResponses, "__call__", side_effect=Interrupted):
            with self.assertRaises(Interrupted):
                case.service.execute(job_id)
        _, old_integration = self.predecessor_modules()
        before = self.snapshot(case.legacy)
        studio = SimpleNamespace(live=SimpleNamespace(deployment_enabled=False), v3_offline_enabled=True)
        worker = old_integration.WorkspaceWorker(studio, None, "default", case.legacy)
        with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("Do not replay")), \
                patch.object(worker.legacy, "run", side_effect=AssertionError("No run was admitted")):
            self.assertFalse(worker.tick())
            self.assertFalse(worker.tick())
        self.assertEqual(old_integration.capacity_snapshot(case.legacy), {})
        self.assertEqual(self.snapshot(case.legacy), before)
        self.assertEqual(case.counts()["v3_runs"], 0)
        self.assertEqual(case.counts()["budget_records"], 0)
        self.assertEqual(case.service.view(job_id)["state"], "uncertain")


if __name__ == "__main__":
    unittest.main()
