"""Isolated host-only lineage allowance; does not authorize V2 execution."""
import ast
from contextlib import closing
import builtins
import hashlib
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from test_v3_director_execution import BridgeFixture, DirectorLineageMediaTests
import test_v3_director_journal as journal
import test_release_deploy as release

PREDECESSOR = Path(__file__).parent / "fixtures/lineage_host_predecessor_c78acb6.py"
loader = importlib.machinery.SourceFileLoader("lineage_predecessor", str(PREDECESSOR))
spec = importlib.util.spec_from_loader(loader.name, loader)
old = importlib.util.module_from_spec(spec)
loader.exec_module(old)

class Fixture(BridgeFixture, unittest.TestCase):
    def setUp(self):
        journal.DirectorJournalTests.setUp(self)
        self.setup_bridge()

def check(test, fixture, reason=None, helper=None):
    helper = helper or release.app
    before = fixture.legacy.db.read_bytes()
    original = builtins.__import__
    def no_app(name, *args, **kwargs):
        if name == "cutline" or name.startswith("cutline."):
            raise AssertionError("Host cannot import application code")
        return original(name, *args, **kwargs)
    with patch("builtins.__import__", side_effect=no_app), \
         patch.object(helper, "invoke", side_effect=AssertionError("No host action")), \
         patch.object(helper, "write_production_file", side_effect=AssertionError("No host writes")):
        if reason:
            with test.assertRaisesRegex(RuntimeError, reason):
                helper.assert_idle(fixture.legacy.root, require_contract=True)
        else:
            helper.assert_idle(fixture.legacy.root, require_contract=True)
    test.assertEqual(before, fixture.legacy.db.read_bytes())

def mutate(fixture, sql, parameters=()):
    # Model damaged restoration in an isolated disposable store only. Preserve
    # exact original DDL after mutation, so metadata checks must catch it.
    with closing(sqlite3.connect(fixture.legacy.db)) as db, db:
        guards = list(db.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger'"))
        for name, _ in guards:
            db.execute('DROP TRIGGER "' + name + '"')
        db.execute("PRAGMA ignore_check_constraints=ON")
        db.execute(sql, parameters)
        for _, ddl in guards:
            db.execute(ddl)

class LineageHostTests(unittest.TestCase):
    def case(self):
        f = Fixture(); f.setUp(); self.addCleanup(f.doCleanups)
        return f

    def test_empty_saved_and_stale_plan_history_are_read_only(self):
        f = self.case()
        check(self, f)
        plan = f.prepare()
        check(self, f)
        f.bridge.clock = lambda: plan["expires_at"] + 1
        self.assertFalse(f.bridge.plan(plan["plan_id"])["current_binding"])
        check(self, f)
        f.assertion("LINEAGE_PLAN_EXPIRED", f.admit, plan)
        self.assertEqual(f.lineage_counts()["budget_records"], 0)
        check(self, f, "Unknown V3 schema", old)

    def test_admitted_queued_run_still_holds_then_cancelled_run_is_readable(self):
        f = self.case(); run = f.admit()
        check(self, f, "V3 run is queued or running")
        with f.store.tx() as db:
            db.execute("UPDATE v3_runs SET state='cancelled' WHERE id=?", (run["id"],))
        check(self, f)
        self.assertEqual(f.bridge.lineage(run["id"])["origin"]["root_run_id"], run["id"])

    def test_fingerprint_and_original_image_switch_logic_are_pinned(self):
        self.assertEqual(hashlib.sha256(PREDECESSOR.read_bytes()).hexdigest(),
            "8c9bc3b8f116ffa02d4ddb7d7066a32948790c549fd7355d4bdda58ccdafdd9d")
        self.assertEqual(release.app.LINEAGE_SCHEMA_FINGERPRINT,
            "8a010fa7c189d7c179c7e0fb294b8d4973f75a4dcf4670d53cc9dc7632b46ba6")
        for name in ("REVIEW_SCHEMA_FINGERPRINT", "ASSET_HISTORY_FINGERPRINT",
                     "DIRECTOR_SCHEMA_FINGERPRINT", "TIMING_SCHEMA_FINGERPRINT"):
            self.assertEqual(getattr(release.app, name), getattr(old, name))
        sources = [ast.parse(p.read_text()) for p in (PREDECESSOR, release.path)]
        for name in ("deploy", "switch", "assert_gate_image", "write_override"):
            nodes = [next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name) for tree in sources]
            if name == "deploy":
                # Managed launches must be routed while the SAME outer mutex
                # is held. Allow only that explicit prologue difference.
                # Continue comparing the entire remaining legacy function AST,
                # including idle checks, same-image, rollback and activation.
                original = next(n for n in nodes[0].body if isinstance(n, ast.With))
                self.assertEqual(ast.dump(original.body[0]), ast.dump(ast.parse(
                    "fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)").body[0]))
                route = ast.parse("with host_release_mutex() as lock:\n"
                    "    if managed_config_present():\n"
                    "        return managed_deploy(sha, image, username, token, lock)").body[0]
                original.items = route.items
                original.body[0] = route.body[0]
            self.assertEqual(ast.dump(nodes[0]), ast.dump(nodes[1]), name)

    def test_incomplete_prerequisites_are_held(self):
        for table in ("v3_plan_lineage_schema", "v3_plan_lineage_plans", "v3_director_jobs",
                      "v3_timing_plans", "v3_spend_events", "v3_execution_revisions"):
            with self.subTest(table=table):
                f = self.case()
                with closing(sqlite3.connect(f.legacy.db)) as db, db:
                    db.execute("DROP TABLE " + table)
                check(self, f, "Incomplete V3|incomplete")

    def test_changed_guard_or_attached_object_is_held(self):
        for sql in ("DROP TRIGGER v3_plan_lineage_plans_no_update",
                    "CREATE INDEX unrelated_index ON v3_plan_lineage_plans(created)",
                    "CREATE VIEW V3_PLAN_LINEAGE_ORPHAN AS SELECT 1",
                    "ALTER TABLE v3_plan_lineage_plans ADD COLUMN future TEXT"):
            with self.subTest(sql=sql):
                f = self.case()
                with closing(sqlite3.connect(f.legacy.db)) as db, db:
                    db.execute(sql)
                check(self, f, "lineage contract")

    def test_case_variant_orphan_without_family_is_held(self):
        for sql in ("CREATE TABLE V3_PLAN_LINEAGE_FUTURE(x TEXT)",
                    "CREATE VIEW V3_PLAN_LINEAGE_FUTURE AS SELECT 1",
                    "CREATE INDEX V3_PLAN_LINEAGE_FUTURE ON runs(state)"):
            with self.subTest(sql=sql):
                f = Fixture(); journal.DirectorJournalTests.setUp(f); self.addCleanup(f.doCleanups)
                with closing(sqlite3.connect(f.legacy.db)) as db, db:
                    db.execute(sql)
                check(self, f, "Incomplete V3 lineage")

    def test_metadata_scope_version_contract_and_large_values_hold(self):
        for column, value in (("version", 2), ("contract", "future"),
                              ("scope", '{"account_id":"other","workspace_id":"default"}'),
                              ("scope", "x" * 1000000)):
            with self.subTest(column=column, value=str(value)[:30]):
                f = self.case()
                mutate(f, "UPDATE v3_plan_lineage_schema SET " + column + "=?", (value,))
                check(self, f, "lineage version or workspace")
        f = self.case()
        mutate(f, "UPDATE v3_workspace SET account_id=?", ("x" * 1000000,))
        check(self, f, "lineage workspace identity")

    def test_missing_director_or_execution_owners_hold(self):
        f = self.case(); f.prepare()
        mutate(f, "UPDATE v3_plan_lineage_plans SET job_id='missing'")
        check(self, f, "missing director evidence")
        f = self.case(); run = f.admit()
        with f.store.tx() as db:
            db.execute("UPDATE v3_runs SET state='cancelled' WHERE id=?", (run["id"],))
        mutate(f, "UPDATE v3_runs SET revision_id='missing' WHERE id=?", (run["id"],))
        check(self, f, "execution owner")

    def test_legacy_unknown_receipt_remains_a_hold(self):
        f = self.case(); f.prepare()
        # Existing repository fixture method creates a valid legacy run.
        # This test uses the original release fixture's exact insert schema.
        with f.legacy.tx() as db:
            db.execute("INSERT INTO runs(id,topic,state,voice,mode,cap) VALUES('receipt-run','fixture','hold','Kore','fixture',0)")
            db.execute("INSERT INTO steps(run_id,name,ordinal,state) VALUES('receipt-run','script',1,'uncertain')")
        check(self, f, "provider operation or unknown purchase")

    def test_original_v3_receipt_is_preserved_and_held(self):
        f = self.case(); run = f.admit()
        claim = f.store.claim_next(run["id"])
        f.store.record_fixture_dispatch(claim)
        f.store.accept_fixture(claim, "original_offline_receipt")
        with f.store.tx() as db:
            db.execute("UPDATE v3_runs SET state='hold' WHERE id=?", (run["id"],))
        check(self, f, "operation or receipt remains unresolved")
        with f.store.tx(False) as db:
            self.assertEqual(db.execute("SELECT receipt FROM v3_attempts WHERE id=?", (claim.attempt_id,)).fetchone()[0],
                             "original_offline_receipt")

    def test_relational_depth_eight_allowed_nine_held(self):
        # Host checks relational metadata, not application JSON eligibility.
        # Synthetic ancestry isolates the SQL bound; real admission/export is
        # exercised separately by LineageHostMediaTests.
        f = self.case(); root = f.admit()
        with f.store.tx() as db:
            db.execute("UPDATE v3_runs SET state='cancelled' WHERE id=?", (root["id"],))
            revision, digest = db.execute("SELECT revision_id,request_digest FROM v3_runs WHERE id=?", (root["id"],)).fetchone()
            plan = db.execute("SELECT plan_id FROM v3_plan_lineage_admissions").fetchone()[0]
        parent = root["id"]
        for depth in range(1, 10):
            rid, request, timing = "relational-run-" + str(depth), "relational-request-" + str(depth), "relational-timing-" + str(depth)
            with f.store.tx() as db:
                db.execute("INSERT INTO v3_runs(id,revision_id,request_id,request_digest,state) VALUES(?,?,?,?,'cancelled')",
                           (rid, revision, request, digest))
                db.execute("INSERT INTO v3_timing_plans VALUES(?,?,?,?,?,?,?)",
                           (timing, parent, request, digest, "{}", "not-a-service-proof", 1))
                db.execute("INSERT INTO v3_plan_lineage_edits VALUES(?,?,?,?,?,?,?)",
                           (request, timing, parent, plan, "{}", "not-a-service-proof", 1))
            check(self, f, "ancestry" if depth == 9 else None)
            parent = rid

class LineageHostMediaTests(BridgeFixture, unittest.TestCase):
    setUpClass = classmethod(DirectorLineageMediaTests.setUpClass.__func__)
    tearDownClass = classmethod(DirectorLineageMediaTests.tearDownClass.__func__)
    setUp = DirectorLineageMediaTests.setUp
    timing_request = DirectorLineageMediaTests.timing_request
    timing_plan = DirectorLineageMediaTests.timing_plan

    def test_actual_populated_root_edit_export_and_restored_copy(self):
        from cutline.v3.worker import Worker
        from cutline.v3.render import offline_handlers
        check(self, self)
        proposal = self.timing_plan()
        child = self.bridge.admit_edit(proposal["plan_id"], self.confirmation("host-measured-edit"))["id"]
        check(self, self, "V3 run is queued or running")
        Worker(self.store, handlers=offline_handlers()).run_until_idle(child)
        self.assertEqual(self.store.get_run(child)["state"], "review")
        check(self, self)
        origin = self.bridge.lineage(child)["origin"]
        self.assertEqual(origin["root_run_id"], self.parent)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "restored"
            shutil.copytree(self.legacy.root, target)
            before = (target / "studio.sqlite3").read_bytes()
            release.app.assert_idle(target, require_contract=True)
            self.assertEqual(before, (target / "studio.sqlite3").read_bytes())
        check(self, self, "Unknown V3 schema", old)

    def test_parent_mismatch_cycle_and_wrong_root_are_held(self):
        for mutation in ("parent", "cycle", "root"):
            with self.subTest(mutation=mutation):
                # Each case uses a clean copied populated media fixture.
                f = LineageHostMediaTests(); f.setUp(); self.addCleanup(f.doCleanups)
                proposal = f.timing_plan()
                child = f.bridge.admit_edit(proposal["plan_id"], f.confirmation("host-edit-" + mutation))["id"]
                with f.store.tx() as db:
                    db.execute("UPDATE v3_runs SET state='cancelled' WHERE id=?", (child,))
                if mutation == "parent":
                    mutate(f, "UPDATE v3_plan_lineage_edits SET parent_run_id='missing'")
                    reason = "parent ownership"
                elif mutation == "root":
                    other = f.bridge.prepare(f.job_id, f.confirmation("other-root"))["plan_id"]
                    mutate(f, "UPDATE v3_plan_lineage_edits SET root_plan_id=?", (other,))
                    reason = "ancestry"
                else:
                    mutate(f, "UPDATE v3_plan_lineage_edits SET parent_run_id=?", (child,))
                    mutate(f, "UPDATE v3_timing_plans SET parent_run_id=?", (child,))
                    reason = "ancestry"
                check(self, f, reason)
