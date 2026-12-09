"""Read-only host checks against ordinary disposable asset-history schemas."""
import builtins
import hashlib
import json
import tempfile
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3 import asset_history
from cutline.v3.review_service import ReviewService
import test_release_deploy as release
import test_v3_runtime as runtime


class AssetHistoryPreflight(unittest.TestCase):
    def case(self):
        case = runtime.RuntimeTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def assert_held_unchanged(self, store, reason="asset-history contract"):
        before = store.db.read_bytes()
        with self.assertRaisesRegex(RuntimeError, reason):
            release.app.assert_idle(store.root, require_contract=True)
        self.assertEqual(store.db.read_bytes(), before)

    def test_exact_asset_table_indexes_and_guards_match_host_fingerprint(self):
        objects = sorted((name, kind, "v3_assets", sql)
                         for name, (kind, sql) in asset_history._asset_expected().items())
        self.assertEqual(len(objects), 7)
        self.assertEqual(hashlib.sha256(json.dumps(objects, separators=(",", ":")).encode()).hexdigest(),
                         release.app.ASSET_HISTORY_FINGERPRINT)
        case = self.case()
        before = case.legacy.db.read_bytes()
        release.app.assert_idle(case.legacy.root, require_contract=True)
        self.assertEqual(case.legacy.db.read_bytes(), before)

    def test_retained_assets_and_review_history_are_read_without_imports_or_writes(self):
        case = self.case()
        saved = case.input_asset(kind="json")
        ReviewService(case.store)
        path = case.assets.path(saved)
        before = case.legacy.db.read_bytes(), path.read_bytes()
        original_import = builtins.__import__

        def no_application_import(name, *args, **kwargs):
            if name == "cutline" or name.startswith("cutline."):
                raise AssertionError("The host must not import repository application code")
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=no_application_import), \
                patch.object(release.app, "invoke") as invoke, \
                patch.object(release.app, "write_production_file") as write:
            release.app.assert_idle(case.legacy.root, require_contract=True)
        invoke.assert_not_called()
        write.assert_not_called()
        self.assertEqual((case.legacy.db.read_bytes(), path.read_bytes()), before)

    def test_legacy_only_store_does_not_gain_an_asset_graph(self):
        with tempfile.TemporaryDirectory() as temp:
            store = Store(temp)
            before = store.db.read_bytes()
            release.app.assert_idle(store.root, require_contract=True)
            self.assertEqual(store.db.read_bytes(), before)
            with store.tx(False) as cx:
                self.assertIsNone(cx.execute("SELECT name FROM sqlite_master WHERE name GLOB 'v3_asset*'").fetchone())

    def test_recognized_predecessor_is_held_without_automatic_upgrade(self):
        case = self.case()
        case.input_asset(kind="json")
        with case.legacy.tx() as cx:
            cx.execute("DROP TRIGGER " + asset_history.GUARD_NAME)
        self.assert_held_unchanged(case.legacy)
        self.assert_held_unchanged(case.legacy)

    def test_altered_guard_and_unknown_guard_version_are_held(self):
        for name in (asset_history.GUARD_NAME, "v3_assets_no_replace_v2"):
            with self.subTest(name=name):
                case = self.case()
                with case.legacy.tx() as cx:
                    cx.execute("DROP TRIGGER " + asset_history.GUARD_NAME)
                    cx.execute("CREATE TRIGGER " + name + " BEFORE INSERT ON v3_assets BEGIN SELECT 1; END")
                self.assert_held_unchanged(case.legacy)

    def test_missing_original_guard_or_index_is_not_recreated(self):
        for kind, name in (("TRIGGER", "v3_assets_no_update"), ("TRIGGER", "v3_assets_no_delete"),
                           ("INDEX", "v3_asset_attempt")):
            with self.subTest(name=name):
                case = self.case()
                with case.legacy.tx() as cx:
                    cx.execute("DROP " + kind + " " + name)
                self.assert_held_unchanged(case.legacy)

    def test_altered_asset_table_is_not_silently_accepted(self):
        case = self.case()
        case.input_asset(kind="json")
        with case.legacy.tx() as cx:
            cx.execute("ALTER TABLE v3_assets ADD COLUMN future_contract TEXT")
        self.assert_held_unchanged(case.legacy)

    def test_unknown_prefixed_or_attached_object_is_refused(self):
        statements = (
            "CREATE VIEW v3_assets_future AS SELECT revision_id FROM v3_assets",
            "CREATE INDEX unrecognized_asset_index ON v3_assets(asset_id)",
            "CREATE TRIGGER unrecognized_asset_guard BEFORE INSERT ON v3_assets BEGIN SELECT 1; END",
            "CREATE INDEX v3_asset_future ON runs(topic)",
        )
        for statement in statements:
            with self.subTest(statement=statement):
                case = self.case()
                with case.legacy.tx() as cx:
                    cx.execute(statement)
                self.assert_held_unchanged(case.legacy)

    def test_orphan_asset_prefixed_objects_without_graph_are_refused_intact(self):
        statements = (
            "CREATE TABLE v3_assets_future(value TEXT)",
            "CREATE VIEW v3_assets_future AS SELECT id FROM runs",
            "CREATE INDEX v3_asset_future ON runs(topic)",
            "CREATE TRIGGER v3_assets_future AFTER INSERT ON runs BEGIN SELECT 1; END",
        )
        for statement in statements:
            with self.subTest(statement=statement), tempfile.TemporaryDirectory() as temp:
                store = Store(temp)
                with store.tx() as cx:
                    cx.execute(statement)
                self.assert_held_unchanged(store, "Unknown V3 schema|Incomplete V3 asset-history schema")

    def test_missing_graph_or_spending_dependency_is_refused(self):
        for table in ("v3_assets", "v3_nodes", "v3_spend_events"):
            with self.subTest(table=table):
                case = self.case()
                with case.legacy.tx() as cx:
                    cx.execute("DROP TABLE " + table)
                self.assert_held_unchanged(case.legacy, "Incomplete V3 schema")

    def test_correct_asset_guard_does_not_hide_queued_or_accepted_work(self):
        case = self.case()
        run = case.create()
        self.assert_held_unchanged(case.legacy, "V3 run is queued or running")
        claim = case.store.claim_next(run)
        case.store.record_fixture_dispatch(claim)
        case.store.accept_fixture(claim, "retained_synthetic_receipt")
        self.assert_held_unchanged(case.legacy, "operation or receipt remains unresolved")


if __name__ == "__main__":
    unittest.main()
