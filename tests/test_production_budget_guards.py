from contextlib import redirect_stderr
import io
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.public_accounts import Tenants
from cutline.server import main
from cutline.workspaces import Workspaces
import test_public_accounts


class ProductionBudgetGuards(unittest.TestCase):
    def test_production_does_not_initialize_missing_root_database(self):
        with TemporaryDirectory() as temp:
            path=Path(temp)/"unexpected-empty-volume"
            with patch.dict(os.environ,{"CUTLINE_REQUIRE_EXISTING_DATA":"1"},clear=True), \
                 patch("sys.argv",["cutline","--data",str(path)]), redirect_stderr(io.StringIO()) as stderr:
                with self.assertRaises(SystemExit) as result:
                    main()
            self.assertEqual(result.exception.code,2)
            self.assertIn("existing studio database is unavailable",stderr.getvalue())
            self.assertFalse(path.exists())

    def test_cached_store_never_recreates_missing_database(self):
        with TemporaryDirectory() as temp:
            store=Store(temp)
            store.db.unlink()
            with self.assertRaisesRegex(Conflict,"unavailable"):
                with store.tx(False) as cx:
                    cx.execute("SELECT 1")
            self.assertFalse(store.db.exists())

    def test_initialized_suggestion_ledger_is_not_recreated_if_missing(self):
        with TemporaryDirectory() as temp:
            store=Store(temp)
            store.reserve_topic_suggestion(10)
            with store.tx() as cx:
                cx.execute("DROP TABLE account_suggestion_spend")
            with self.assertRaisesRegex(Conflict,"suggestion ledger needs to be restored"):
                Store(temp,require_existing=True)
            # Normal Store reads now reject a corrupted money contract too.
            # Inspect the disposable SQLite file directly to prove that the
            # failed reopen did not silently create an empty spending ledger.
            with sqlite3.connect(store.db) as cx:
                self.assertIsNone(cx.execute("SELECT 1 FROM sqlite_master WHERE name='account_suggestion_spend'").fetchone())

    def test_established_account_root_not_recreated_after_loss(self):
        with TemporaryDirectory() as temp:
            root=Store(temp)
            tenants=Tenants(root,Workspaces(root))
            lost,healthy="a"*32,"b"*32
            path=tenants.workspaces(lost).root.root
            survivor=tenants.workspaces(healthy).root
            shutil.rmtree(path)  # disposable fixture deliberately simulates volume loss
            restarted=Tenants(root,Workspaces(root))
            with self.assertRaisesRegex(Conflict,"unavailable"):
                restarted.workspaces(lost)
            self.assertFalse(path.exists())
            with self.assertLogs(level="WARNING"):
                live=list(restarted.worklist([lost,healthy],skip_unavailable=True))
            self.assertIn(survivor.db,[store.db for _,_,store in live])

    def test_equal_workspace_eligibility_respects_independent_master_switch(self):
        harness=test_public_accounts.PublicAccountsTests()
        self.addCleanup(harness.doCleanups)
        harness.setUp()
        owner=harness.login(test_public_accounts.SUB_OWNER)
        member=harness.login("eligibility-test-member")
        for cookie in (owner,member):
            scope=harness.settings(cookie)["workspace_scope"]
            self.assertEqual(harness.post("/api/settings",harness.setup,cookie,scope)[0],200)
            self.assertEqual(harness.post("/api/providers/account-key",
                {"key":"fake-readiness-only-account-key-0011"},cookie,scope)[0],200)
        # A stale historical tier switch must neither exclude regular accounts
        # nor override the independent video and suggestion master switches.
        with patch.dict(os.environ,{"CUTLINE_PUBLIC_LIVE":"0","CUTLINE_ENABLE_LIVE":"1",
                                    "CUTLINE_ENABLE_TOPIC_SUGGESTIONS":"1"}):
            for cookie in (owner,member):
                data=harness.call("/api/runs",cookie=cookie)[2]
                self.assertTrue(data["live"])
                self.assertTrue(data["topic_suggestions"])
        with patch.dict(os.environ,{"CUTLINE_PUBLIC_LIVE":"1","CUTLINE_ENABLE_LIVE":"0",
                                    "CUTLINE_ENABLE_TOPIC_SUGGESTIONS":"0"}):
            for cookie in (owner,member):
                data=harness.call("/api/runs",cookie=cookie)[2]
                self.assertFalse(data["live"])
                self.assertFalse(data["topic_suggestions"])

