"""Runs only against self-provisioned temporary ledgers, without sockets."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import sqlite3
from threading import Barrier
import unittest
from unittest.mock import patch

from cutline.db import Conflict
from tools.settlement_fixture_authority import ATTEMPT, provision, open_authority, _read, _write


class Authority(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket",side_effect=AssertionError("No network")))
        self.root = provision()
        self.addCleanup(shutil.rmtree,self.root)
        self.authority=self.root / "authority"

    def settle(self):
        with open_authority(self.root) as (svc,apply,_):
            return apply(svc.preview(ATTEMPT,"fixture-known-charge"))

    def test_wrong_role_missing_authority_and_unknown_evidence_refuse(self):
        identity = _read(self.authority / "identity.json")
        _write(self.authority,"identity.json",{**identity,"actor":"wrong-role"})
        with self.assertRaises(Conflict),open_authority(self.root):
            self.fail("Wrong role reached a ledger")
        _write(self.authority,"identity.json",identity)
        with open_authority(self.root) as (svc,_,__):
            with self.assertRaises(Conflict):
                svc.preview(ATTEMPT,"operator-made-up")
        (self.authority/"checkpoint.json").rename(self.authority/"unavailable.json")
        with self.assertRaises(OSError),open_authority(self.root):
            self.fail("Missing checkpoint reached a ledger")

    def test_restored_pre_event_snapshot_cannot_even_reach_admission(self):
        db=self.root/"ledger"/"studio.sqlite3"
        older=self.root/"older.sqlite3"
        with sqlite3.connect(db) as current, sqlite3.connect(older) as old:
            current.backup(old)
        self.assertEqual(self.settle()["ceiling"],42)
        with sqlite3.connect(older) as old, sqlite3.connect(db) as current:
            old.backup(current)
        with self.assertRaisesRegex(Conflict,"external checkpoint"),open_authority(self.root) as (_,__,admit):
            admit()
        with sqlite3.connect(db) as cx:
            self.assertEqual(cx.execute("SELECT count(*),min(ceiling) FROM v3_spend_reservations").fetchone(),(1,70))

    def test_external_pending_is_fail_closed_even_if_commit_fails(self):
        with open_authority(self.root) as (svc,apply,_):
            p=svc.preview(ATTEMPT,"fixture-known-charge")
            with patch.object(svc,"commit",side_effect=Conflict("fixture transaction aborted")),self.assertRaises(Conflict):
                apply(p)
        with self.assertRaisesRegex(Conflict,"pending"),open_authority(self.root):
            self.fail("Crash ambiguity reached a ledger")
        self.assertEqual(_read(self.authority/"checkpoint.json"),{"phase":"pending"})

    def test_untracked_operator_observation_records_alert_and_real_account_hold(self):
        root=provision(observe_untracked=True)
        self.addCleanup(shutil.rmtree,root)
        with open_authority(root) as (svc,_,admit):
            row=svc.ledger.inspect(ATTEMPT)
            self.assertEqual((row["state"],row["ceiling"]),("uncertain",70))
            event=svc.audit(ATTEMPT)["events"][-1]
            self.assertEqual(event["action"],"discrepancy_hold")
            self.assertNotIn("untracked-",json.dumps(event))
            with self.assertRaisesRegex(Conflict,"discrepancy"):
                admit()
            self.assertEqual(len(svc.ledger.inspect()),1)

    def test_mismatched_observation_or_changed_authority_cannot_write_or_consume(self):
        root=provision(observe_untracked=True)
        self.addCleanup(shutil.rmtree,root)
        authority=root/"authority"
        identity=_read(authority/"identity.json")
        checkpoint=_read(authority/"checkpoint.json")
        for field,value in (("digest","f"*64),("scope","other/default"),("kind","duplicate_receipt")):
            bad={**identity,"observed_untracked":{**identity["observed_untracked"],field:value}}
            _write(authority,"identity.json",bad)
            with self.subTest(field=field),self.assertRaisesRegex(Conflict,"independent"):
                with open_authority(root):
                    self.fail("Unbound evidence entered the operator service")
            self.assertEqual(_read(authority/"checkpoint.json"),checkpoint)
        _write(authority,"identity.json",identity)
        self.assertTrue(checkpoint["observation_applied"])
        with open_authority(root) as (svc,apply,_):
            audit=svc.audit(ATTEMPT)["events"][-1]
            self.assertTrue(audit["evidence"].endswith(":"+identity["observed_untracked"]["digest"]))
            p=svc.preview(ATTEMPT,"fixture-untracked-observation")
            bad={**identity,"observed_untracked":{**identity["observed_untracked"],"digest":"f"*64}}
            _write(authority,"identity.json",bad)
            with self.assertRaisesRegex(Conflict,"checkpoint changed"):
                apply(p)
            self.assertEqual(_read(authority/"checkpoint.json"),checkpoint)

    def test_concurrent_admission_and_settlement_no_excess_and_verified_then_admissible(self):
        start=Barrier(2)
        def worker(which):
            start.wait(timeout=5)
            try:
                with open_authority(self.root) as (svc,apply,admit):
                    if which=="settle":
                        apply(svc.preview(ATTEMPT,"fixture-known-charge"))
                    else:
                        admit()
                    return which
            except Conflict:
                return "refused"
        with ThreadPoolExecutor(2) as ex:
            statuses=list(ex.map(worker,("settle","admit")))
        with open_authority(self.root) as (svc,apply,admit):
            if svc.ledger.inspect(ATTEMPT)["state"]=="uncertain":
                self.assertNotIn("admit",statuses)
                apply(svc.preview(ATTEMPT,"fixture-known-charge"))
        with open_authority(self.root) as (svc,_,admit):
            if "admit" not in statuses:
                admit()
            self.assertEqual(sum(x["ceiling"] for x in svc.ledger.inspect()),53)
            self.assertEqual(len(svc.ledger.inspect()),2)
