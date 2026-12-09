"""Account name authority is tested at persistence and HTTP boundaries."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.workspaces import Workspaces


class WorkspaceNames(unittest.TestCase):
    def setUp(self):
        temporary=TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path=temporary.name
        self.store=Store(self.path)
        self.studio=Studio(self.store,None)
        self.catalog=self.studio.workspaces

    def request(self,path,payload=None,workspace="default"):
        raw=json.dumps(payload or {}).encode()
        status=[]
        body=b"".join(self.studio({"REQUEST_METHOD":"GET" if payload is None else "POST",
            "PATH_INFO":path,"HTTP_COOKIE":"reelfurnace-workspace="+workspace,
            "HTTP_X_CUTLINE_WORKSPACE":workspace,"HTTP_X_CUTLINE_INTENT":"studio",
            "CONTENT_TYPE":"application/json","CONTENT_LENGTH":str(len(raw)),"wsgi.input":BytesIO(raw)},
            lambda s,h:status.append(s)))
        return int(status[0].split()[0]),json.loads(body)

    @staticmethod
    def settings(name):
        return {"name":name,"brief":"Science for everyone","voice":"Kore","cap":550}

    def test_routes_use_unicode_authority_and_release_previous_name(self):
        other=self.catalog.create("History")
        status,body=self.request("/api/settings",self.settings("  Cafe\u0301  Stories  "),other)
        self.assertEqual(status,200)
        self.assertEqual(body["workspace"]["name"],"Café Stories")
        self.assertEqual(self.request("/api/workspaces",{"name":"CAFÉ STORIES"})[0],400)
        self.assertEqual(self.request("/api/workspaces",{"name":"History"})[0],200)
        self.assertEqual(self.request("/api/settings",self.settings("cAFÉ Stories"),other)[0],200)
        self.assertEqual(self.request("/api/settings",workspace=other)[1]["workspace"]["name"],"cAFÉ Stories")
        self.assertEqual(next(x["name"] for x in self.request("/api/workspaces")[1]["workspaces"] if x["id"]==other),"cAFÉ Stories")
        self.assertEqual(Store(self.catalog.store(other).root,require_existing=True).workspace()["name"],"cAFÉ Stories")

    def test_settings_name_controls_accept_server_normalized_unicode_limit(self):
        web = Path(__file__).resolve().parents[1] / "web"
        for filename, name in (("settings.html", "workspace-name"),
                               ("settings.html", "workspace-new-name"),
                               ("onboarding.html", "setup-name")):
            with self.subTest(control=name):
                html = (web / filename).read_text(encoding="utf-8")
                inputs = re.findall(rf'<input\b[^>]*\bid="{name}"[^>]*>', html)
                self.assertEqual(len(inputs), 1)
                self.assertNotIn("maxlength", inputs[0].lower())

        status, created = self.request("/api/workspaces", {"name": "  " + "e\u0301" * 80 + "  "})
        self.assertEqual(status, 200, created)
        workspace_id = created["id"]
        self.assertEqual(self.request("/api/settings", workspace=workspace_id)[1]["workspace"]["name"],
                         "é" * 80)

        name = "😀" * 80
        status, renamed = self.request("/api/settings", self.settings(name), workspace_id)
        self.assertEqual(status, 200, renamed)
        self.assertEqual(renamed["workspace"]["name"], name)
        self.assertEqual(self.request("/api/settings", workspace=workspace_id)[1]["workspace"]["name"], name)
        self.assertIn({"id": workspace_id, "name": name}, self.request("/api/workspaces")[1]["workspaces"])

        longer = name + "😀"
        self.assertEqual(self.request("/api/workspaces", {"name": longer})[0], 400)
        self.assertEqual(self.request("/api/settings", self.settings(longer), workspace_id)[0], 400)
        self.assertEqual(self.request("/api/settings", workspace=workspace_id)[1]["workspace"]["name"], name)

    def test_parallel_rename_commits_only_one_normalized_name(self):
        a,b=self.catalog.create("One"),self.catalog.create("Two")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda wid:self.request("/api/settings",self.settings("Évidence"),wid)[0],(a,b)))
        self.assertEqual(sorted(results),[200,400])
        names=[x["name"] for x in Workspaces(Store(self.path,require_existing=True)).list()]
        self.assertEqual(names.count("Évidence"),1)

    def test_committed_rename_recovers_crash_before_cache_write(self):
        wid=self.catalog.create("Original")
        child=self.catalog.store(wid)
        run=child.create("A saved immutable workspace run","Kore","fixture",0)
        with patch.object(child,"_save_workspace_values",side_effect=OSError("power loss")):
            with self.assertRaises(OSError):
                child.save_workspace(self.settings("Renamed"))
        restarted=Workspaces(Store(self.path,require_existing=True))
        recovered=restarted.store(wid)
        self.assertEqual(recovered.workspace()["name"],"Renamed")
        self.assertEqual(recovered.workspace()["brief"],"Science for everyone")
        self.assertEqual(recovered.view(run)["id"],run)
        recovered.create("Recovery applies the pending settings","Kore","fixture",0)
        with restarted.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM workspace_settings_journal").fetchone()[0],0)
        with recovered.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT name,brief FROM workspace_settings").fetchone()[0],"Renamed")

    def test_default_rename_and_other_account_duplicate_are_allowed(self):
        self.assertEqual(self.request("/api/settings",self.settings("Shared"))[0],200)
        self.assertEqual(self.catalog.list()[0],{"id":"default","name":"Shared"})
        with TemporaryDirectory() as other:
            catalog=Workspaces(Store(other))
            catalog.root.save_workspace(self.settings("shared"))
            self.assertEqual(catalog.list()[0]["name"],"shared")

    def test_migration_uses_legacy_visible_names_and_records_collision(self):
        with TemporaryDirectory() as folder:
            root=Store(folder)
            a,b="a"*32,"b"*32
            with root.tx() as cx:
                cx.execute("CREATE TABLE owner_workspaces(id TEXT PRIMARY KEY,name TEXT NOT NULL COLLATE NOCASE UNIQUE)")
                cx.executemany("INSERT INTO owner_workspaces VALUES (?,?)",[("default","ReelFurnace"),(a,"Old A"),(b,"Old B")])
            for wid,name in ((a,"Café"),(b,"Cafe\u0301")):
                child=Store(root.root/"owner-workspaces"/wid)
                child._save_workspace_values(child.validate_workspace(self.settings(name)))
            migrated=Workspaces(root)
            names={row["id"]:row["name"] for row in migrated.list()}
            self.assertEqual(names[a],"Café")
            self.assertEqual(names[b],"Café ("+b+")")
            with root.tx(False) as cx:
                report=cx.execute("SELECT reason FROM workspace_name_migrations WHERE workspace_id=?",(b,)).fetchone()[0]
            self.assertEqual(report,"normalized duplicate disambiguated")
            self.assertEqual(Workspaces(Store(folder,require_existing=True)).list(),migrated.list())

    def test_migration_generated_suffix_does_not_steal_prior_or_later_name(self):
        for natural_id in ("a"*32,"c"*32):
            with self.subTest(natural_id=natural_id),TemporaryDirectory() as folder:
                root=Store(folder)
                duplicate="b"*32
                natural="Foo ("+duplicate+")"
                root._save_workspace_values(root.validate_workspace(self.settings("Foo")))
                with root.tx() as cx:
                    cx.execute("CREATE TABLE owner_workspaces(id TEXT PRIMARY KEY,name TEXT NOT NULL COLLATE NOCASE UNIQUE)")
                    cx.executemany("INSERT INTO owner_workspaces VALUES (?,?)",[("default","Old default"),(natural_id,"Old natural"),(duplicate,"Old duplicate")])
                for wid,name in ((natural_id,natural),(duplicate,"Foo")):
                    child=Store(root.root/"owner-workspaces"/wid)
                    child._save_workspace_values(child.validate_workspace(self.settings(name)))
                catalog=Workspaces(root)
                names={row["id"]:row["name"] for row in catalog.list()}
                self.assertEqual(names[natural_id],natural)
                self.assertEqual(names[duplicate],"Foo ("+duplicate+" 2)")
                self.assertEqual(Workspaces(Store(folder,require_existing=True)).list(),catalog.list())


if __name__=="__main__":
    unittest.main()
