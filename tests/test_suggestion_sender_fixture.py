"""Exact synthetic per-attempt sender fences, no real HTTP or keys."""
from contextlib import closing
from multiprocessing import get_context
from pathlib import Path
import os
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.suggestion_spend import SuggestionSpend
from cutline.suggestion_sender_fixture import FixtureSenderAuthority
from cutline.v3.costing import digest
from cutline.v3.offline_settlement import OfflineSettlement, FixtureEvidence, FixtureLateEvidence
from cutline.workspaces import Workspaces


def send_then_wait(store_root, fence_root, announce_read, announce_write,
                   control_read, control_write, fake_post):
    # fork inherits every endpoint. The child only writes its boundary and
    # reads control, so it must close the parent's two inherited endpoints.
    announce_read.close()
    control_write.close()
    catalog=Workspaces(Store(store_root, require_existing=True))
    fence=FixtureSenderAuthority(fence_root, trusted_synthetic=True)
    spend=SuggestionSpend(catalog.store("default"), "default", fixture_sender_authority=fence)
    attempt=spend.reserve(10, model="fixture-motion", pin="fixture-pin", prompt="synthetic fragment",
                         config={}, instruction="synthetic style")
    with spend.sending():
        with announce_write, control_read:
            announce_write.send((attempt, "fake-post" if fake_post else "before-post"))
            announce_write.close()
            control_read.recv()


class SenderFenceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket",side_effect=AssertionError("No provider network")))
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root=Path(folder.name)
        self.data=root/"ledger"
        self.authority_path=root/"independent-fixture-authority"
        self.authority_path.mkdir(mode=0o700)
        self.catalog=Workspaces(Store(self.data))
        self.store=self.catalog.store("default")
        self.fence=FixtureSenderAuthority(self.authority_path,trusted_synthetic=True)

    def direct(self):
        spend=SuggestionSpend(self.store,"default",fixture_sender_authority=self.fence)
        spend.reserve(10,model="fixture-motion",pin="fixture-pin",prompt="synthetic",config={},instruction="fixture")
        return spend

    def test_live_sender_refuses_then_killed_cross_process_sender_retains_whole_hold(self):
        for fake_post in (False,True):
            with self.subTest(fake_post=fake_post):
                ctx=get_context("fork")
                # A duplex Pipe is a socketpair; keep the no-network guard and
                # use two OS pipes for independent announce/control channels.
                announce_read, announce_write = ctx.Pipe(duplex=False)
                control_read, control_write = ctx.Pipe(duplex=False)
                endpoints = (announce_read, announce_write, control_read, control_write)
                worker = ctx.Process(target=send_then_wait,
                    args=(self.data, self.authority_path, *endpoints, fake_post))
                try:
                    worker.start()
                    announce_write.close()
                    control_read.close()
                    self.assertTrue(announce_read.poll(8),"fixture sender never reached its controlled boundary")
                    attempt, label = announce_read.recv()
                    self.assertEqual(label,"fake-post" if fake_post else "before-post")
                    from cutline.v3.costing import BudgetLedger
                    ledger=BudgetLedger(self.store,"owner/default")
                    self.assertEqual(ledger.inspect(attempt)["state"],"dispatching")
                    with self.assertRaisesRegex(Conflict,"active"):
                        self.fence.recover(ledger,attempt)
                finally:
                    try:
                        if worker.pid is not None:
                            if worker.is_alive():
                                worker.terminate()
                            worker.join(timeout=8)
                            if worker.is_alive():
                                worker.kill()
                                worker.join(timeout=8)
                            self.assertFalse(worker.is_alive(), "fixture sender could not be stopped")
                    finally:
                        for endpoint in endpoints:
                            endpoint.close()
                restarted=Workspaces(Store(self.data,require_existing=True))
                ledger=BudgetLedger(restarted.store("default"),"owner/default")
                current=self.fence.recover(ledger,attempt)
                self.assertEqual((current["state"],current["disposition"],current["ceiling"]),("uncertain","reserved",10))
                self.assertEqual(self.fence.recover(ledger,attempt),current)
                audit=ledger.inspect(attempt)["audit"]
                self.assertEqual(sum(e["action"]=="dispatch" for e in audit),1)
                self.assertEqual(sum(e["action"]=="sender_interrupted" for e in audit),1)
                with ledger.store.tx(False) as cx:
                    row=ledger._row(cx,attempt)
                self.assertIsNone(row["receipt_ref"])
                proof=FixtureLateEvidence(ledger.scope,attempt,row["request_digest"],row["credential_version"],
                                          "confirmed_no_charge",digest("synthetic independently verified proof"),
                                          int(time.time())+120)
                evidence=FixtureEvidence("fixture-proof",OfflineSettlement.binding(row),"confirmed_no_charge",0,None,
                                         "Verified provider-free billing evidence.",late_evidence=proof)
                op=OfflineSettlement(ledger,actor="fixture-operator",evidence=(evidence,),preview_key=b"f"*32)
                p=op.preview(attempt,"fixture-proof")
                self.assertEqual(op.commit(attempt,"fixture-proof",p["version"],p["before_digest"],
                                           p["preview_digest"])["state"],"released")

    def test_failed_final_write_and_replaced_ledger_ancestry_fail_closed(self):
        x=self.direct()
        with self.assertRaisesRegex(Conflict,"fixture database"):
            with x.sending():
                with patch.object(x.ledger,"_event",side_effect=Conflict("fixture database write failed")):
                    x.outcome(True,"synthetic-receipt")
        old=x.ledger.inspect(x.attempt)
        self.assertEqual((old["state"],old["ceiling"]),("dispatching",10))
        replacement=self.data/"replacement.sqlite3"
        with x.ledger.store.tx(False) as source, closing(sqlite3.connect(replacement)) as target:
            source.backup(target)
        # Same bytes and original held row, but the module must not infer
        # ancestry merely from copied data. Replace the database inode.
        original=self.store.db
        old_file=self.data/"original.sqlite3"
        os.replace(original,old_file)
        os.replace(replacement,original)
        with self.assertRaisesRegex(Conflict,"incarnation"):
            self.fence.recover(x.ledger,x.attempt)
        self.assertEqual(x.ledger.inspect(x.attempt)["state"],"dispatching")
        self.assertEqual(x.ledger.inspect(x.attempt)["ceiling"],10)

    def test_missing_ownership_never_opens_a_release_or_recovers_prepared(self):
        x=self.direct()
        self.assertEqual(x.ledger.inspect(x.attempt)["state"],"prepared")
        with self.assertRaises(Conflict):
            self.fence.recover(x.ledger,x.attempt)
        self.assertEqual(x.ledger.inspect(x.attempt)["state"],"prepared")
