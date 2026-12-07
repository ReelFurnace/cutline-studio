from io import BytesIO
import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
from datetime import datetime, timezone, timedelta

from cryptography.fernet import Fernet

from cutline.db import Store
from cutline.server import Studio


class WorkspaceBoundaries(TestCase):
    def setUp(self):
        path=TemporaryDirectory()
        self.addCleanup(path.cleanup)
        self.store=Store(path.name)
        self.studio=Studio(self.store,"test-only-local-owner")

    def request(self, path, method="GET", data=None, *, cookie="", scope=None):
        raw=json.dumps(data or {}).encode()
        request={"PATH_INFO":path,"REQUEST_METHOD":method,"HTTP_COOKIE":cookie,
                 "HTTP_X_CUTLINE_INTENT":"studio","CONTENT_TYPE":"application/json",
                 "HTTP_AUTHORIZATION":"Basic "+base64.b64encode(b"owner:test-only-local-owner").decode(),
                 "CONTENT_LENGTH":str(len(raw)),"wsgi.input":BytesIO(raw)}
        if scope is not None:
            request["HTTP_X_CUTLINE_WORKSPACE"]=scope
        meta=[]
        body=b"".join(self.studio(request,lambda status,headers:meta.extend([status,dict(headers)])))
        return int(meta[0].split()[0]),meta[1],json.loads(body)

    def other_workspace(self):
        status,headers,body=self.request("/api/workspaces","POST",{"name":"Science"},scope="default")
        self.assertEqual(status,200)
        return headers["Set-Cookie"].split(";")[0],body["active"]

    def test_workspace_switch_scopes_runs_and_rejects_stale_mutation(self):
        cookie,scope=self.other_workspace()
        main_run=self.store.create("Main workspace run","Kore","fixture",0)
        self.assertEqual(self.request(f"/api/runs/{main_run}",cookie=cookie)[0],404)
        request={"topic":"Separate workspace","voice":"Aoede","mode":"fixture","cap":0,
                 "request_id":str(uuid4())}
        self.assertEqual(self.request("/api/runs","POST",request,cookie=cookie,scope="default")[0],409)
        self.assertEqual(self.request("/api/runs","POST",request,cookie=cookie)[0],409)
        self.assertEqual(self.request("/api/runs","POST",request,cookie=cookie,scope=scope)[0],409)
        secondary_run=self.studio.workspaces.store(scope).create("Separate workspace","Aoede","fixture",0)
        self.assertEqual(self.request("/api/runs")[2]["runs"][0]["id"],main_run)
        self.assertEqual(self.request("/api/runs",cookie=cookie)[2]["runs"][0]["id"],secondary_run)
        self.assertEqual(self.request("/api/runs",cookie=cookie)[2]["workspace_id"],scope)
        self.assertEqual(self.request("/api/workspaces",cookie=cookie)[2]["active"],scope)

    def test_provider_key_and_model_pins_are_private_and_secondary_budget_stays_off(self):
        cookie,secondary=self.other_workspace()
        demo_value="fixture-Gemini-key-not-real-1"
        with patch.dict("os.environ",{"CUTLINE_STORAGE_ENCRYPTION_KEY":Fernet.generate_key().decode(),
                                     "CUTLINE_ENABLE_LIVE":"1"},clear=False):
            for address,scope in [("", "default"),(cookie,secondary)]:
                status,_,body=self.request("/api/providers/key","POST",{"key":demo_value},cookie=address,scope=scope)
                self.assertEqual(status,200)
                self.assertNotIn(demo_value,json.dumps(body))
                status,_,body=self.request("/api/providers",cookie=address)
                self.assertEqual(body["key"]["source"],"stored")
                self.assertNotIn(demo_value,json.dumps(body))
            self.assertTrue(self.request("/api/settings")[2]["live"])
            self.assertFalse(self.request("/api/settings",cookie=cookie)[2]["live"])
            payload={"topic":"Pinned private settings","voice":"Kore","mode":"live","cap":550,
                     "request_id":str(uuid4()),"confirmed":True}
            self.assertEqual(self.request("/api/runs","POST",payload,cookie=cookie,scope=secondary)[0],409)
            status,_,body=self.request("/api/runs","POST",payload,scope="default")
            self.assertEqual(status,201)
            rid=body["id"]
            run=self.request(f"/api/runs/{rid}")[2]
            self.assertNotIn("provider_key_version",run)
            self.assertNotIn("provider_models",run)
            with self.store.tx(False) as db:
                self.assertIsNotNone(db.execute("SELECT provider_key_version FROM runs WHERE id=?",(rid,)).fetchone()[0])
            self.assertEqual(self.request("/api/providers/key","POST",{"remove":True},scope="default")[0],200)
            self.assertFalse(self.request("/api/settings")[2]["live"])

    def test_publishing_rehearsal_uses_workspace_and_approved_export(self):
        cookie,scope=self.other_workspace()
        rid=self.store.create("A completed fixture export","Kore","fixture",0)
        media=self.store.root/rid
        media.mkdir()
        (media/"video.mp4").write_bytes(b"unpublished fixture")
        with self.store.tx() as db:
            db.execute("UPDATE runs SET state='approved' WHERE id=?",(rid,))
            db.execute("INSERT INTO steps(run_id, name, ordinal,state,provider,ceiling,artifact) "
                       "VALUES (?,'export',20,'done',NULL,0,'video.mp4')",(rid,))
        data={"run_id":rid,"scheduled_at":(datetime.now(timezone.utc)+timedelta(minutes=10)).isoformat(),
              "request_id":str(uuid4())}
        self.assertGreaterEqual(self.request("/api/publishing","POST",data,cookie=cookie,scope=scope)[0],400)
        status,_,created=self.request("/api/publishing","POST",data,scope="default")
        self.assertEqual(status,201)
        self.assertEqual(created["schedule"]["mode"],"dry_run")
        self.assertFalse(self.request("/api/publishing",cookie=cookie)[2]["schedules"])
        cancel="/api/publishing/"+created["schedule"]["id"]+"/cancel"
        self.assertEqual(self.request(cancel,"POST",{},scope="default")[2]["schedule"]["state"],"cancelled")
