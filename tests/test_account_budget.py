from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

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
