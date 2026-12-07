import argparse
import base64
import hmac
import json
import logging
import os
from pathlib import Path
import re
import threading
from wsgiref.simple_server import make_server, WSGIServer, WSGIRequestHandler
from socketserver import ThreadingMixIn

from .db import Conflict, Store, VOICES, DAILY_CAP, MONTHLY_CAP
from .engine import Engine
from .media import MediaError, captioned_export
from .providers import Live

WEB = Path(__file__).resolve().parent.parent / "web"
RUN = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
PAGES = {"/":"home.html","/create":"index.html","/runs":"runs.html","/library":"library.html","/settings":"settings.html"}
ASSETS = {"/studio.css":("studio.css","text/css"),
          "/studio.js":("studio.js","text/javascript"),
          "/home.css":("home.css","text/css"),"/home.js":("home.js","text/javascript"),"/home-mark.svg":("home-mark.svg","image/svg+xml")}


class Studio:
    def __init__(self,store,password):
        self.store, self.live = store, Live()
        self.worker = None
        self.caption_export_lock = threading.Lock()
        self.credential = ("Basic "+base64.b64encode(("owner:"+password).encode()).decode()) if password else None

    def __call__(self,e,start):
        def respond(status,payload,content="application/json",more=()):
            if content=="application/json":
                payload = json.dumps(payload).encode()
            start(status,[("Content-Type",content),("Content-Length",str(len(payload) if isinstance(payload,bytes) else payload.size)),
                          ("Cache-Control","no-store"),("X-Content-Type-Options","nosniff"),("Referrer-Policy","no-referrer"),
                          ("Content-Security-Policy","default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'"),
                          *more])
            if e["REQUEST_METHOD"]=="HEAD":
                return []
            return [payload] if isinstance(payload,bytes) else payload

        method,path = e["REQUEST_METHOD"],e["PATH_INFO"]
        if path=="/healthz" and method in ("HEAD","GET"):
            with self.store.tx(False) as cx:
                cx.execute("SELECT 1 FROM runs LIMIT 1").fetchone()
            if self.worker is not None and not self.worker.is_alive():
                return respond("503 Service Unavailable",{"status":"worker unavailable"})
            return respond("200 OK",{"status":"ok"})
        if self.credential and not hmac.compare_digest(e.get("HTTP_AUTHORIZATION","").encode(),self.credential.encode()):
            return respond("401 Unauthorized",{"error":"Sign in to this private studio."},
                           more=[("WWW-Authenticate",'Basic realm="ReelFurnace", charset="UTF-8"')])
        if method in ("GET","HEAD"):
            page=PAGES.get(path)
            if re.fullmatch(rf"/runs/{RUN}",path):
                page="run.html"
            if page:
                return respond("200 OK",(WEB/page).read_bytes(),"text/html; charset=utf-8")
        if method=="GET" and path=="/api/settings":
            return respond("200 OK",{"key_configured":bool(self.live.google),"live":self.live.enabled,
                                     "daily_cap":DAILY_CAP,"monthly_cap":MONTHLY_CAP})
        submission = re.fullmatch(rf"/api/submissions/({RUN})",path)
        if method=="GET" and submission:
            with self.store.tx(False) as cx:
                row = cx.execute("SELECT run_id FROM submissions WHERE request_id=?",
                                 (submission.group(1),)).fetchone()
            return respond("200 OK",{"id":row["run_id"] if row else None})
        if method=="GET" and path=="/api/library":
            return respond("200 OK",{"runs":self.store.list(finished=True)})
        if method in ("GET","HEAD") and path in ASSETS:
            file,kind = ASSETS[path]
            return respond("200 OK",(WEB/file).read_bytes(),kind+"; charset=utf-8")
        if method=="GET" and path=="/api/runs":
            return respond("200 OK",{"runs":self.store.list(),"voices":VOICES,"live":self.live.enabled})
        match = re.fullmatch(rf"/api/runs/({RUN})(?:/(video|captions|video-captioned|resume|replace|approve))?",path)
        if match and method in ("GET","HEAD"):
            rid,action = match.groups()
            view = self.store.view(rid)
            if view:
                if not action:
                    return respond("200 OK",view)
                if action in ("video","captions","video-captioned") and view["state"] in ("review","approved"):
                    name = {"video":"video.mp4", "captions":"captions.vtt",
                            "video-captioned":"video-captioned-v1.mp4"}[action]
                    kind = "text/vtt; charset=utf-8" if action=="captions" else "video/mp4"
                    p = self.store.root/rid/name
                    if p.is_file():
                        total = p.stat().st_size
                        begin,end = 0,total-1
                        supplied = e.get("HTTP_RANGE")
                        headers = [("Accept-Ranges","bytes")]
                        if supplied:
                            interval = re.fullmatch(r"bytes=(\d{0,16})-(\d{0,16})",supplied)
                            if interval and any(interval.groups()):
                                lo,hi = interval.groups()
                                if lo:
                                    begin = int(lo)
                                    end = min(int(hi),end) if hi else end
                                else:
                                    begin = max(0,total-int(hi))
                            if not interval or not any(interval.groups()) or not 0<=begin<=end<total:
                                return respond("416 Range Not Satisfiable",{"error":"Invalid byte range."},
                                               more=[("Content-Range",f"bytes */{total}")])
                            headers.append(("Content-Range",f"bytes {begin}-{end}/{total}"))
                        return respond("206 Partial Content" if supplied else "200 OK",FilePart(p,begin,end),kind,headers)
        if method=="POST":
            if e.get("HTTP_X_CUTLINE_INTENT")!="studio" or e.get("CONTENT_TYPE","").split(";")[0]!="application/json":
                return respond("403 Forbidden",{"error":"Use the studio's controls to submit a request."})
            try:
                size = int(e.get("CONTENT_LENGTH") or 0)
                if not 1<=size<=5000:
                    raise ValueError("Invalid request size.")
                data = json.loads(e["wsgi.input"].read(size))
                if type(data) is not dict:
                    raise ValueError("Invalid request.")
                if path=="/api/runs":
                    mode = data.get("mode")
                    if mode=="live" and (not self.live.enabled or data.get("confirmed") is not True):
                        raise Conflict("Live mode requires configured providers and explicit authorization.")
                    if not data.get("request_id"):
                        raise ValueError("Missing submission identifier.")
                    rid = self.store.create(data.get("topic"),data.get("voice"),mode,data.get("cap"),data["request_id"])
                    return respond("201 Created",{"id":rid})
                if match:
                    rid,action = match.groups()
                    if action=="video-captioned":
                        run=self.store.view(rid)
                        if not run or run["state"] not in ("review","approved"):
                            return respond("404 Not Found",{"error":"A verified export is required."})
                        if not self.caption_export_lock.acquire(blocking=False):
                            return respond("409 Conflict",{"error":"Another caption export is preparing. Try again in a moment."})
                        try:
                            captioned_export(self.store.root/rid)
                        except (MediaError, OSError):
                            return respond("503 Service Unavailable",{"error":"The captioned export couldn’t be prepared. Your clean video is still available."})
                        finally:
                            self.caption_export_lock.release()
                        return respond("200 OK",{"url":f"/api/runs/{rid}/video-captioned"})
                    if action=="resume":
                        run=self.store.view(rid)
                        if run and run["mode"]=="live" and not self.live.enabled:
                            raise Conflict("Live generation is paused. The previous error and saved provider requests have been preserved.")
                        self.store.resume(rid)
                        return respond("200 OK",{"ok":True})
                    if action=="replace":
                        if data.get("confirmed") is not True or not self.live.enabled:
                            raise Conflict("Replacement requires live credentials and explicit confirmation.")
                        self.store.replace_rejected(rid,data.get("ceiling"))
                        return respond("200 OK",{"ok":True})
                    if action=="approve":
                        with self.store.tx() as cx:
                            count = cx.execute("UPDATE runs SET state='approved',updated=unixepoch() "
                                               "WHERE id=? AND state='review'", (rid,)).rowcount
                            if count!=1:
                                raise Conflict("Only a verified export can be approved.")
                            self.store.event(cx,rid,"review","Approved by studio owner")
                        return respond("200 OK",{"ok":True})
            except (json.JSONDecodeError,UnicodeError):
                return respond("400 Bad Request",{"error":"The request is not valid JSON."})
            except ValueError as err:
                return respond("400 Bad Request",{"error":str(err)})
            except Conflict as err:
                return respond("409 Conflict",{"error":str(err)})
        return respond("404 Not Found",{"error":"Not found."})


class FilePart:
    def __init__(self,path,begin,end):
        self.path,self.begin,self.size = path,begin,end-begin+1

    def __iter__(self):
        with self.path.open("rb") as f:
            f.seek(self.begin)
            left = self.size
            while left:
                chunk = f.read(min(left,128*1024))
                if not chunk:
                    return
                left -= len(chunk)
                yield chunk


class Server(ThreadingMixIn,WSGIServer):
    daemon_threads = True


class Quiet(WSGIRequestHandler):
    def log_message(self,*args):
        pass


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser()
    p.add_argument("--host",default="127.0.0.1")
    p.add_argument("--port",type=int,default=8078)
    p.add_argument("--data",default="data")
    options = p.parse_args()
    password = os.getenv("CUTLINE_OWNER_PASSWORD")
    if (options.host not in ("127.0.0.1","::1","localhost") or Live().enabled) and (not password or len(password)<24):
        p.error("Set CUTLINE_OWNER_PASSWORD (24+ characters) before binding publicly or enabling paid providers.")
    db = Store(options.data)
    stop = threading.Event()
    studio = Studio(db,password)
    with make_server(options.host,options.port,studio,server_class=Server,handler_class=Quiet) as server:
        worker = Engine(db)
        def supervise():
            try:
                worker.serve(stop)
            except Exception:
                logging.exception("Generation worker stopped")
        thread = threading.Thread(target=supervise,daemon=True)
        studio.worker = thread
        thread.start()
        print(f"Cutline Studio listening on {options.host}:{options.port}",flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            stop.set()


if __name__=="__main__":
    main()

