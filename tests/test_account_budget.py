from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from select import select
import subprocess
import sys
from textwrap import dedent
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from cutline.db import Conflict, Store
from cutline.workspaces import Workspaces


class AccountBudgetTests(unittest.TestCase):
    @staticmethod
    def ready(store, amount):
        rid=store.create("An independent video", "Kore","live",3000)
        with store.tx() as cx:
            cx.execute("UPDATE runs SET state='running' WHERE id=?", (rid,))
        store.step(rid,"test",1,"gemini",amount)
        return rid

    def test_two_workspace_dispatches_cannot_multiply_budget(self):
        with TemporaryDirectory() as temp:
            root=Store(Path(temp)/"account-a")
            catalog=Workspaces(root)
            history=catalog.store(catalog.create("History"))
            sites=(root,history)
            rids=[self.ready(store,1200) for store in sites]
            together=Barrier(2)
            def send(store,rid):
                together.wait(timeout=5)
                try:
                    store.dispatch(rid,"test")
                except Conflict as error:
                    return str(error)
                return "reserved"
            with ThreadPoolExecutor(max_workers=2) as threads:
                result=list(threads.map(send,sites,rids))
            self.assertEqual(result.count("reserved"),1)
            self.assertTrue(any("UTC day" in item for item in result))
            winner=sites[result.index("reserved")]
            loser=sites[result.index("reserved")^1]
            with winner.tx() as cx:
                cx.execute("UPDATE budget_records SET created=0")
            with self.assertRaisesRegex(Conflict,"UTC day"):
                loser.dispatch(rids[result.index("reserved")^1],"test")
            other=Store(Path(temp)/"account-b")
            Workspaces(other)
            rid=self.ready(other,1200)
            other.dispatch(rid,"test")

    def test_workspace_is_initialized_before_catalog_activation(self):
        with TemporaryDirectory() as temp:
            root=Store(Path(temp))
            catalog=Workspaces(root)
            with patch("cutline.workspaces.Store", side_effect=RuntimeError("initialize failed")):
                with self.assertRaisesRegex(RuntimeError,"initialize failed"):
                    catalog.create("History")
            self.assertEqual([item["id"] for item in catalog.list()],["default"])
            work=catalog.create("History")
            with root.tx(False) as cx:
                self.assertIsNotNone(cx.execute("SELECT 1 FROM owner_workspaces WHERE id=?",(work,)).fetchone())
            path=root.root/"owner-workspaces"/work/"studio.sqlite3"
            self.assertTrue(path.is_file())
            catalog.budget.validate_database(path)
            self.assertEqual(catalog.store(work).workspace()["name"],"History")

    def test_missing_registered_ledger_blocks_and_is_not_recreated(self):
        with TemporaryDirectory() as temp:
            root=Store(Path(temp))
            catalog=Workspaces(root)
            work=catalog.create("History")
            history=catalog.store(work)
            first=self.ready(history,1200)
            history.dispatch(first,"test")
            second=self.ready(root,1200)
            backup=history.db.with_suffix(".offline")
            history.db.rename(backup)
            try:
                with self.assertRaisesRegex(Conflict,"spending ledger is unavailable"):
                    root.dispatch(second,"test")
                for instance in (catalog,Workspaces(root)):
                    with self.assertRaisesRegex(Conflict,"spending ledger is unavailable"):
                        instance.store(work)
                self.assertFalse(history.db.exists())
                # Even work already queued on a cached handle cannot recreate its DB.
                with self.assertRaises(Conflict):
                    history.dispatch(first,"test")
                self.assertFalse(history.db.exists())
            finally:
                backup.rename(history.db)
            with self.assertRaisesRegex(Conflict,"UTC day"):
                root.dispatch(second,"test")

    def test_corrupt_and_legacy_uninitialized_registered_ledgers_block(self):
        with TemporaryDirectory() as temp:
            root=Store(Path(temp))
            catalog=Workspaces(root)
            work="a"*32
            # Legacy versions inserted the catalog entry before initializing its DB.
            with root.tx() as cx:
                cx.execute("INSERT INTO owner_workspaces(id,name,name_key) VALUES (?,?,?)",(work,"History","history"))
            rid=self.ready(root,100)
            with self.assertRaisesRegex(Conflict,"spending ledger is unavailable"):
                root.dispatch(rid,"test")
            path=root.root/"owner-workspaces"/work/"studio.sqlite3"
            self.assertFalse(path.exists())
            path.parent.mkdir(parents=True)
            path.write_bytes(b"invalid database")
            with self.assertRaisesRegex(Conflict,"spending ledger is unavailable"):
                root.dispatch(rid,"test")
            with self.assertRaisesRegex(Conflict,"spending ledger is unavailable"):
                catalog.store(work)
            self.assertEqual(path.read_bytes(),b"invalid database")

    def test_dispatch_from_independent_processes_uses_one_account_budget(self):
        with TemporaryDirectory() as temp:
            root=Store(Path(temp))
            catalog=Workspaces(root)
            work=catalog.create("History")
            rids=[self.ready(store,1200) for store in (root,catalog.store(work))]
            code=dedent("""
                import sys
                from cutline.db import Conflict, Store
                from cutline.workspaces import Workspaces
                root, work, run = sys.argv[1:]
                store=Workspaces(Store(root,require_existing=True)).store(work)
                if work == "default":
                    original=store.check_budget
                    def pause_after_authorization(*args):
                        original(*args)
                        print("checked",flush=True)
                        input()
                    store.check_budget=pause_after_authorization
                print("ready",flush=True)
                input()
                if work != "default":
                    print("dispatching",flush=True)
                try:
                    store.dispatch(run,"test")
                except Conflict as error:
                    print(error)
                else:
                    print("reserved")
            """)
            processes=[]
            def read(process, expected):
                self.assertTrue(select([process.stdout],[],[],15)[0],f"Waiting for {expected}")
                self.assertEqual(process.stdout.readline().strip(),expected)
            def start(process):
                process.stdin.write("\n")
                process.stdin.flush()
                # The sibling acknowledges it is about to attempt a dispatch.
                if process is not processes[0]:
                    read(process,"dispatching")
            try:
                for workspace,rid in zip(("default",work),rids):
                    processes.append(subprocess.Popen(
                        [sys.executable,"-c",code,temp,workspace,rid],stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                        cwd=Path(__file__).resolve().parents[1],
                    ))
                first,second=processes
                for process in processes:
                    read(process,"ready")
                start(first)
                read(first,"checked")
                start(second)
                # Another process cannot authorize in an independent workspace while the
                # first holds the account lock between authorization and reservation.
                self.assertFalse(select([second.stdout],[],[],0.5)[0])
                first.stdin.write("\n")
                first.stdin.flush()
                for process,expected in ((first,"reserved"),(second,"UTC day")):
                    out,err=process.communicate(timeout=15)
                    self.assertEqual(process.returncode,0,err)
                    self.assertIn(expected,out)
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.kill()
                    process.communicate()

    def test_crashed_dispatch_reservation_survives_utc_day_and_month_rollover(self):
        with TemporaryDirectory() as temp:
            root=Store(Path(temp))
            catalog=Workspaces(root)
            work=catalog.create("History")
            history=catalog.store(work)
            first=self.ready(history,1200)
            code=dedent("""
                import os
                import sys
                from cutline.db import Store
                from cutline.workspaces import Workspaces
                root, work, run = sys.argv[1:]
                Workspaces(Store(root,require_existing=True)).store(work).dispatch(run,"test")
                os._exit(23)
            """)
            crashed=subprocess.run([sys.executable,"-c",code,temp,work,first],capture_output=True,
                                   text=True,timeout=15,cwd=Path(__file__).resolve().parents[1])
            self.assertEqual(crashed.returncode,23,crashed.stderr)
            with history.tx() as cx:
                self.assertEqual(cx.execute("SELECT state FROM steps WHERE run_id=?",(first,)).fetchone()[0],"dispatching")
                self.assertEqual(cx.execute("SELECT disposition FROM budget_records").fetchone()[0],"reserved")
                cx.execute("UPDATE budget_records SET created=unixepoch('now','start of month','-1 second')")
            reopened=Workspaces(Store(Path(temp),require_existing=True)).store("default")
            second=self.ready(reopened,1000)
            with self.assertRaisesRegex(Conflict,"UTC day"):
                reopened.dispatch(second,"test")
            with patch("cutline.db.DAILY_CAP",10000), patch("cutline.db.MONTHLY_CAP",2000):
                with self.assertRaisesRegex(Conflict,"UTC month"):
                    reopened.dispatch(second,"test")
                # The same old record can roll out only once its status settles.
                with history.tx() as cx:
                    cx.execute("UPDATE budget_records SET disposition='exposure'")
                reopened.dispatch(second,"test")

    def test_utc_day_and_month_have_distinct_settled_exposure(self):
        with TemporaryDirectory() as temp:
            root=Store(Path(temp))
            catalog=Workspaces(root)
            history=catalog.store(catalog.create("History"))
            rid=self.ready(history,1200)
            history.dispatch(rid,"test")
            with history.tx() as cx:
                # Test the exact midnight transition without depending on today's date.
                day,month=cx.execute("SELECT unixepoch('2026-12-07'),unixepoch('2026-12-01')").fetchone()
                cx.execute("UPDATE budget_records SET created=?,disposition='exposure'",(day-1,))
            with catalog.budget.guard(), root.tx(False) as cx:
                self.assertEqual(catalog.budget.other_exposure(root.db,cx,day),0)
                self.assertEqual(catalog.budget.other_exposure(root.db,cx,month),1200)
