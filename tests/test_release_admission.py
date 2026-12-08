import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults

from test_release_deploy import app


class ReleaseAdmissionTests(unittest.TestCase):
    def test_deploy_first_blocks_create_resume_replace_without_blocking_readiness(self):
        from cutline.db import Store
        from cutline.server import Studio
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ,{"CUTLINE_PUBLIC_SIGNUP":"0",
                "CUTLINE_ENABLE_LIVE":"1","CUTLINE_GEMINI_KEY":"local-fake-transport-test-key"}):
            root=Path(temp)
            (root/"gate").touch()
            store=Store(root)
            studio=Studio(store,"offline-test")
            studio.release_lock=root/"gate"
            def request(path, method="POST", **data):
                payload=json.dumps(data).encode()
                env={}
                setup_testing_defaults(env)
                env.update(PATH_INFO=path,REQUEST_METHOD=method,CONTENT_TYPE="application/json",
                           CONTENT_LENGTH=str(len(payload)),HTTP_X_CUTLINE_INTENT="studio",
                           HTTP_AUTHORIZATION="Basic "+base64.b64encode(b"owner:offline-test").decode())
                env["wsgi.input"]=io.BytesIO(payload)
                result=[]
                content=b"".join(studio(env,lambda status,headers:result.append((status,dict(headers)))))
                return *result[0],content
            body=dict(topic="Why rain smells fresh",voice="Kore",mode="live",cap=550,confirmed=True,request_id=str(uuid.uuid4()))
            run_id="a"*8+"-"+"a"*4+"-"+"a"*4+"-"+"a"*4+"-"+"a"*12
            with app.exclusive_admission(root/"gate"):
                for path in ("/api/runs",f"/api/runs/{run_id}/resume",f"/api/runs/{run_id}/replace"):
                    status,headers,content=request(path,**body)
                    self.assertEqual(status,"503 Service Unavailable")
                    self.assertEqual(headers["Retry-After"],"10")
                    self.assertIn(b"No Short was queued",content)
                self.assertEqual(request("/healthz","GET")[0],"200 OK")
                self.assertEqual(store.list(),[])
            status,_,content=request("/api/runs",**body)
            self.assertEqual(status,"201 Created",content)
            self.assertEqual(len(store.list()),1)
            with self.assertRaisesRegex(RuntimeError,"queued or running"):
                app.assert_idle(root)

    def test_active_worker_or_admission_in_another_process_refuses_rollout(self):
        with tempfile.TemporaryDirectory() as temp:
            gate=Path(temp)/"gate"
            gate.touch()
            script = """
import sys
from cutline.server import admission_lock
with admission_lock(sys.argv[1]) as allowed:
    assert allowed
    print(allowed, flush=True)
    sys.stdin.read()
"""
            proc=subprocess.Popen([sys.executable,"-c",script,str(gate)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
            try:
                self.assertEqual(proc.stdout.readline(),"True\n")
                with self.assertRaisesRegex(RuntimeError,"active"):
                    with app.exclusive_admission(gate):
                        self.fail("deployment must not enter the protected section")
            finally:
                proc.communicate(timeout=10)
            with app.exclusive_admission(gate):
                pass

