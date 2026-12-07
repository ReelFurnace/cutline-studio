import argparse
import base64
import hmac
import fcntl
import json
import logging
import os
from pathlib import Path
from http import HTTPStatus
import re
import threading
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server, WSGIServer, WSGIRequestHandler
from socketserver import ThreadingMixIn

from .db import Conflict, Store, VOICES, DAILY_CAP, MONTHLY_CAP
from .engine import Engine
from .media import MediaError, captioned_export
from .providers import Live
from .publishing import Publishing
from .provider_settings import ProviderSettingsError, public_settings, save_settings
from .workspaces import Workspaces, DEFAULT
from . import suggestions
from .google_accounts import GoogleAccounts, OAuthError, LOGIN, YOUTUBE

WEB = Path(__file__).resolve().parent.parent / "web"
RUN = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
PAGES = {"/":"home.html","/create":"index.html","/runs":"runs.html","/library":"library.html","/settings":"settings.html","/publishing":"publishing.html"}
ASSETS = {"/studio.css":("studio.css","text/css"),
          "/studio.js":("studio.js","text/javascript"),
          "/home.css":("home.css","text/css"),"/home.js":("home.js","text/javascript"),"/home-mark.svg":("home-mark.svg","image/svg+xml"),
          "/settings.js":("settings.js","text/javascript"),"/settings.css":("settings.css","text/css"),"/publishing.js":("publishing.js","text/javascript"),
          "/publishing.css":("publishing.css","text/css")}


class Studio:
    def __init__(self,store,password):
        self.store, self.live = store, Live()
        self.worker = None
        self.accounts = GoogleAccounts(store)
        self.workspaces = Workspaces(store)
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
        def redirect(location,cookies=()):
            return respond("303 See Other",b"","text/plain; charset=utf-8",
                           more=[("Location",location),*(("Set-Cookie",v) for v in cookies)])

        cookie=e.get("HTTP_COOKIE","")
        if method in ("GET","HEAD") and path in ("/sign-in","/studio.css","/settings.css","/settings.js","/home-mark.svg"):
            if path=="/sign-in":
                return respond("200 OK",(WEB/"sign-in.html").read_bytes(),"text/html; charset=utf-8")
            asset,kind=ASSETS[path]
            return respond("200 OK",(WEB/asset).read_bytes(),kind+"; charset=utf-8")
        oauth=re.fullmatch(r"/auth/(google|youtube)/(start|callback)",path) if method=="GET" else None
        if oauth:
            provider,action=oauth.groups()
            kind=LOGIN if provider=="google" else YOUTUBE
            if action=="start":
                if provider=="youtube":
                    return respond("405 Method Not Allowed",{"error":"Use the YouTube check in Settings."},more=[("Allow","POST")])
                try:
                    url,state_cookie=self.accounts.begin(kind,cookie)
                    return redirect(url,[state_cookie])
                except OAuthError:
                    return redirect("/sign-in?status=google-error")
            try:
                query=parse_qs(e.get("QUERY_STRING",""),max_num_fields=20,keep_blank_values=True)
                _,cookies=self.accounts.finish(kind,cookie,query)
                return redirect("/settings?status="+("google-connected" if provider=="google" else "youtube-connected"),cookies)
            except (ValueError,OAuthError):
                if provider=="youtube" and self.accounts.authenticated(cookie):
                    return redirect("/settings?status=youtube-error")
                return redirect("/sign-in?status=google-error")
        google_session=self.accounts.authenticated(cookie)
        basic_session=bool(self.credential and hmac.compare_digest(e.get("HTTP_AUTHORIZATION","").encode(),self.credential.encode()))
        owner_session=google_session or basic_session
        if not owner_session and (self.credential or self.accounts.login_enabled or self.live.deployment_enabled):
            return respond("401 Unauthorized",{"error":"Sign in to this private studio at /sign-in."},
                           more=[("WWW-Authenticate",'Basic realm="ReelFurnace", charset="UTF-8"')])
        workspace_id=self.workspaces.active(cookie)
        store=self.workspaces.store(workspace_id)
        def workspace_mutation():
            marked=e.get("HTTP_X_CUTLINE_WORKSPACE")
            if marked!=workspace_id and (marked or workspace_id!=DEFAULT):
                raise Conflict("This tab is showing a different workspace. Reload, then try again.")
        def provider_status():
            with store.tx(False) as cx:
                return public_settings(cx)
        def workspace_live():
            return workspace_id==DEFAULT and self.live.deployment_enabled and provider_status()["ready"]

        if method in ("GET","HEAD"):
            page=PAGES.get(path)
            if re.fullmatch(rf"/runs/{RUN}",path):
                page="run.html"
            if page:
                return respond("200 OK",(WEB/page).read_bytes(),"text/html; charset=utf-8")
        if method=="GET" and path=="/api/settings":
            sessions={"count":0,"sessions":[]}
            if google_session:
                try:
                    sessions=self.accounts.account_sessions(cookie)
                except OAuthError as error:
                    if not basic_session:
                        return respond("401 Unauthorized",{"error":error.public})
                    google_session=False
            channels=self.accounts.youtube_channels() if google_session else []
            connection=self.accounts.youtube_connection() if google_session else {"status":"not_connected","checked_at":None}
            return respond("200 OK",{"key_configured":provider_status()["configured"],"live":workspace_live(),
                                     "daily_cap":DAILY_CAP,"monthly_cap":MONTHLY_CAP,"voices":VOICES,
                                     "workspace":store.workspace(),"workspace_id":workspace_id,
                                     "account":{"google_configured":self.accounts.login_enabled,
                                                "signed_in_with_google":google_session,
                                                "sessions":sessions},
                                     "youtube":{"configured":self.accounts.youtube_enabled,
                                                "channels":channels,"channel":channels[0] if channels else None,**connection}})
        if method=="GET" and path=="/api/workspaces":
            return respond("200 OK",{"active":workspace_id,"workspaces":self.workspaces.list()})
        if method=="GET" and path=="/api/providers":
            p=provider_status()
            names={"text":"text","tts":"narration","video":"video"}
            return respond("200 OK",{
                "key":{"configured":p["configured"],"editable":p["encryption_available"] and (google_session or basic_session),
                       "source":{"workspace":"stored","legacy":"environment","missing":"missing"}[p["source"]]},
                "models":{k:p["models"][v] for k,v in names.items()},
                "options":{k:[{"id":id_,"label":id_} for id_ in p["options"][v]] for k,v in names.items()}})
        if method=="GET" and path=="/api/publishing":
            return respond("200 OK",{"mode":"dry_run","workspace_id":workspace_id,"schedules":Publishing(store).list()})
        submission = re.fullmatch(rf"/api/submissions/({RUN})",path)
        if method=="GET" and submission:
            with store.tx(False) as cx:
                row = cx.execute("SELECT run_id FROM submissions WHERE request_id=?",
                                 (submission.group(1),)).fetchone()
            return respond("200 OK",{"id":row["run_id"] if row else None})
        if method=="GET" and path=="/api/library":
            return respond("200 OK",{"runs":store.list(finished=True),"workspace_id":workspace_id})
        if method in ("GET","HEAD") and path in ASSETS:
            file,kind = ASSETS[path]
            return respond("200 OK",(WEB/file).read_bytes(),kind+"; charset=utf-8")
        if method=="GET" and path=="/api/runs":
            show_suggest=bool(owner_session and suggestions.enabled())
            can_suggest=False
            if show_suggest:
                provider = provider_status()
                can_suggest=bool(provider["ready"] and (workspace_id==DEFAULT or provider["source"]=="workspace")
                                 and store.workspace()["brief"].strip())
            return respond("200 OK",{"runs":store.list(),"voices":VOICES,"live":workspace_live(),
                                     "topic_suggestions_enabled":show_suggest,"topic_suggestions":can_suggest,"workspace_id":workspace_id})
        match = re.fullmatch(rf"/api/runs/({RUN})(?:/(video|captions|video-captioned|resume|replace|approve))?",path)
        if match and method in ("GET","HEAD"):
            rid,action = match.groups()
            view = store.view(rid)
            if view:
                if not action:
                    return respond("200 OK",view)
                if action in ("video","captions","video-captioned") and view["state"] in ("review","approved"):
                    name = {"video":"video.mp4", "captions":"captions.vtt",
                            "video-captioned":"video-captioned-v1.mp4"}[action]
                    kind = "text/vtt; charset=utf-8" if action=="captions" else "video/mp4"
                    p = store.root/rid/name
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
                if path not in ("/auth/youtube/start","/api/youtube/disconnect","/api/youtube/check","/api/auth/sign-out","/api/auth/sign-out-others"):
                    workspace_mutation()
                if path=="/api/topic-suggestion":
                    if not owner_session or not suggestions.enabled():
                        return respond("403 Forbidden",{"error":"AI topic suggestions aren’t enabled for this studio."})
                    if data != {"confirmed":True} or data.get("confirmed") is not True:
                        raise ValueError("Confirm the Gemini text request before asking for a suggestion.")
                    try:
                        result = suggestions.draft(self.store,store,workspace_id)
                    except suggestions.SuggestionLimited as err:
                        return respond("429 Too Many Requests",{"error":str(err)})
                    except suggestions.SuggestionUnavailable as err:
                        return respond("503 Service Unavailable",{"error":str(err)})
                    return respond("200 OK",{"suggestion":result,"workspace_id":workspace_id})
                if path in ("/api/workspaces","/api/workspaces/switch"):
                    if path=="/api/workspaces":
                        chosen=self.workspaces.create(data.get("name"))
                    else:
                        chosen=data.get("id")
                    self.workspaces.store(chosen)
                    value={"active":chosen}
                    if path=="/api/workspaces":
                        value["id"]=chosen
                    setting=self.workspaces.cookie(chosen,secure=bool(self.accounts.origin))
                    return respond("200 OK",value,more=[("Set-Cookie",setting)])
                if path in ("/api/providers","/api/providers/key"):
                    if not (google_session or basic_session):
                        return respond("403 Forbidden",{"error":"Sign in as the studio owner to change Gemini credentials or models."})
                    with store.tx() as cx:
                        settings=public_settings(cx)
                        if path=="/api/providers":
                            change={"enabled":settings["enabled"],"models":{
                                "text":data.get("text"),"narration":data.get("tts"),"video":data.get("video")}}
                        elif data.get("remove") is True:
                            change={"enabled":False,"remove":True}
                        else:
                            if not isinstance(data.get("key"),str) or not data["key"].strip():
                                raise ValueError("Enter a Gemini API key to save it.")
                            change={"enabled":True,"key":data["key"]}
                        save_settings(cx,change)
                    return respond("200 OK",{"ok":True})
                if path=="/api/publishing":
                    if data.get("channel_id") is not None:
                        raise ValueError("A local rehearsal does not use a YouTube channel.")
                    row=Publishing(store).create(data.get("run_id"),data.get("scheduled_at"),data.get("request_id"))
                    return respond("201 Created",{"schedule":row})
                cancel = re.fullmatch(rf"/api/publishing/({RUN})/cancel",path)
                if cancel:
                    return respond("200 OK",{"schedule":Publishing(store).cancel(cancel.group(1))})
                if path=="/api/settings":
                    store.save_workspace(data)
                    return respond("200 OK",{"workspace":store.workspace()})
                if path in ("/auth/youtube/start","/api/youtube/disconnect","/api/youtube/check","/api/auth/sign-out","/api/auth/sign-out-others"):
                    if not self.accounts.origin or e.get("HTTP_ORIGIN")!=self.accounts.origin:
                        return respond("403 Forbidden",{"error":"Use this studio’s account controls."})
                if path=="/auth/youtube/start":
                    url,state_cookie=self.accounts.begin(YOUTUBE,cookie)
                    return respond("200 OK",{"url":url},more=[("Set-Cookie",state_cookie)])
                if path=="/api/auth/sign-out-others":
                    return respond("200 OK",{"revoked":self.accounts.logout_other_sessions(cookie)})
                if path=="/api/auth/sign-out":
                    expiry=self.accounts.logout(cookie)
                    return respond("200 OK",{"ok":True},more=[("Set-Cookie",expiry)])
                if path=="/api/youtube/check":
                    return respond("200 OK",self.accounts.check_youtube(cookie))
                if path=="/api/youtube/disconnect":
                    self.accounts.disconnect_youtube(cookie)
                    return respond("200 OK",{"ok":True})
                if path=="/api/runs":
                    mode = data.get("mode")
                    if mode=="live" and (not workspace_live() or data.get("confirmed") is not True):
                        raise Conflict("Live mode requires configured providers and explicit authorization.")
                    if not data.get("request_id"):
                        raise ValueError("Missing submission identifier.")
                    rid = store.create(data.get("topic"),data.get("voice"),mode,data.get("cap"),data["request_id"],pin_provider=True)
                    return respond("201 Created",{"id":rid})
                if match:
                    rid,action = match.groups()
                    if action=="video-captioned":
                        run=store.view(rid)
                        if not run or run["state"] not in ("review","approved"):
                            return respond("404 Not Found",{"error":"A verified export is required."})
                        if not self.caption_export_lock.acquire(blocking=False):
                            return respond("409 Conflict",{"error":"Another caption export is preparing. Try again in a moment."})
                        try:
                            captioned_export(store.root/rid)
                        except (MediaError, OSError):
                            return respond("503 Service Unavailable",{"error":"The captioned export couldn’t be prepared. Your clean video is still available."})
                        finally:
                            self.caption_export_lock.release()
                        return respond("200 OK",{"url":f"/api/runs/{rid}/video-captioned"})
                    if action=="resume":
                        run=store.view(rid)
                        if run and run["mode"]=="live" and not (workspace_id==DEFAULT and self.live.deployment_enabled):
                            raise Conflict("Live generation is paused. The previous error and saved provider requests have been preserved.")
                        store.resume(rid)
                        return respond("200 OK",{"ok":True})
                    if action=="replace":
                        if data.get("confirmed") is not True or not (workspace_id==DEFAULT and self.live.deployment_enabled):
                            raise Conflict("Replacement requires live credentials and explicit confirmation.")
                        store.replace_rejected(rid,data.get("ceiling"))
                        return respond("200 OK",{"ok":True})
                    if action=="approve":
                        with store.tx() as cx:
                            count = cx.execute("UPDATE runs SET state='approved',updated=unixepoch() "
                                               "WHERE id=? AND state='review'", (rid,)).rowcount
                            if count!=1:
                                raise Conflict("Only a verified export can be approved.")
                            store.event(cx,rid,"review","Approved by studio owner")
                        return respond("200 OK",{"ok":True})
            except ProviderSettingsError as err:
                return respond("409 Conflict",{"error":str(err)})
            except OAuthError as err:
                status=HTTPStatus(err.status)
                return respond(f"{status.value} {status.phrase}",{"error":err.public})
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
    if (options.host not in ("127.0.0.1","::1","localhost") or Live().deployment_enabled) and (not password or len(password)<24):
        p.error("Set CUTLINE_OWNER_PASSWORD (24+ characters) before binding publicly or enabling paid providers.")
    db = Store(options.data)
    stop = threading.Event()
    studio = Studio(db,password)
    with make_server(options.host,options.port,studio,server_class=Server,handler_class=Quiet) as server:
        def supervise():
            try:
                # Keep the original single-worker lock while visiting isolated workspaces
                # serially. This does not multiply FFmpeg processes or charge limits.
                with (db.root/"worker.lock").open("a") as lock:
                    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    workers={}
                    while not stop.is_set():
                        did_work=False
                        for row in studio.workspaces.list():
                            id_=row["id"]
                            if id_ not in workers:
                                child=studio.workspaces.store(id_)
                                with child.tx() as cx:
                                    cx.execute("UPDATE runs SET state='queued' WHERE state='running'")
                                workers[id_]=Engine(child,allow_live=id_==DEFAULT)
                            worker=workers[id_]
                            did_work=worker.tick() or did_work
                        if not did_work:
                            stop.wait(0.5)
            except Exception:
                logging.exception("Generation worker stopped")
        thread = threading.Thread(target=supervise,daemon=True)
        studio.worker = thread
        thread.start()
        def prune_accounts():
            while not stop.is_set():
                try:
                    studio.accounts.prune()
                except Exception as error:
                    logging.warning("Google account maintenance failed (%s)",type(error).__name__)
                stop.wait(60)
        threading.Thread(target=prune_accounts,daemon=True).start()
        def simulate_schedules():
            schedules={}
            while not stop.is_set():
                try:
                    for row in studio.workspaces.list():
                        id_=row["id"]
                        if id_ not in schedules:
                            schedules[id_]=Publishing(studio.workspaces.store(id_))
                        schedules[id_].tick()
                except Exception as error:
                    logging.warning("Dry-run scheduler failed (%s)",type(error).__name__)
                stop.wait(2)
        threading.Thread(target=simulate_schedules,daemon=True).start()
        print(f"ReelFurnace listening on {options.host}:{options.port}",flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            stop.set()


if __name__=="__main__":
    main()

