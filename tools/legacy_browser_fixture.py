"""Disposable loopback Studio for real-browser recovery/naming verification.

No worker starts. All provider transports and non-loopback socket connections
are blocked. Real application routes serve fixture state; no successful product
response is mocked. The optional paid-dialog flag changes only this process's
environment and permits a temporary queue mutation, never provider execution.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager,ExitStack
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event,Thread
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request,urlopen
from wsgiref.simple_server import make_server

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from cryptography.fernet import Fernet
from cutline import media,providers
from cutline.db import Store,SCRIPT_JSON_FAILURE,SCRIPT_TOKEN_LIMIT
from cutline.provider_settings import save_settings
from cutline.server import Studio,Quiet

PASSWORD="offline-browser-fixture-only"
FIXTURE_KEY="offline-browser-fixture-not-a-provider-key"
FIXTURE_HEADER="cutline-offline-browser-v1"


class FixtureNetworkBlocked(RuntimeError):
    pass


class Fixture:
    def __init__(self,studio,*,paid_dialog,blocked):
        self.studio,self.store=studio,studio.store
        self.paid_dialog,self.blocked=paid_dialog,blocked
        self.runs={}
        self.url=None

    def set_key(self,key):
        with self.store.tx() as cx:
            save_settings(cx,{"enabled":True,"key":key})

    def saved_run(self,scenario):
        rid=self.store.create("Offline browser fixture: "+scenario,"Kore","live",550,pin_provider=True)
        folder=self.store.root/rid;folder.mkdir()
        with self.store.tx() as cx:
            cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
        if scenario=="replacement":
            self.store.step(rid,"script",0,"gemini",10)
            self.store.dispatch(rid,"script")
            self.store.transition(rid,"script","rejected",reason=SCRIPT_JSON_FAILURE)
            self.store.hold(rid,SCRIPT_JSON_FAILURE)
        else:
            manifest=[{"beat":i,"frames":90,"seconds":3,"text":text,"prompt":prompt,
                       "model":providers.VIDEO_MODEL,"ceiling":24}
                      for i,(text,prompt) in enumerate(media.FIXTURE,1)]
            with self.store.tx() as cx:
                cx.execute("UPDATE runs SET manifest=? WHERE id=?",(json.dumps(manifest),rid))
            stages=[("script",0,"script.json","gemini",10)]
            stages.extend((f"narration {i}",i,f"voice-{i}.wav","gemini",10) for i in range(1,5))
            stages.extend((f"shot {i}",10+i,f"shot-{i}.mp4",providers.VIDEO_PROVIDER,24) for i in range(1,5))
            for name,ordinal,filename,provider,ceiling in stages:
                self.store.step(rid,name,ordinal,provider,ceiling)
                if name.startswith("shot ") and name!="shot 1" and scenario!="local":
                    continue
                self.store.dispatch(rid,name)
                if name=="shot 1" and scenario!="local":
                    self.store.transition(rid,name,"accepted",receipt="offline-original-operation-"+rid)
                else:
                    # Saved identity fixtures are deliberately not a playable
                    # media-quality demo. No worker or decoder consumes them.
                    (folder/filename).write_text(json.dumps(media.FIXTURE) if name=="script" else "offline retained identity fixture")
                    self.store.transition(rid,name,"done",artifact=filename)
            self.store.hold(rid,"Offline saved operation fixture" if scenario!="local" else "Offline local rebuild fixture")
        self.runs[scenario]=rid
        return rid

    def seed(self):
        self.store.save_workspace({"name":"Browser original","brief":"Offline recovery and naming fixture","voice":"Kore","cap":550})
        self.studio.workspaces.create("History")
        self.set_key(FIXTURE_KEY+"-original")
        self.saved_run("accepted")
        self.set_key(FIXTURE_KEY+"-lost")
        lost=self.saved_run("missing_pin")
        with self.store.tx() as cx:
            version=cx.execute("SELECT provider_key_version FROM runs WHERE id=?",(lost,)).fetchone()[0]
        self.set_key(FIXTURE_KEY)
        with self.store.tx() as cx:
            cx.execute("DELETE FROM cutline_provider_versions WHERE id=?",(version,))
        self.saved_run("local")
        self.saved_run("replacement")
        self.studio.tenants.admission.bootstrap()

    def application(self,environ,start_response):
        path=environ["PATH_INFO"]
        if not path.startswith("/__fixture/"):
            return self.studio(environ,start_response)
        if (environ.get("HTTP_AUTHORIZATION")!=self.studio.credential or
                environ.get("HTTP_X_CUTLINE_FIXTURE")!=FIXTURE_HEADER or
                environ["REQUEST_METHOD"]!="POST"):
            status,body="403 Forbidden",{"error":"Use the isolated fixture control header and credential."}
        elif path=="/__fixture/stale-replacement":
            rid=self.runs["replacement"]
            with self.store.tx() as cx:
                cx.execute("UPDATE steps SET reason=? WHERE run_id=? AND name='script' AND state='rejected'",(SCRIPT_TOKEN_LIMIT,rid))
            status,body="200 OK",{"fixture_only":True,"mutation":"saved failure changed; any previous quote is stale"}
        else:
            status,body="404 Not Found",{"error":"Unknown fixture control."}
        raw=json.dumps(body).encode()
        start_response(status,[("Content-Type","application/json"),("Content-Length",str(len(raw))),("Cache-Control","no-store")])
        return [raw]

    def request(self,path,payload=None,*,control=False):
        headers={"Authorization":self.studio.credential}
        if payload is not None:
            headers.update({"Content-Type":"application/json","X-Cutline-Intent":"studio","X-Cutline-Workspace":"default"})
        if control:
            headers["X-Cutline-Fixture"]=FIXTURE_HEADER
        request=Request(self.url+path,data=None if payload is None else json.dumps(payload).encode(),headers=headers)
        try:
            with urlopen(request,timeout=5) as response:
                return response.status,json.load(response)
        except HTTPError as error:
            return error.code,json.load(error)

    def snapshot(self,scenario):
        rid=self.runs[scenario]
        status,view=self.request("/api/runs/"+rid)
        assert status==200
        _,settings=self.request("/api/settings")
        with self.store.tx(False) as cx:
            run=cx.execute("SELECT provider_key_version,recovery_only FROM runs WHERE id=?",(rid,)).fetchone()
            pin_present=bool(cx.execute("SELECT 1 FROM cutline_provider_versions WHERE id=?",(run[0],)).fetchone())
            receipts=[r[0] for r in cx.execute("SELECT request_id FROM steps WHERE run_id=? AND request_id IS NOT NULL ORDER BY name",(rid,))]
        return {"scenario":scenario,"state":view["state"],"exposure_cents":view["exposure"],
                "current_key_configured":settings["key_configured"],"live_enabled":settings["live"],
                "original_pin_present":pin_present,"pin_identity_sha256":hashlib.sha256((run[0] or "").encode()).hexdigest(),
                "receipt_identity_sha256":[hashlib.sha256(r.encode()).hexdigest() for r in receipts],
                "recovery_only":bool(run[1]),"actions":view["actions"]}

    def check(self):
        before=self.snapshot("accepted")
        assert before["actions"]["resume"]["eligible"] and before["actions"]["resume"]["kind"]=="poll"
        assert self.request("/api/providers/key",{"remove":True})[0]==200
        after=self.snapshot("accepted")
        assert not after["current_key_configured"]
        for key in ("original_pin_present","pin_identity_sha256","receipt_identity_sha256","exposure_cents","actions"):
            assert after[key]==before[key],key
        assert self.request("/api/providers/key",{"key":FIXTURE_KEY})[0]==200
        missing=self.snapshot("missing_pin")
        assert missing["current_key_configured"] and not missing["original_pin_present"]
        assert missing["actions"]["resume"]["reason_code"]=="ORIGINAL_PIN_UNAVAILABLE"
        local=self.snapshot("local")
        assert local["actions"]["resume"]["eligible"] and local["actions"]["resume"]["kind"]=="local"
        replacement=self.snapshot("replacement")
        assert replacement["actions"]["replace"]["eligible"]==self.paid_dialog
        if not self.paid_dialog:
            assert replacement["actions"]["replace"]["reason_code"]=="LIVE_PAUSED"
        _,settings=self.request("/api/settings")
        assert not settings["account"]["google_configured"] and not settings["youtube"]["configured"]
        assert self.studio.worker is None and self.studio.supervisor is None and not self.blocked
        return {"status":"http_fixture_verified","browser_status":"not_run",
                "screen_reader_status":"not_run","fixture_only":True,"worker_started":False,
                "paid_dialog_fixture":self.paid_dialog,"provider_transport_attempts":0,
                "current_key_removal":{"before":before,"after":after},
                "missing_original_pin":missing,"local_rebuild":local,"replacement":replacement}


@contextmanager
def running_fixture(*,paid_dialog=False,port=0):
    """Always owns disposable data. No data/key/environment input is accepted."""
    blocked=[]
    def deny_provider(*args,**kwargs):
        blocked.append("provider_transport")
        raise FixtureNetworkBlocked("Provider transport is disabled in the offline browser fixture.")
    original_connect=socket.socket.connect
    def local_connect(sock,address):
        if isinstance(address,tuple) and address[0] not in ("127.0.0.1","::1","localhost"):
            blocked.append("external_socket")
            raise FixtureNetworkBlocked("External connections are disabled in the offline browser fixture.")
        return original_connect(sock,address)
    with TemporaryDirectory(prefix="cutline-browser-fixture-") as data,ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ,{"CUTLINE_STORAGE_ENCRYPTION_KEY":Fernet.generate_key().decode(),
            "CUTLINE_ENABLE_LIVE":"1" if paid_dialog else "0","PATH":os.environ.get("PATH",os.defpath)},clear=True))
        stack.enter_context(patch.object(socket.socket,"connect",local_connect))
        for name in ("gemini","submit","poll","download"):
            stack.enter_context(patch.object(providers.Live,name,deny_provider))
        stack.enter_context(patch.object(providers,"build_opener",deny_provider))
        fixture=Fixture(Studio(Store(data,allow_legacy_key=False),PASSWORD),paid_dialog=paid_dialog,blocked=blocked)
        fixture.seed()
        with make_server("127.0.0.1",port,fixture.application,handler_class=Quiet) as server:
            thread=Thread(target=server.serve_forever,daemon=True,name="offline-fixture-http")
            thread.start()
            fixture.url=f"http://127.0.0.1:{server.server_port}"
            try:
                yield fixture
            finally:
                server.shutdown();thread.join(timeout=5)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve",action="store_true",help="Keep the verified loopback fixture running until interrupted")
    parser.add_argument("--replacement-dialog",action="store_true",help="Allow the temporary local replacement quote/queue UI; all provider execution remains blocked")
    parser.add_argument("--port",type=int,default=0)
    parser.add_argument("--report",type=Path,help="Write redacted observed HTTP evidence; never labels unrun browser checks as passing")
    args=parser.parse_args()
    if not 0<=args.port<=65535:
        parser.error("Choose a loopback port from 0 to 65535.")
    with running_fixture(paid_dialog=args.replacement_dialog,port=args.port) as fixture:
        report=fixture.check()
        root=Path(__file__).resolve().parents[1]
        report["source_files_sha256"]={name:hashlib.sha256((root/name).read_bytes()).hexdigest()
            for name in ("cutline/actions.py","cutline/admission.py","cutline/db.py","cutline/server.py","cutline/workspaces.py","web/studio.js","web/settings.js")}
        report["git_head"]=subprocess.check_output(["git","rev-parse","HEAD"],cwd=root,text=True).strip()
        if args.report:
            args.report.parent.mkdir(parents=True,exist_ok=True)
            args.report.write_text(json.dumps(report,indent=2)+"\n")
        print(json.dumps({"fixture_url":fixture.url,"fixture_username":"owner","fixture_password":PASSWORD,
            "routes":{scenario:fixture.url+"/runs/"+rid for scenario,rid in fixture.runs.items()},
            "settings":fixture.url+"/settings","http_status":report["status"],"browser_status":"not_run",
            "serving":args.serve,"paid_dialog_fixture":args.replacement_dialog}),flush=True)
        if args.serve:
            try:
                Event().wait()
            except KeyboardInterrupt:
                pass


if __name__=="__main__":
    main()
