"""Kill actual writers at the two rename journal boundaries and retain work."""
import hashlib
import os
from pathlib import Path
from select import select
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from cryptography.fernet import Fernet

from cutline.db import Store
from cutline.provider_settings import load_for_run,save_settings
from cutline.workspaces import Workspaces


RENAME_WRITER=r"""
import sys
from cutline.db import Store
from cutline.workspaces import Workspaces
catalog=Workspaces(Store(sys.argv[1],require_existing=True))
store=catalog.store(sys.argv[2])
phase=sys.argv[3]
original=store._save_workspace_values
def pause_at_boundary(values):
    if phase=='after_cache':
        original(values)
    print('durable-journal:'+phase,flush=True)
    # The parent owns this pipe and kills us while the writer is paused. EOF
    # must never be taken as a successful simulated crash.
    if not sys.stdin.buffer.read(1):
        raise RuntimeError('Writer control pipe closed without termination')
    if phase=='before_cache':
        original(values)
store._save_workspace_values=pause_at_boundary
store.save_workspace({'name':'Renamed café','brief':'The committed replacement brief','voice':'Charon','cap':600})
raise RuntimeError('The parent failed to stop the writer at the checkpoint')
"""


class WorkspaceNameCrashRecovery(unittest.TestCase):
    def setUp(self):
        temporary=TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path=Path(temporary.name)
        environment=patch.dict(os.environ,{"CUTLINE_STORAGE_ENCRYPTION_KEY":Fernet.generate_key().decode(),
            "CUTLINE_ENABLE_LIVE":"0","PATH":os.environ.get("PATH",os.defpath),
            "PYTHONPATH":os.environ.get("PYTHONPATH","")},clear=True)
        environment.start();self.addCleanup(environment.stop)
        self.root=Store(self.path,allow_legacy_key=False)

    @staticmethod
    def settings(name):
        return {"name":name,"brief":"Original retained brief","voice":"Kore","cap":550}

    def paid_work_fixture(self,store):
        with store.tx() as cx:
            save_settings(cx,{"enabled":True,"key":"offline-retained-credential-for-rename"})
        request_id=str(uuid4())
        rid=store.create("Previously purchased immutable media","Kore","live",550,request_id,pin_provider=True)
        with store.tx() as cx:
            cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
        store.step(rid,"shot 1",1,"gemini_omni",24)
        store.dispatch(rid,"shot 1")
        store.transition(rid,"shot 1","accepted",receipt="retained-operation-"+rid)
        folder=store.root/rid;folder.mkdir()
        asset=folder/"shot-1.mp4"
        # This fixture checks retained byte identity, not media decoding or
        # creative quality. No provider or media subprocess produced this file.
        asset.write_bytes(b"historical purchased asset identity fixture\n"+rid.encode())
        store.transition(rid,"shot 1","done",artifact=asset.name)
        store.hold(rid,"Retain completed work for a local rebuild")
        return rid,asset

    @staticmethod
    def retained(store,rid,asset):
        with store.tx(False) as cx:
            return {"workspace_directory":str(store.root),"asset_path":str(asset),
                    "asset_sha256":hashlib.sha256(asset.read_bytes()).hexdigest(),
                    "asset_inode":asset.stat().st_ino,
                    "run":tuple(cx.execute("SELECT * FROM runs WHERE id=?",(rid,)).fetchone()),
                    "submission":tuple(cx.execute("SELECT * FROM submissions WHERE run_id=?",(rid,)).fetchone()),
                    "steps":[tuple(r) for r in cx.execute("SELECT * FROM steps WHERE run_id=? ORDER BY name",(rid,))],
                    "budget":[tuple(r) for r in cx.execute("SELECT * FROM budget_records WHERE run_id=? ORDER BY id",(rid,))],
                    "pins":[tuple(r) for r in cx.execute("SELECT * FROM cutline_provider_versions ORDER BY id")],
                    "provider_settings":[tuple(r) for r in cx.execute("SELECT * FROM cutline_provider_settings")]}

    def kill_rename_writer(self,wid,phase):
        process=subprocess.Popen([sys.executable,"-c",RENAME_WRITER,str(self.path),wid,phase],
            cwd=Path(__file__).resolve().parent.parent,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            stderr=subprocess.PIPE)
        try:
            ready,_,_=select([process.stdout],[],[],10)
            self.assertTrue(ready,"rename writer did not reach its durable checkpoint")
            checkpoint=process.stdout.readline()
            self.assertEqual(checkpoint,("durable-journal:"+phase+"\n").encode())
            # SIGKILL bypasses Python cleanup and context-manager rollback. The
            # journal and (for after_cache) local cache have already committed.
            process.kill()
            stdout,stderr=process.communicate(timeout=5)
            self.assertEqual(process.returncode,-signal.SIGKILL)
            self.assertEqual(stdout,b"")
            self.assertEqual(stderr,b"")
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)

    def exercise_killed_writer(self,phase):
        catalog=Workspaces(self.root)
        wid=catalog.create("Original")
        child=catalog.store(wid)
        child.save_workspace(self.settings("Original"))
        rid,asset=self.paid_work_fixture(child)
        before=self.retained(child,rid,asset)
        with self.root.tx(False) as cx:
            revision=cx.execute("SELECT revision FROM owner_workspaces WHERE id=?",(wid,)).fetchone()[0]
        self.kill_rename_writer(wid,phase)
        with self.root.tx(False) as cx:
            self.assertEqual(tuple(cx.execute("SELECT name,revision FROM owner_workspaces WHERE id=?",(wid,)).fetchone()),
                             ("Renamed café",revision+1))
            self.assertEqual(cx.execute("SELECT revision FROM workspace_settings_journal WHERE workspace_id=?",(wid,)).fetchone()[0],revision+1)
        with child.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT name FROM workspace_settings").fetchone()[0],
                             "Original" if phase=="before_cache" else "Renamed café")
        restarted=Workspaces(Store(self.path,require_existing=True,allow_legacy_key=False))
        recovered=restarted.store(wid)
        self.assertEqual(next(w["name"] for w in restarted.list() if w["id"]==wid),"Renamed café")
        self.assertEqual(recovered.workspace()["name"],"Renamed café")
        self.assertEqual(recovered.workspace()["brief"],"The committed replacement brief")
        # Exercise the normal admission-side journal replay, not a test-only
        # repair helper. This extra local fixture run cannot dispatch a provider.
        recovered.create("A new local draft after restart","Kore","fixture",0)
        self.assertEqual(self.retained(recovered,rid,asset),before)
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM workspace_settings_journal").fetchone()[0],0)
            self.assertEqual(cx.execute("SELECT revision FROM owner_workspaces WHERE id=?",(wid,)).fetchone()[0],revision+1)
        with recovered.tx(False) as cx:
            cached=cx.execute("SELECT name,brief,voice,cap FROM workspace_settings").fetchone()
            self.assertEqual(tuple(cached),("Renamed café","The committed replacement brief","Charon",600))
            run=dict(cx.execute("SELECT * FROM runs WHERE id=?",(rid,)).fetchone())
            key,_=load_for_run(cx,run,allow_legacy=False)
            self.assertEqual(key,"offline-retained-credential-for-rename")
        # Another reopen/admission cannot duplicate the rename or replace its
        # original references after the journal has been consumed.
        again=Workspaces(Store(self.path,require_existing=True,allow_legacy_key=False)).store(wid)
        again.create("Another harmless local draft","Kore","fixture",0)
        self.assertEqual(self.retained(again,rid,asset),before)

    def test_process_killed_after_catalog_commit_before_cache_write(self):
        self.exercise_killed_writer("before_cache")

    def test_process_killed_after_cache_commit_before_journal_removal(self):
        self.exercise_killed_writer("after_cache")

    def test_legacy_name_collision_migration_preserves_all_retained_references(self):
        ids=("a"*32,"b"*32)
        with self.root.tx() as cx:
            cx.execute("CREATE TABLE owner_workspaces(id TEXT PRIMARY KEY,name TEXT NOT NULL COLLATE NOCASE UNIQUE)")
            cx.executemany("INSERT INTO owner_workspaces VALUES (?,?)",[("default","ReelFurnace"),
                (ids[0],"Old catalog A"),(ids[1],"Old catalog B")])
        fixtures=[]
        for wid,name in zip(ids,("Café","Cafe\u0301")):
            child=Store(self.path/"owner-workspaces"/wid,allow_legacy_key=False)
            child._save_workspace_values(child.validate_workspace(self.settings(name)))
            # Seed an old-version fixture without invoking the new automatic
            # catalog attachment, which would migrate before both rows exist.
            with patch.object(child,"_catalog",return_value=None):
                rid,asset=self.paid_work_fixture(child)
            fixtures.append((wid,child,rid,asset,self.retained(child,rid,asset)))
        catalog=Workspaces(self.root)
        names={w["id"]:w["name"] for w in catalog.list()}
        self.assertEqual(names[ids[0]],"Café")
        self.assertEqual(names[ids[1]],"Café ("+ids[1]+")")
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT reason FROM workspace_name_migrations WHERE workspace_id=?",(ids[1],)).fetchone()[0],
                             "normalized duplicate disambiguated")
        for wid,_,rid,asset,before in fixtures:
            self.assertEqual(self.retained(catalog.store(wid),rid,asset),before)
        restarted=Workspaces(Store(self.path,require_existing=True,allow_legacy_key=False))
        self.assertEqual(restarted.list(),catalog.list())
        for wid,_,rid,asset,before in fixtures:
            self.assertEqual(self.retained(restarted.store(wid),rid,asset),before)


if __name__=="__main__":
    unittest.main()
