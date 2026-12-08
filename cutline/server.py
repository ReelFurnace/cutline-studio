import argparse
import base64
from contextlib import contextmanager
import hmac
import fcntl
import json
import logging
import os
from pathlib import Path
from http import HTTPStatus
import re
import stat
import sqlite3
import threading
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server, WSGIServer, WSGIRequestHandler
from socketserver import ThreadingMixIn

from .db import Conflict, Store, VOICES, DAILY_CAP, MONTHLY_CAP
from .engine import Engine
from .media import MediaError, captioned_export
from .providers import Live
from .provider_settings import (ProviderSettingsError, account_key_snapshot, account_public_settings,
                                preserve_original_account_key, public_settings, save_account_key, save_settings)
from .workspaces import Workspaces, DEFAULT
from . import suggestions
from .google_accounts import GoogleAccounts, OAuthError, LOGIN, YOUTUBE, YOUTUBE_TERMS_VERSION
from .public_accounts import Tenants

WEB = Path(__file__).resolve().parent.parent / "web"
RUN = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
PAGES = {"/":"home.html","/create":"index.html","/runs":"runs.html","/library":"library.html","/settings":"settings.html","/publishing":"publishing.html"}
ASSETS = {"/controls.css":("controls.css","text/css"),"/controls.js":("controls.js","text/javascript"),"/edit-bay.css":("edit-bay.css","text/css"),"/shell.css":("shell.css","text/css"),"/shell.js":("shell.js","text/javascript"),
          "/auth.css":("auth.css","text/css"),"/studio.css":("studio.css","text/css"),
          "/onboarding.js":("onboarding.js","text/javascript"),
          "/studio.js":("studio.js","text/javascript"),
          "/home.css":("home.css","text/css"),"/home.js":("home.js","text/javascript"),"/home-mark.svg":("home-mark.svg","image/svg+xml"),
          "/settings.js":("settings.js","text/javascript"),"/settings.css":("settings.css","text/css"),"/publishing.js":("publishing.js","text/javascript"),
          "/publishing.css":("publishing.css","text/css")}


@contextmanager
def admission_lock(path):
    """Shared with the host; never wait behind a rollout."""
    if path is None:
        yield True
        return
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Release admission lock must be a regular file.")
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


class Studio:
    def __init__(self,store,password):
        self.store, self.live = store, Live()
        self.worker = None
        self.release_lock = os.getenv("CUTLINE_ADMISSION_LOCK") or None
        self.accounts = GoogleAccounts(store)
        self.workspaces = Workspaces(store)
        self.tenants = Tenants(store,self.workspaces)
        self.caption_export_lock = threading.Lock()
        self.credential = ("Basic "+base64.b64encode(("owner:"+password).encode()).decode()) if password and not self.accounts.public_signup else None

    def maintain_google_accounts(self,stop=None):
        self.accounts.prune()
        for member,workspace,store in self.tenants.worklist(self.accounts.members(),skip_unavailable=True):
            if stop is not None and stop.is_set():
                break
            try:
                with admission_lock(self.release_lock) as admitted:
                    if not admitted:
                        break
                    self.accounts.youtube_for_workspace(store,member=member,workspace_id=workspace).maintain_youtube()
            except (OAuthError, Conflict, OSError, sqlite3.Error) as error:
                # The next bounded attempt is durable. Never log Google reply
                # bodies, workspace IDs, or credential data from maintenance.
                logging.debug("YouTube maintenance deferred (%s)",type(error).__name__)

    def __call__(self,e,start):
        path = e["PATH_INFO"]
        is_admission = e["REQUEST_METHOD"] == "POST" and (
            path in ("/api/runs","/api/topic-suggestion") or re.fullmatch(rf"/api/runs/{RUN}/(?:resume|replace)",path)
        )
        if not is_admission:
            return self._dispatch(e,start)
        with admission_lock(self.release_lock) as admitted:
            if admitted:
                return self._dispatch(e,start)
        payload = b'{"error":"ReelFurnace is updating. No Short was queued and no Gemini request was sent; try again shortly."}'
        start("503 Service Unavailable", [("Content-Type","application/json"),
              ("Content-Length",str(len(payload))), ("Cache-Control","no-store"), ("Retry-After","10")])
        return [payload]

    def _dispatch(self,e,start):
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
        public=self.accounts.public_signup
        if method in ("GET","HEAD"):
            if path=="/sign-up" and not public:
                return redirect("/sign-in")
            if path in ("/sign-in","/sign-up"):
                page="public-sign-in.html" if public else "sign-in.html"
                raw=(WEB/page).read_bytes()
                if path=="/sign-up":
                    raw=(raw.replace(b"<title>Sign in |",b"<title>Create an account |")
                         .replace(b"Sign in to ReelFurnace",b"Create your account")
                         .replace(b'New here? <a href="/sign-up">Create an account</a>',b'Already registered? <a href="/sign-in">Sign in</a>'))
                if not public and self.accounts.login_enabled:
                    raw=(raw.replace(b"<!-- google-sign-in -->",
                                     b'<a class="link-button google-action" href="/auth/google/start">'
                                     b'<span class="google-mark" aria-hidden="true">G</span> Continue with Google</a>')
                         .replace(b"Google sign-in isn't available for this studio yet.",
                                  b"Choose the Google account configured for this private studio."))
                return respond("200 OK",raw,"text/html; charset=utf-8")
            if path in ("/privacy","/terms") or (public and path=="/"):
                page="home.html" if path=="/" else "terms.html" if path=="/terms" else "privacy.html"
                raw=(WEB/page).read_bytes()
                if path=="/":
                    raw=(raw.replace(b"the private AI edit bay",b"an AI edit bay")
                         .replace(b"PRIVATE STUDIO",b"YOUR OWN WORKSPACE")
                         .replace(b"Private preview</span>",b'Public beta</span><a href="/privacy">Privacy</a>')
                         .replace(b'<!-- public-auth -->',b'<a class="pill secondary" href="/sign-in">Sign in</a><a class="pill" href="/sign-up">Create account</a>')
                         .replace(b' data-legacy-open',b' hidden'))
                return respond("200 OK",raw,"text/html; charset=utf-8")
            if path in ("/studio.css","/settings.css","/settings.js","/home-mark.svg","/auth.css","/controls.css","/controls.js") or (public and path in ASSETS):
                asset,kind=ASSETS[path]
                return respond("200 OK",(WEB/asset).read_bytes(),kind+"; charset=utf-8")
        oauth=re.fullmatch(r"/auth/(google|youtube)/(start|callback)",path) if method=="GET" else None
        if oauth and oauth.groups()==("youtube","start"):
            return respond("405 Method Not Allowed",{"error":"Connect YouTube in Settings."},more=[("Allow","POST")])
        if oauth and oauth.group(1)=="google":
            action=oauth.group(2)
            kind=LOGIN
            if action=="start":
                if not self.accounts.login_enabled:
                    return redirect("/sign-in")
                try:
                    url,state_cookie=self.accounts.begin(kind,cookie)
                    return redirect(url,[state_cookie])
                except OAuthError:
                    return redirect("/sign-in?status=google-error")
            if not self.accounts.login_enabled:
                return redirect("/sign-in")
            try:
                query=parse_qs(e.get("QUERY_STRING",""),max_num_fields=20,keep_blank_values=True)
                destination,cookies=self.accounts.finish(kind,cookie,query)
                if public and kind==LOGIN:
                    return redirect(destination,cookies)
                return redirect("/settings?status=google-connected",cookies)
            except (ValueError,OAuthError):
                return redirect("/sign-in?status=google-error")
        google_session=self.accounts.authenticated(cookie)
        basic_session=bool(self.credential and hmac.compare_digest(e.get("HTTP_AUTHORIZATION","").encode(),self.credential.encode()))
        owner_session=google_session or basic_session
        member=None if owner_session else self.accounts.member(cookie)
        if not (owner_session or member) and (public or self.credential or self.accounts.login_enabled or self.live.deployment_enabled):
            if public and method in ("GET","HEAD") and (path in PAGES or path=="/onboarding"
                                                       or re.fullmatch(rf"/runs/({RUN})",path)):
                return redirect("/sign-in")
            more=() if public else [("WWW-Authenticate",'Basic realm="ReelFurnace", charset="UTF-8"')]
            return respond("401 Unauthorized",{"error":"Sign in at /sign-in."},more=more)
        try:
            catalog=self.tenants.workspaces(member)
            workspace_id=catalog.active(cookie)
            store=catalog.store(workspace_id)
        except (Conflict, sqlite3.Error, OSError):
            return respond("503 Service Unavailable",{"error":"Saved workspace data is unavailable. No new provider request was started."})
        scope=f"{member or 'owner'}/{workspace_id}" if public else workspace_id
        needs_setup=bool(member and self.tenants.needs_onboarding(catalog))
        google_signed_in=bool(google_session or member)
        def youtube():
            return self.accounts.youtube_for_workspace(store,member=member,workspace_id=workspace_id)
        if oauth and oauth.group(1)=="youtube":
            if not google_signed_in:
                return redirect("/sign-in")
            try:
                query=parse_qs(e.get("QUERY_STRING",""),max_num_fields=20,keep_blank_values=True)
                _,cookies=youtube().finish(YOUTUBE,cookie,query)
            except (ValueError,OAuthError):
                return redirect("/settings?status=youtube-error")
            return redirect("/settings?status=youtube-connected",cookies)

        def workspace_mutation():
            marked=e.get("HTTP_X_CUTLINE_WORKSPACE")
            if marked!=scope and (public or marked or workspace_id!=DEFAULT):
                raise Conflict("This tab’s account or workspace changed. Reload, then try again.")
        allow_legacy=not public and workspace_id==DEFAULT and store.allow_legacy_key
        def inherited_key():
            with catalog.root.tx(False) as cx:
                return account_key_snapshot(cx)
        def provider_status(*, include_key_mask=False):
            default=inherited_key()
            with store.tx(False) as cx:
                return public_settings(cx,allow_legacy=allow_legacy,include_key_mask=include_key_mask,inherited_key=default)
        def paid_workspace():
            return self.live.deployment_enabled and bool(owner_session or member)
        def workspace_live():
            return paid_workspace() and not needs_setup and provider_status()["ready"]
        def topic_suggestions_enabled():
            return suggestions.enabled() and bool(owner_session or member) and not needs_setup
        def member_admission(*,request_id=None,new_run=False):
            return self.tenants.admit(member,self.accounts.members,store,request_id=request_id,new_run=new_run,hosted=public)

        if method in ("GET","HEAD"):
            if path=="/onboarding" and member:
                if not needs_setup:
                    return redirect("/create")
                return respond("200 OK",(WEB/"onboarding.html").read_bytes(),"text/html; charset=utf-8")
            if needs_setup and (path in PAGES or re.fullmatch(rf"/runs/({RUN})",path)):
                return redirect("/onboarding")

        if method in ("GET","HEAD"):
            page=PAGES.get(path)
            if re.fullmatch(rf"/runs/{RUN}",path):
                page="run.html"
            if page:
                return respond("200 OK",(WEB/page).read_bytes(),"text/html; charset=utf-8")
        if method=="GET" and path=="/api/settings":
            sessions={"count":0,"sessions":[]}
            if google_session or member:
                try:
                    sessions=(self.accounts.member_sessions(cookie) if member else self.accounts.account_sessions(cookie))
                except OAuthError as error:
                    if not basic_session:
                        return respond("401 Unauthorized",{"error":error.public})
                    google_session=False
            try:
                channels,connection=youtube().youtube_overview(cookie) if google_signed_in else ([], {"status":"not_connected","checked_at":None})
            except OAuthError as error:
                return respond("401 Unauthorized",{"error":error.public})
            return respond("200 OK",{"key_configured":provider_status()["configured"],"live":workspace_live(),
                                     "daily_cap":DAILY_CAP,"monthly_cap":MONTHLY_CAP,"voices":VOICES,
                                     "workspace":store.workspace(),"workspace_id":workspace_id,"workspace_scope":scope,
                                     "onboarding_required":needs_setup,"account_connected":bool(owner_session or member),
                                     "account":{"google_configured":self.accounts.login_enabled,
                                                "signed_in_with_google":bool(google_session or member),
                                                "sessions":sessions},
                                     "youtube":{"configured":self.accounts.youtube_enabled,
                                                "channels":channels,"channel":channels[0] if channels else None,**connection}})
        if method=="GET" and path=="/api/workspaces":
            return respond("200 OK",{"active":workspace_id,"workspace_scope":scope,"workspaces":catalog.list()})
        if method=="GET" and path=="/api/providers":
            authenticated=bool(owner_session or member)
            p=provider_status(include_key_mask=authenticated)
            with catalog.root.tx(False) as cx:
                default=account_public_settings(cx,include_key_mask=authenticated)
            names={"text":"text","tts":"narration","video":"video"}
            return respond("200 OK",{
                "workspace_id":workspace_id,"workspace_scope":scope,
                "key":{"configured":p["configured"],"editable":bool(p["encryption_available"] and (owner_session or member)),
                       "source":{"workspace":"stored","account":"account","legacy":"environment","missing":"missing"}[p["source"]],
                       "policy":p["key_policy"],"masked":p.get("masked_key")},
                "account_key":{"configured":default["configured"],"ready":default["ready"],
                               "editable":bool(authenticated and default["encryption_available"]),
                               "masked":default.get("masked_key")},
                "models":{k:p["models"][v] for k,v in names.items()},
                "options":{k:[{"id":id_,"label":id_} for id_ in p["options"][v]] for k,v in names.items()}})
        if method=="GET" and path=="/api/publishing":
            return respond("200 OK",{"mode":"export","workspace_id":workspace_id,"workspace_scope":scope})
        submission = re.fullmatch(rf"/api/submissions/({RUN})",path)
        if method=="GET" and submission:
            with store.tx(False) as cx:
                row = cx.execute("SELECT run_id FROM submissions WHERE request_id=?",
                                 (submission.group(1),)).fetchone()
            return respond("200 OK",{"id":row["run_id"] if row else None})
        if method=="GET" and path=="/api/library":
            try:
                options=parse_qs(e.get("QUERY_STRING",""),max_num_fields=1,keep_blank_values=True)
                before=options.get("before",[None])[0]
                if before is not None and not re.fullmatch(RUN,before):
                    raise ValueError()
            except ValueError:
                return respond("400 Bad Request",{"error":"Invalid library page. Reload the Library to start again."})
            page=store.library_page(before)
            if page is None:
                return respond("404 Not Found",{"error":"This library page is no longer available. Reload to start again."})
            runs,next_before=page
            return respond("200 OK",{"runs":runs,"next_before":next_before,
                                     "workspace_id":workspace_id,"workspace_scope":scope})
        if method in ("GET","HEAD") and path in ASSETS:
            file,kind = ASSETS[path]
            return respond("200 OK",(WEB/file).read_bytes(),kind+"; charset=utf-8")
        if method=="GET" and path=="/api/runs":
            provider=provider_status()
            show_suggest=topic_suggestions_enabled()
            can_suggest=bool(show_suggest and provider["ready"] and store.workspace()["brief"].strip())
            return respond("200 OK",{"runs":store.list(),"voices":VOICES,"live":workspace_live(),"workspace_id":workspace_id,
                                     "workspace_scope":scope,"account_connected":bool(owner_session or member),
                                     "key_configured":provider["configured"],"onboarding_required":needs_setup,
                                     "generation_available":paid_workspace(),
                                     "topic_suggestions_enabled":show_suggest,"topic_suggestions":can_suggest})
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
                auth_paths=("/auth/youtube/start","/api/youtube/disconnect","/api/youtube/check","/api/auth/sign-out","/api/auth/sign-out-others")
                if public and e.get("HTTP_ORIGIN")!=self.accounts.origin:
                    return respond("403 Forbidden",{"error":"Use this studio’s controls."})
                if public or path not in auth_paths:
                    workspace_mutation()
                if needs_setup and path not in ("/api/settings","/api/auth/sign-out","/api/auth/sign-out-others"):
                    raise Conflict("Finish setting up your workspace first.")
                if path=="/api/topic-suggestion":
                    if not topic_suggestions_enabled():
                        return respond("403 Forbidden",{"error":"AI topic suggestions aren’t enabled for this studio."})
                    if data != {"confirmed":True} or data.get("confirmed") is not True:
                        raise ValueError("Confirm the Gemini text request before asking for a suggestion.")
                    try:
                        rate_scope=("account/"+(member or "legacy")) if public else workspace_id
                        result = suggestions.draft(self.store,store,rate_scope,
                                                   allow_legacy=allow_legacy,inherited_key=inherited_key(),account=catalog.root)
                    except suggestions.SuggestionLimited as err:
                        return respond("429 Too Many Requests",{"error":str(err)})
                    except suggestions.SuggestionUnavailable as err:
                        return respond("503 Service Unavailable",{"error":str(err)})
                    return respond("200 OK",{"suggestion":result,"workspace_id":workspace_id,"workspace_scope":scope})
                if path in ("/api/workspaces","/api/workspaces/switch"):
                    if path=="/api/workspaces":
                        chosen=catalog.create(data.get("name"))
                    else:
                        chosen=data.get("id")
                    catalog.store(chosen)
                    value={"active":chosen}
                    if path=="/api/workspaces":
                        value["id"]=chosen
                    setting=catalog.cookie(chosen,secure=bool(self.accounts.origin))
                    return respond("200 OK",value,more=[("Set-Cookie",setting)])
                if path=="/api/providers/account-key":
                    if not (owner_session or member):
                        return respond("403 Forbidden",{"error":"Sign in to change your account Gemini key."})
                    with catalog.root.tx() as cx:
                        save_account_key(cx,data)
                    return respond("200 OK",{"ok":True})
                if path in ("/api/providers","/api/providers/key"):
                    if not (owner_session or member):
                        return respond("403 Forbidden",{"error":"Sign in to change Gemini credentials or models."})
                    default=inherited_key()
                    with store.tx() as cx:
                        settings=public_settings(cx,allow_legacy=allow_legacy,inherited_key=default)
                        if path=="/api/providers":
                            change={"enabled":settings["enabled"],"models":{
                                "text":data.get("text"),"narration":data.get("tts"),"video":data.get("video")}}
                        elif data == {"inherit":True} and data["inherit"] is True:
                            change={"enabled":True,"inherit":True}
                        elif data.get("remove") is True:
                            change={"enabled":False,"remove":True}
                        else:
                            if not isinstance(data.get("key"),str) or not data["key"].strip():
                                raise ValueError("Enter a Gemini API key to save it.")
                            change={"enabled":True,"key":data["key"]}
                        save_settings(cx,change,inherited_key=default)
                    return respond("200 OK",{"ok":True})
                if path=="/api/publishing" or re.fullmatch(rf"/api/publishing/({RUN})/cancel",path):
                    return respond("410 Gone",{"error":"Publishing rehearsals are retired. Export the finished Short from Library."})
                if path=="/api/settings":
                    if member and (not isinstance(data.get("brief"),str) or not data["brief"].strip()):
                        raise ValueError("Enter a channel brief for your workspace.")
                    store.save_workspace(data)
                    return respond("200 OK",{"workspace":store.workspace()})
                if path in ("/auth/youtube/start","/api/youtube/disconnect","/api/youtube/check","/api/auth/sign-out","/api/auth/sign-out-others"):
                    if not self.accounts.origin or e.get("HTTP_ORIGIN")!=self.accounts.origin:
                        return respond("403 Forbidden",{"error":"Use this studio’s account controls."})
                if path=="/auth/youtube/start":
                    if self.accounts.youtube_enabled and data.get("consent")!=YOUTUBE_TERMS_VERSION:
                        raise OAuthError(400,"Review and accept the YouTube terms and privacy notice in Settings before connecting.")
                    url,state_cookie=youtube().begin(YOUTUBE,cookie)
                    return respond("200 OK",{"url":url},more=[("Set-Cookie",state_cookie)])
                if path=="/api/auth/sign-out-others":
                    return respond("200 OK",{"revoked":(self.accounts.member_logout_other_sessions(cookie)
                                                       if member else self.accounts.logout_other_sessions(cookie))})
                if path=="/api/auth/sign-out":
                    expiry=self.accounts.logout(cookie)
                    return respond("200 OK",{"ok":True},more=[("Set-Cookie",expiry)])
                if path=="/api/youtube/check":
                    return respond("200 OK",youtube().check_youtube(cookie))
                if path=="/api/youtube/disconnect":
                    youtube().disconnect_youtube(cookie)
                    return respond("200 OK",{"ok":True})
                if path=="/api/runs":
                    mode = data.get("mode")
                    if mode!="live":
                        raise Conflict("Only live Gemini generation is available.")
                    if data.get("confirmed") is not True:
                        raise Conflict("Live mode requires explicit authorization.")
                    if not data.get("request_id"):
                        raise ValueError("Missing submission identifier.")
                    with member_admission(request_id=data["request_id"],new_run=True):
                        rid = store.create(data.get("topic"),data.get("voice"),mode,data.get("cap"),data["request_id"],
                                           pin_provider=True,account=catalog.root,allow_legacy_key=allow_legacy,
                                           allow_new=workspace_live())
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
                        if run and run["mode"]!="live":
                            raise Conflict("This older demo can’t be resumed. Its finished exports are still available.")
                        if run and not paid_workspace():
                            raise Conflict("Live generation is paused. The previous error and saved provider requests have been preserved.")
                        with member_admission():
                            store.resume(rid)
                        return respond("200 OK",{"ok":True})
                    if action=="replace":
                        run=store.view(rid)
                        if run and run["mode"]!="live":
                            raise Conflict("Only live Shorts can replace a failed step.")
                        if data.get("confirmed") is not True or not paid_workspace():
                            raise Conflict("Replacement requires live credentials and explicit confirmation.")
                        with member_admission():
                            store.replace_rejected(rid,data.get("ceiling"),kind=data.get("kind"))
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
    public=os.getenv("CUTLINE_PUBLIC_SIGNUP")=="1"
    if not public and (options.host not in ("127.0.0.1","::1","localhost") or Live().deployment_enabled) and (not password or len(password)<24):
        p.error("Set CUTLINE_OWNER_PASSWORD (24+ characters) before binding publicly or enabling paid providers.")
    require_existing=os.getenv("CUTLINE_REQUIRE_EXISTING_DATA")=="1"
    try:
        db = Store(options.data,require_existing=require_existing)
    except (Conflict, sqlite3.Error, OSError):
        p.error("The existing studio database is unavailable. Restore its data before starting.")
    stop = threading.Event()
    studio = Studio(db,password)
    # Validate the configured bind mount at startup even if the host currently
    # holds it exclusively during replacement. Never fall back to unlocked mode.
    with admission_lock(studio.release_lock):
        pass
    if public and (not studio.accounts.login_enabled or not studio.accounts.storage_ready):
        p.error("Public signup requires HTTPS, Google OIDC, a pinned owner subject and the storage encryption key.")
    if public:
        try:
            with db.tx() as cx:
                preserve_original_account_key(cx)
        except ProviderSettingsError:
            logging.warning("The original account must save a Gemini key in Settings.")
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
                        with admission_lock(studio.release_lock) as admitted:
                            if admitted:
                                for member,workspace,child in studio.tenants.worklist(studio.accounts.members(),skip_unavailable=True):
                                    id_=(member,workspace)
                                    if id_ not in workers:
                                        with child.tx() as cx:
                                            cx.execute("UPDATE runs SET state='queued' WHERE state='running'")
                                        workers[id_]=Engine(child,allow_live=studio.live.deployment_enabled)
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
                    studio.maintain_google_accounts(stop)
                except Exception as error:
                    logging.warning("Google account maintenance failed (%s)",type(error).__name__)
                stop.wait(60)
        threading.Thread(target=prune_accounts,daemon=True).start()
        print(f"ReelFurnace listening on {options.host}:{options.port}",flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            stop.set()


if __name__=="__main__":
    main()



