import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

# Every request in this module requires the Linux transient-file monitor. Skip
# before importing platform-specific fixture dependencies; never downgrade the
# Linux evidence to an endpoint-only inventory when inotify is unavailable.
if sys.platform != "linux":
    raise unittest.SkipTest("duration pre-init file-footprint proof requires Linux inotify")

from cutline.db import Store
from cutline.google_accounts import GoogleAccounts, SESSION_COOKIE, _sha
from cutline.public_accounts import Tenants
from cutline.workspaces import Workspaces, COOKIE
from cutline.v3.api import API_VERSION, V3API
from cutline.v3.duration_assessment import PATH
from cutline.v3.duration_intent import VERSION
from cutline.v3.execution import TrustedScope
from duration_preinit_fixture import PreinitMemberFixture


def footprint(root):
    result = {}
    for p in [root, *root.rglob("*")]:
        metadata = p.lstat()
        content = (("symlink", os.readlink(p)) if p.is_symlink() else
                   hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None)
        result[str(p.relative_to(root))] = (metadata.st_ino, metadata.st_mtime_ns, content)
    return result


class PreinitTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = Store(self.home/"studio")
        self.accounts = GoogleAccounts(self.root, env={"CUTLINE_PUBLIC_ORIGIN":"https://fixture.invalid",
            "CUTLINE_GOOGLE_CLIENT_ID":"fixture.apps.googleusercontent.com","CUTLINE_GOOGLE_CLIENT_SECRET":"synthetic",
            "CUTLINE_GOOGLE_OWNER_SUB":"local-owner","CUTLINE_PUBLIC_SIGNUP":"1"}, clock=lambda: 1000)
        self.tenants = Tenants(self.root, Workspaces(self.root), hosted=True)
        self.member, self.cold = "a"*32, "b"*32
        self.token = "m"*43
        with self.root.tx() as cx:
            for member, token in ((self.member,self.token), (self.cold,"c"*43)):
                cx.execute("INSERT INTO account_member VALUES(?,?,?)", (member, "synthetic-"+member, 100))
                cx.execute("INSERT INTO account_member_session VALUES(?,?,?,?,?)",
                           (_sha(token), member, self.accounts._identity, 100, 1500))
        cat = self.tenants.workspaces(self.member)
        cat.store("default").save_workspace({"name":"Smoke","brief":"Explain motion","voice":"Kore","cap":550})
        self.workspace = cat.create("Other")
        named = cat.store(self.workspace)
        manifest = json.loads((Path(__file__).parent/"fixtures/v3_manifest/2_shots.json").read_text())
        self.plan = V3API(named, TrustedScope(self.member,self.workspace), enabled=True).preview(
            {"api_version":API_VERSION,"mode":"offline","manifest":manifest})["plan_id"]
        self.account_db = cat.root.db
        self.named = named.db
        self.body = {"api_version":API_VERSION,"plan_id":self.plan,"duration_intent":{"schema_version":VERSION,
                     "minimum_frames":1350,"preferred_frames":600}}
        self.app = PreinitMemberFixture(self.accounts, enabled=True)
        # ONLY disposable databases, before evidence capture. Normal product WAL
        # is never changed; this makes the success proof a deliberately limited profile.
        for db in self.home.rglob("studio.sqlite3"):
            self.mode(db, "DELETE")

    def mode(self, db, mode):
        cx=sqlite3.connect(db)
        try:
            self.assertEqual(cx.execute("PRAGMA journal_mode="+mode).fetchone()[0].lower(),mode.lower())
        finally:
            cx.close()

    def request(self, *, body=None, app=None, **headers):
        raw = json.dumps(self.body if body is None else body).encode()
        e = {"REQUEST_METHOD":"POST", "PATH_INFO":PATH, "CONTENT_TYPE":"application/json",
             "CONTENT_LENGTH":str(len(raw)), "wsgi.input":io.BytesIO(raw), "HTTP_ORIGIN":self.accounts.origin,
             "HTTP_X_CUTLINE_INTENT":"studio", "HTTP_X_CUTLINE_WORKSPACE":self.member+"/"+self.workspace,
             "HTTP_COOKIE":f"{SESSION_COOKIE}={self.token}; {COOKIE}={self.workspace}"}
        e.update(headers)
        before=footprint(self.home)
        libc=ctypes.CDLL(None,use_errno=True)
        fd=libc.inotify_init1(os.O_NONBLOCK|os.O_CLOEXEC)
        self.assertGreaterEqual(fd,0)
        status=[]
        try:
            # Watch create/delete/move/attrib/modify/close-write, including transient
            # WAL, SHM or journal files that a before/after inventory would miss.
            for directory in [self.home, *sorted(p for p in self.home.rglob("*") if not p.is_symlink() and p.is_dir())]:
                self.assertGreaterEqual(libc.inotify_add_watch(fd, os.fsencode(directory), 0x3ce),0)
            traces=[]
            real_connect=sqlite3.connect
            self.opened=[]
            approved={p.as_uri()+"?mode=ro":p for p in (self.root.db,self.account_db,self.named)}
            def traced(*args,**kwargs):
                self.assertEqual(len(args),1)
                self.assertIs(kwargs.get("uri"),True)
                self.assertIn(args[0],approved, "only exact mode=ro URIs for fixture-owned databases may open")
                path=approved[args[0]]
                self.assertTrue(path.is_file() and path.resolve(strict=True)==path)
                self.opened.append(path)
                cx=real_connect(*args,**kwargs)
                cx.set_trace_callback(traces.append)
                return cx
            with patch("sqlite3.connect", side_effect=traced):
                data=b"".join((app or self.app)(e,lambda s,h:status.append(int(s[:3]))))
            self.assertTrue(all(q.lstrip().split()[0].upper() in {"SELECT","PRAGMA","BEGIN","ROLLBACK","COMMIT"}
                                for q in traces), "read performed SQL DDL/DML")
            with self.assertRaises(BlockingIOError, msg="unexpected storage event under test"):
                os.read(fd,65536)
        finally:
            os.close(fd)
        self.assertEqual(footprint(self.home),before)
        return status[0],json.loads(data)

    def test_preinit_denials_do_not_open_sqlite_even_for_cold_account(self):
        cold = {"HTTP_COOKIE":f"{SESSION_COOKIE}={'c'*43}","HTTP_X_CUTLINE_WORKSPACE":self.cold+"/default"}
        with patch("sqlite3.connect",side_effect=AssertionError("early denial opened SQLite")):
            for key,value in (("HTTP_ORIGIN","https://else.invalid"),("HTTP_ORIGIN",""),("HTTP_X_CUTLINE_INTENT","")):
                self.assertEqual(self.request(**{**cold,key:value})[0],403)
            self.assertEqual(self.request(HTTP_COOKIE="")[0],401)
            self.assertEqual(self.request(body={**self.body,"planned_frames":1})[0],400)
            self.assertEqual(self.request(app=PreinitMemberFixture(self.accounts))[0],404)
        self.assertFalse((self.root.root/"members"/self.cold).exists())

    def test_scoped_named_plan_and_cold_account_without_bootstrap(self):
        with patch.object(self.tenants,"workspaces", side_effect=AssertionError("eager tenant bootstrap")), \
             patch.object(Store,"__init__", side_effect=AssertionError("eager Store")):
            status,r=self.request()
            self.assertEqual(self.opened,[self.root.db,self.account_db,self.named])
            self.assertEqual((status,r["planned_frames"],r["shortfall_frames"],r["measured"],
                              r["provider_dispatch_authorized"]),(200,900,450,False,False))
            self.assertEqual(self.request(HTTP_X_CUTLINE_WORKSPACE=self.cold+"/"+self.workspace)[0],409)
            self.assertEqual(self.request(HTTP_COOKIE=f"{SESSION_COOKIE}={'c'*43}",
                                         HTTP_X_CUTLINE_WORKSPACE=self.cold+"/default")[0],404)
            self.assertEqual(self.request(HTTP_COOKIE=f"{SESSION_COOKIE}={self.token}",
                                         HTTP_X_CUTLINE_WORKSPACE=self.member+"/default")[0],404)
        self.assertFalse((self.root.root/"members"/self.cold).exists())

    def test_session_is_rechecked_for_expiry_and_revocation(self):
        self.assertEqual(self.request()[0],200)
        with patch.object(self.accounts, "clock", return_value=1500):
            self.assertEqual(self.request()[0],401)
        with self.root.tx() as cx:
            cx.execute("DELETE FROM account_member_session WHERE token_hash=?", (_sha(self.token),))
        self.assertEqual(self.request()[0],401)

    def test_wal_without_sidecars_held_before_sqlite_connect(self):
        self.mode(self.root.db,"WAL")
        self.assertFalse(any(Path(str(self.root.db)+s).exists() for s in ("-wal","-shm")))
        with patch("sqlite3.connect",side_effect=AssertionError("must not open WAL authority")):
            self.assertEqual(self.request()[1]["code"],"READ_FOOTPRINT_UNQUALIFIED")

    def test_live_wal_and_shm_are_not_read_as_immutable_or_altered(self):
        self.mode(self.named,"WAL")
        keeper=sqlite3.connect(self.named)
        try:
            keeper.execute("CREATE TABLE local_uncheckpointed_evidence (n INTEGER)")
            keeper.commit()
            for s in ("-wal","-shm"):
                self.assertTrue(Path(str(self.named)+s).is_file())
            status,msg=self.request()
            self.assertEqual((status,msg["code"]),(503,"READ_FOOTPRINT_UNQUALIFIED"))
        finally:
            keeper.close()

    def test_monitor_detects_transient_create_delete_not_just_final_names(self):
        def transient(e,start):
            p=self.home/"transient-monitor-control"
            p.touch()
            p.unlink()
            start("200 OK", [])
            return [b"{}"]
        with self.assertRaisesRegex(AssertionError, "unexpected storage event"):
            self.request(app=transient)

    def test_unregistered_named_workspace_never_opens_a_child(self):
        missing="d"*32
        status,reply=self.request(HTTP_COOKIE=f"{SESSION_COOKIE}={self.token}; {COOKIE}={missing}",
                                  HTTP_X_CUTLINE_WORKSPACE=self.member+"/"+missing)
        self.assertEqual((status,reply["code"]),(404,"UNAVAILABLE"))
        self.assertEqual(self.opened,[self.root.db,self.account_db])
        self.assertFalse((self.named.parent.parent/missing).exists())

    def test_registered_but_missing_child_is_not_bootstrapped(self):
        self.named.parent.rename(self.named.parent.with_name("offline-fixture-backup"))
        status,reply=self.request()
        self.assertEqual((status,reply["code"]),(503,"READ_FOOTPRINT_UNQUALIFIED"))
        self.assertEqual(self.opened,[self.root.db,self.account_db])
        self.assertFalse(self.named.parent.exists())

    def test_symlinked_existing_child_is_not_opened(self):
        # All files and the link target are disposable siblings inside this fixture.
        target=self.named.with_name("fixture-original.sqlite3")
        self.named.rename(target)
        self.named.symlink_to(target.name)
        status,reply=self.request()
        self.assertEqual((status,reply["code"]),(503,"READ_FOOTPRINT_UNQUALIFIED"))
        self.assertEqual(self.opened,[self.root.db,self.account_db])
        self.assertTrue(self.named.is_symlink())
