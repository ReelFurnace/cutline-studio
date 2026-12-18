"""Reproduce #76 against exact published host; NOT a compatibility implementation.

Only disposable caller-authored fixtures. No network or host operation allowed.
Passing tests demonstrate the current safe refusal, not a release-ready fix.
"""
import builtins
import hashlib
import json
import unittest
from unittest.mock import patch
from test_v3_director_execution import BridgeFixture
import test_v3_director_journal as fixtures
import types
from test_release_lineage_history import old
release = types.SimpleNamespace(app=old)

class LineageHostBlocker(BridgeFixture, unittest.TestCase):
    def setUp(self):
        fixtures.DirectorJournalTests.setUp(self)

    def check_host(self, *, held):
        before = self.legacy.db.read_bytes()
        original = builtins.__import__
        def forbid_application_import(name, *args, **kwargs):
            if name == "cutline" or name.startswith("cutline."):
                raise AssertionError("Host cannot import app policy")
            return original(name, *args, **kwargs)
        with patch("builtins.__import__", side_effect=forbid_application_import), \
             patch.object(release.app, "invoke", side_effect=AssertionError("No host operation")), \
             patch.object(release.app, "write_production_file", side_effect=AssertionError("No host write")):
            if held:
                with self.assertRaisesRegex(RuntimeError, "Unknown V3 schema; compatible forward repair is required"):
                    release.app.assert_idle(self.legacy.root, require_contract=True)
            else:
                release.app.assert_idle(self.legacy.root, require_contract=True)
        self.assertEqual(self.legacy.db.read_bytes(), before)

    def test_predecessor_director_store_is_accepted_without_mutation(self):
        self.check_host(held=False)

    def test_empty_lineage_store_is_refused_without_mutation(self):
        self.setup_bridge()
        self.check_host(held=True)

    def test_actual_unadmitted_saved_plan_is_refused_without_mutation(self):
        self.setup_bridge()
        plan = self.prepare()
        self.assertTrue(plan["plan_id"])
        counts = self.lineage_counts()
        self.assertEqual(counts["v3_plan_lineage_plans"], 1)
        self.assertEqual(counts["v3_plan_lineage_admissions"], 0)
        self.assertEqual(counts["v3_runs"], 0)
        self.assertEqual(counts["budget_records"], 0)
        self.check_host(held=True)
        self.assertEqual(self.lineage_counts(), counts)

    def test_actual_admitted_plan_and_queued_run_are_retained(self):
        self.setup_bridge()
        self.admit()
        counts = self.lineage_counts()
        self.assertEqual(counts["v3_plan_lineage_admissions"], 1)
        self.assertEqual(counts["v3_runs"], 1)
        self.assertEqual(counts["budget_records"], 0)
        self.check_host(held=True)
        self.assertEqual(self.lineage_counts(), counts)

    def test_exact_literal_family_fingerprint_has_22_objects(self):
        self.setup_bridge()
        with self.legacy.tx(False) as cx:
            objects = sorted((n, k, t, " ".join(s.strip().rstrip(";").split()) if s else None)
                             for n, k, t, s in cx.execute("SELECT name,type,tbl_name,sql FROM sqlite_master "
                                 "WHERE lower(name) GLOB 'v3_plan_lineage_*' OR lower(tbl_name) GLOB 'v3_plan_lineage_*'"))
        self.assertEqual(len(objects), 22)
        digest = hashlib.sha256(json.dumps(objects, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(digest, "8a010fa7c189d7c179c7e0fb294b8d4973f75a4dcf4670d53cc9dc7632b46ba6")
        mapping = {row[0]: row[1:] for row in objects}
        documented_digest = hashlib.sha256(json.dumps(mapping, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(documented_digest, "b3b4447bc5ea3b2d4622cb10024fc965ff1f8952e64c4e0410da3e1a78c3ad4c")
        self.check_host(held=True)

    def test_missing_immutable_guard_is_still_refused(self):
        self.setup_bridge()
        self.prepare()
        with self.legacy.tx() as cx:
            cx.execute("DROP TRIGGER v3_plan_lineage_plans_no_update")
        self.check_host(held=True)

if __name__ == "__main__":
    unittest.main()
