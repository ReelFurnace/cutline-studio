"""Historical source and mixed-version races run only against disposable data."""
from contextlib import closing
from hashlib import sha256
import importlib
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import ModuleType
import unittest
from unittest.mock import patch

from cutline import budget_contract
from cutline.account_budget import AccountBudget
from cutline.db import Conflict, Store
from cutline.v3.costing import BudgetLedger
from cutline.workspaces import Workspaces
from test_v3_costing import quote, reserve

FIXTURE = Path(__file__).parent / "fixtures" / "legacy_main_7d4911"
PACKAGE = "cutline_legacy_budget_fixture"
package = ModuleType(PACKAGE)
package.__path__ = [str(FIXTURE)]
sys.modules[PACKAGE] = package
# These supporting modules do not implement the historical accounting or claim
# boundary under test. No live provider or render method is called here.
for name in ("provider_settings", "providers", "media", "continuity"):
    sys.modules[PACKAGE + "." + name] = importlib.import_module("cutline." + name)
legacy_db = importlib.import_module(PACKAGE + ".db")
legacy_engine = importlib.import_module(PACKAGE + ".engine")


def ready(store, amount=20):
    rid = store.create("Historical writer fixture", "Kore", "live", 400)
    with store.tx() as cx:
        cx.execute("UPDATE runs SET state='running' WHERE id=?", (rid,))
    store.step(rid, "fixture", 0, "gemini", amount)
    return rid


def raw(db):
    return closing(sqlite3.connect(db, isolation_level=None))


class BudgetContractTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)

    def test_historical_source_bytes_match_reviewed_snapshot(self):
        hashes = json.loads((FIXTURE / "sha256.json").read_text())
        self.assertEqual(set(hashes), {"db.py", "engine.py", "schema.sql"})
        for name, expected in hashes.items():
            self.assertEqual(sha256((FIXTURE / name).read_bytes()).hexdigest(), expected)

    def test_populated_legacy_upgrade_is_atomic_idempotent_and_preserves_rows(self):
        old = legacy_db.Store(self.path)
        rid = ready(old)
        old.dispatch(rid, "fixture")
        old.transition(rid, "fixture", "accepted", receipt="existing-operation")
        with old.tx(False) as cx:
            before = {name: [tuple(r) for r in cx.execute("SELECT * FROM " + name)]
                      for name in ("budget_records", "steps", "submissions")}
        new = Store(self.path, require_existing=True)
        with new.tx(False) as cx:
            self.assertEqual(before, {name: [tuple(r) for r in cx.execute("SELECT * FROM " + name)] for name in before})
            self.assertEqual(cx.execute("SELECT version FROM cutline_budget_contract").fetchone()[0], 1)
        epoch = (self.path / budget_contract.MARKER).stat().st_ino
        Store(self.path, require_existing=True)
        self.assertEqual((self.path / budget_contract.MARKER).stat().st_ino, epoch)

    def test_old_store_rewrites_view_but_cannot_record_a_new_purchase(self):
        current = Store(self.path)
        reserve(BudgetLedger(current, "owner/default"), quote(amount=19_950_000), cap=3000)
        rid = ready(current)
        with self.assertRaises(Conflict):
            current.dispatch(rid, "fixture")
        old = legacy_db.Store(self.path, require_existing=True)
        with self.assertRaisesRegex(sqlite3.OperationalError, "cutline_writer_contract"):
            old.dispatch(rid, "fixture")
        with raw(current.db) as cx:
            self.assertEqual(cx.execute("SELECT state FROM steps WHERE run_id=?", (rid,)).fetchone()[0], "ready")
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT sum(ceiling) FROM v3_spend_reservations").fetchone()[0], 1995)
            view = cx.execute("SELECT sql FROM sqlite_master WHERE name='all_exposure'").fetchone()[0]
        # Reopening does not silently repair drift or recreate missing money.
        with self.assertRaisesRegex(Conflict, "spending writer contract"):
            Store(self.path, require_existing=True)
        with raw(current.db) as cx:
            self.assertEqual(cx.execute("SELECT sql FROM sqlite_master WHERE name='all_exposure'").fetchone()[0], view)

    def test_cached_old_writer_has_no_connection_local_purchase_authority(self):
        old = legacy_db.Store(self.path)
        rid = ready(old)
        current = Store(self.path, require_existing=True)
        with self.assertRaisesRegex(sqlite3.OperationalError, "cutline_writer_contract"):
            old.dispatch(rid, "fixture")
        with self.assertRaisesRegex(sqlite3.OperationalError, "cutline_writer_contract"):
            old.reserve_topic_suggestion(1)
        # No poisoned pre-try run claim: an old worker may claim and then hold
        # the purchase inside its normal per-run exception boundary.
        with old.tx() as cx:
            cx.execute("UPDATE runs SET state='queued' WHERE id=?", (rid,))
        worker = legacy_engine.Engine(old)
        calls = []
        folder = self.path / rid
        folder.mkdir()
        worker.run = lambda run: worker.stage(run, folder, "fixture", 0, "out.txt",
            lambda path: calls.append("unsafe transport"), provider="gemini", ceiling=20)
        with self.assertLogs(level="ERROR"):
            self.assertTrue(worker.tick())
        self.assertEqual(calls, [])
        with current.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT state FROM runs WHERE id=?", (rid,)).fetchone()[0], "hold")
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        next_run = old.create("Local work can still finish", "Kore", "fixture", 0)
        def local(run):
            with old.tx() as cx:
                cx.execute("UPDATE runs SET state='review' WHERE id=?", (run["id"],))
        worker.run = local
        self.assertTrue(worker.tick())
        self.assertEqual(old.view(next_run)["state"], "review")

    def test_old_writer_cannot_bypass_reservation_with_zero_paid_estimate(self):
        old = legacy_db.Store(self.path)
        rid = ready(old, amount=0)
        Store(self.path, require_existing=True)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "positive reserved purchase"):
            old.dispatch(rid, "fixture")
        with raw(old.db) as cx:
            self.assertEqual(cx.execute("SELECT state FROM steps WHERE run_id=?", (rid,)).fetchone()[0], "ready")

    def test_already_open_old_connection_recompiles_purchase_after_migration(self):
        old = legacy_db.Store(self.path)
        rid = ready(old)
        statement = "INSERT INTO budget_records(run_id,step,ceiling,disposition) VALUES (?,?,?,'reserved')"
        with raw(old.db) as before:
            before.executemany(statement, [])  # Compile/cache before the new trigger exists.
            Store(self.path, require_existing=True)
            with self.assertRaisesRegex(sqlite3.OperationalError, "cutline_writer_contract"):
                before.execute(statement, (rid, "fixture", 20))
            self.assertEqual(before.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

    def test_old_replacement_preserves_past_exposure_but_cannot_purchase_again(self):
        old = legacy_db.Store(self.path)
        rid = old.create("Historical replacement fixture", "Kore", "live", 400)
        with old.tx() as cx:
            cx.execute("UPDATE runs SET state='running' WHERE id=?", (rid,))
        old.step(rid, "script", 0, "gemini", 10)
        old.dispatch(rid, "script")
        old.transition(rid, "script", "rejected", reason=legacy_db.SCRIPT_TOKEN_LIMIT)
        old.hold(rid, "Retained rejected script")
        current = Store(self.path, require_existing=True)
        old.replace_rejected(rid, 10, kind="script_output")
        with old.tx() as cx:
            cx.execute("UPDATE runs SET state='running' WHERE id=?", (rid,))
        with self.assertRaisesRegex(sqlite3.OperationalError, "cutline_writer_contract"):
            old.dispatch(rid, "script")
        with current.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT sum(ceiling) FROM all_exposure").fetchone()[0], 10)
            self.assertEqual(cx.execute("SELECT count(*) FROM replaced_script_attempts").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT state FROM steps WHERE run_id=?", (rid,)).fetchone()[0], "ready")

    def test_contract_version_is_immutable_even_through_insert_or_replace(self):
        store = Store(self.path)
        for sql in ("UPDATE cutline_budget_contract SET version=2",
                    "DELETE FROM cutline_budget_contract",
                    "INSERT OR REPLACE INTO cutline_budget_contract VALUES (1,2)"):
            with self.subTest(sql=sql), self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"), store.tx() as cx:
                cx.execute(sql)
        with store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT version FROM cutline_budget_contract").fetchone()[0], 1)

    def test_missing_database_with_retained_epoch_is_not_recreated(self):
        store = Store(self.path)
        store.db.unlink()
        with self.assertRaises(Conflict):
            Store(self.path)
        self.assertFalse(store.db.exists())

    def test_new_writer_refuses_sibling_view_rewritten_by_old_reader(self):
        current = Store(self.path)
        catalog = Workspaces(current)
        wid = catalog.create("Sibling")
        child = catalog.store(wid)
        reserve(BudgetLedger(child, "owner/" + wid), quote(scope="owner/" + wid, amount=19_950_000), cap=3000)
        rid = ready(current)
        with self.assertRaises(Conflict):
            current.dispatch(rid, "fixture")
        legacy_db.Store(child.root, require_existing=True)  # Opening alone changes its view.
        with self.assertRaisesRegex(Conflict, "account spending ledger is unavailable"):
            current.dispatch(rid, "fixture")
        with current.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        with raw(child.db) as cx:
            self.assertEqual(cx.execute("SELECT sum(ceiling) FROM v3_spend_reservations").fetchone()[0], 1995)

    def test_sibling_validation_and_sum_share_one_schema_snapshot(self):
        store = Store(self.path)
        reserve(BudgetLedger(store, "owner/default"), quote(amount=19_950_000), cap=3000)
        with AccountBudget._read(store.db) as snapshot:
            legacy_db.Store(store.root, require_existing=True)
            # The old DDL committed after validation; this read still sees the
            # validated full union, not a newly prepared thin legacy view.
            self.assertEqual(snapshot.execute("SELECT sum(ceiling) FROM all_exposure").fetchone()[0], 1995)
        with self.assertRaises(Conflict):
            with AccountBudget._read(store.db):
                self.fail("A fresh snapshot accepted the incompatible view")

    def test_unknown_or_missing_contract_and_trigger_fail_without_reset(self):
        for damage in ("version", "trigger", "row", "marker"):
            with self.subTest(damage=damage), TemporaryDirectory(dir=self.path) as path:
                store = Store(path)
                with raw(store.db) as cx:
                    if damage == "version":
                        cx.execute("DROP TRIGGER cutline_budget_contract_no_update")
                        cx.execute("UPDATE cutline_budget_contract SET version=999")
                    elif damage == "trigger":
                        cx.execute("DROP TRIGGER cutline_budget_legacy_reserve")
                    elif damage == "row":
                        cx.execute("DROP TRIGGER cutline_budget_contract_no_delete")
                        cx.execute("DELETE FROM cutline_budget_contract")
                    else:
                        (store.root / budget_contract.MARKER).unlink()
                    before = list(cx.execute("SELECT name,sql FROM sqlite_master ORDER BY name"))
                with self.assertRaises(Conflict):
                    Store(path, require_existing=True)
                with raw(store.db) as cx:
                    self.assertEqual(list(cx.execute("SELECT name,sql FROM sqlite_master ORDER BY name")), before)

    def test_database_restore_before_contract_cannot_erase_file_epoch(self):
        old = legacy_db.Store(self.path)
        backup = self.path / "before.sqlite3"
        with raw(old.db) as source, raw(backup) as destination:
            source.backup(destination)
        Store(self.path, require_existing=True)
        with raw(backup) as source, raw(old.db) as destination:
            source.backup(destination)
        with self.assertRaises(Conflict):
            Store(self.path, require_existing=True)
        self.assertEqual((self.path / budget_contract.MARKER).read_bytes(), b"1\n")
        with raw(old.db) as cx:
            self.assertIsNone(cx.execute("SELECT 1 FROM sqlite_master WHERE name='cutline_budget_contract'").fetchone())

    def test_interrupted_installation_is_held_not_recreated(self):
        class Crash(BaseException):
            pass
        with patch("cutline.budget_contract.finish_install", side_effect=Crash):
            with self.assertRaises(Crash):
                Store(self.path)
        self.assertTrue((self.path / budget_contract.MARKER).exists())
        with self.assertRaises(Conflict):
            Store(self.path)
        with raw(self.path / "studio.sqlite3") as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0], 0)

    def test_old_accepted_receipt_and_local_reuse_remain_possible(self):
        old = legacy_db.Store(self.path)
        rid = ready(old)
        old.dispatch(rid, "fixture")
        old.transition(rid, "fixture", "accepted", receipt="original-operation")
        current = Store(self.path, require_existing=True)
        folder = self.path / rid
        folder.mkdir()
        calls = []
        class Adapter:
            def submit(self, _):
                raise AssertionError("Recovery created a purchase")
            def poll(self, receipt):
                calls.append(receipt)
                return {"status": "completed"}
            def download(self, path, result):
                path.write_bytes(b"previously purchased bytes")
        worker = legacy_engine.Engine(old, live=Adapter(), poll_delay=0)
        path = worker.stage({"id": rid}, folder, "fixture", 0, "output.mp4", None,
            provider="gemini", ceiling=20, shot={"prompt": "unused"})
        self.assertEqual(calls, ["original-operation"])
        digest = sha256(path.read_bytes()).hexdigest()
        worker.stage({"id": rid}, folder, "fixture", 0, "output.mp4", None,
            provider="gemini", ceiling=20, shot={"prompt": "unused"})
        self.assertEqual(calls, ["original-operation"])
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), digest)
        with current.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*),sum(ceiling) FROM budget_records").fetchone()[:], (1, 20))
            self.assertEqual(cx.execute("SELECT request_id FROM steps WHERE run_id=?", (rid,)).fetchone()[0], "original-operation")


if __name__ == "__main__":
    unittest.main()
