import argparse
import base64
from contextlib import contextmanager
import hmac
import html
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
from .admission import AdmissionError, AuthorityUnavailable
from .v3 import integration as v3_integration
from .v3.api import APIError, Artifact, read_wsgi_json as read_v3_request
from . import actions
from .worker_supervisor import Supervisor
from .frontend_assets import InspectorBuild, BuildUnavailable, PREFIX as INSPECTOR_ASSETS, known_path_shape

WEB = Path(__file__).resolve().parent.parent / "web"
RUN = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
PAGES = {"/":"home.html","/create":"index.html","/runs":"runs.html","/library":"library.html","/settings":"settings.html","/publishing":"publishing.html","/reviews":"review.html","/director":"director.html"}
ASSETS = {"/controls.css":("controls.css","text/css"),"/controls.js":("controls.js","text/javascript"),"/edit-bay.css":("edit-bay.css","text/css"),"/shell.css":("shell.css","text/css"),"/shell.js":("shell.js","text/javascript"),
          "/auth.css":("auth.css","text/css"),"/studio.css":("studio.css","text/css"),
          "/onboarding.js":("onboarding.js","text/javascript"),
          "/studio.js":("studio.js","text/javascript"),
          "/review.js":("review.js","text/javascript"),"/review.css":("review.css","text/css"),
          "/director.js":("director.js","text/javascript"),"/director.css":("director.css","text/css"),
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
        self.supervisor = None
        self.release_lock = os.getenv("CUTLINE_ADMISSION_LOCK") or None
        self.accounts = GoogleAccounts(store)
        self.workspaces = Workspaces(store)
        self.tenants = Tenants(store,self.workspaces,members=self.accounts.members,hosted=self.accounts.public_signup)
        v3_integration.install(self)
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
            or path.startswith("/api/v3/")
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
        from . import saved_contract
        def respond(status,payload,content="application/json",more=(),*,private=False):
            if content=="application/json":
                payload = json.dumps(payload).encode()
            start(status,[("Content-Type",content),("Content-Length",str(len(payload) if isinstance(payload,bytes) else payload.size)),
                          ("Cache-Control","private, no-store" if private else "no-store"),("X-Content-Type-Options","nosniff"),("Referrer-Policy","no-referrer"),
                          ("Content-Security-Policy","default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'"),
                          *more])
            if e["REQUEST_METHOD"]=="HEAD":
                return []
            return [payload] if isinstance(payload,bytes) else payload

        method,path = e["REQUEST_METHOD"],e["PATH_INFO"]
        review_page = path == "/reviews" or bool(re.fullmatch(rf"/reviews/{RUN}", path))
        director_page = path == "/director" or bool(re.fullmatch(r"/director/director_job_[a-f0-9]{32}", path))
        inspector_page = path == "/plan-inspector" or bool(re.fullmatch(r"/plan-inspector/director_job_[a-f0-9]{32}", path))
        inspector_asset = path.startswith(INSPECTOR_ASSETS)
        if path=="/healthz" and method in ("HEAD","GET"):
            with self.store.tx(False) as cx:
                cx.execute("SELECT 1 FROM runs LIMIT 1").fetchone()
            if self.worker is not None and not self.worker.is_alive():
                return respond("503 Service Unavailable",{"status":"worker unavailable"})
            return respond("200 OK",{"status":"ok",**({"worker":"degraded" if self.supervisor.faults else "ready",
                                     "deferred_workspaces":len(self.supervisor.faults)} if self.supervisor else {})})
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
        def verify_read_scope(scope, review_scope):
            # Pins compare with the authenticated, cookie-selected workspace.
            # They never select a workspace or grant access.
            try:
                query = parse_qs(e.get("QUERY_STRING", ""), max_num_fields=5, keep_blank_values=True)
            except ValueError:
                raise APIError(400, "REQUEST_FIELDS", "Use a bounded saved-video link.") from None
            supplied = query.get("workspace_scope")
            header = e.get("HTTP_X_CUTLINE_WORKSPACE")
            if ((header is not None and header != scope)
                    or (supplied is not None and supplied != [scope])
                    or (e.get("HTTP_X_CUTLINE_REVIEW_SCOPE") not in (None, review_scope))
                    or (query.get("review_scope") not in (None, [review_scope]))):
                raise APIError(409, "WORKSPACE_CHANGED", "The active account or workspace changed. Return to the review list before continuing.")
            return query

        if path == "/review-storyboard.js":
            if (method not in ("GET", "HEAD") or not owner_session or public or self.live.deployment_enabled
                    or not getattr(self, "v3_compiled_storyboard_enabled", False)):
                return respond("404 Not Found", {"error": "Not found."}, private=True)
            try:
                if self.workspaces.active(cookie) != DEFAULT:
                    return respond("404 Not Found", {"error": "Not found."}, private=True)
                raw = (WEB / "review-storyboard.js").read_bytes()
            except (Conflict, sqlite3.Error, OSError):
                return respond("503 Service Unavailable", {"error": "Saved storyboard display is unavailable."}, private=True)
            return respond("200 OK", raw, "text/javascript; charset=utf-8", private=True)

        def library_selection_enabled():
            return (os.getenv("CUTLINE_V3_LIBRARY_EXPORT_SELECTION") == "1" and not public
                    and not self.live.deployment_enabled and getattr(self, "v3_review_ui_enabled", False))

        def library_inventory_enabled():
            return library_selection_enabled() and os.getenv("CUTLINE_V3_LIBRARY_V3_INVENTORY") == "1"

        if path == "/api/v3/library-inventory":
            if not library_inventory_enabled() or not owner_session or member is not None:
                return respond("404 Not Found", {"error": "Saved V3 Library is unavailable."}, private=True)
            if method not in ("GET", "HEAD"):
                return respond("405 Method Not Allowed", {"error": "Use GET or HEAD for saved runs."},
                               more=[("Allow", "GET, HEAD")], private=True)
            from .v3.execution import TrustedScope
            from .v3.library_inventory import read_library_inventory

            try:
                workspace = self.workspaces.active(cookie)
                if workspace != DEFAULT:
                    return respond("404 Not Found", {"error": "Saved V3 Library is unavailable."}, private=True)
                if verify_read_scope(workspace, "owner/" + workspace):
                    raise APIError(400, "REQUEST_FIELDS", "Use the Library controls to browse saved runs.")
                value = read_library_inventory(self.store, TrustedScope("owner", workspace),
                                               cursor=e.get("HTTP_X_CUTLINE_LIBRARY_CURSOR"))
                return respond("200 OK", value, more=[("X-Cutline-Workspace", workspace),
                    ("X-Cutline-Review-Scope", "owner/" + workspace)], private=True)
            except APIError as error:
                status = HTTPStatus(error.status)
                return respond(f"{status.value} {status.phrase}", error.public(), private=True)
            except (Conflict, OSError, sqlite3.Error):
                return respond("409 Conflict", {"error": "Saved workspace data is unavailable."}, private=True)

        library_review = re.fullmatch(rf"/library/review/({RUN})", path)
        if library_review or path == "/library-selection.js":
            if (not library_selection_enabled() or not owner_session or member is not None
                    or method not in ("GET", "HEAD")):
                return respond("404 Not Found", {"error": "Saved export selection is unavailable."}, private=True)
            try:
                if self.workspaces.active(cookie) != DEFAULT:
                    return respond("404 Not Found", {"error": "Saved export selection is unavailable."}, private=True)
                if library_review:
                    raw = (WEB / "library-review.html").read_bytes().replace(
                        b"<!-- library-selection-run -->", library_review.group(1).encode("ascii"))
                    return respond("200 OK", raw, "text/html; charset=utf-8",
                                   [("Referrer-Policy", "no-referrer")], private=True)
                raw = (WEB / "library-selection.js").read_bytes()
                return respond("200 OK", raw, "text/javascript; charset=utf-8", private=True)
            except (Conflict, sqlite3.Error, OSError):
                return respond("503 Service Unavailable", {"error": "Saved workspace data is unavailable."}, private=True)

        if path.startswith("/api/v3/runs/") and "/library-export-media/" in path:
            from .v3.library_export_media import (SUFFIX, VerifiedWindow, asset_for, byte_window,
                                                  filename_for, render_poster)
            from .v3.execution import TrustedScope

            media = re.fullmatch(rf"/api/v3/runs/({RUN})/library-export-media" + SUFFIX, path)
            if (not media or not library_selection_enabled() or not owner_session or member is not None
                    or os.getenv("CUTLINE_V3_LIBRARY_EXPORT_PLAYBACK") != "1"):
                return respond("404 Not Found", {"error": "Saved export is unavailable."}, private=True)
            if method not in ("GET", "HEAD"):
                return respond("405 Method Not Allowed", {"error": "Use GET or HEAD for saved media."},
                               more=[("Allow", "GET, HEAD")], private=True)
            try:
                workspace = self.workspaces.active(cookie)
                if workspace != DEFAULT:
                    return respond("404 Not Found", {"error": "Saved export is unavailable."}, private=True)
                if verify_read_scope(workspace, "owner/" + workspace):
                    raise APIError(400, "LIBRARY_EXPORT_SELECTION_INVALID", "Use the exact saved media link.")
                run, *revisions, action = media.groups()
                asset, source = asset_for(self.store, TrustedScope("owner", workspace), run, tuple(revisions), action)
                if action == "poster":
                    return respond("200 OK", render_poster(asset, source), "image/png",
                                   [("X-Cutline-Workspace", workspace),
                                    ("X-Cutline-Review-Scope", "owner/" + workspace)], private=True)
                etag = '"' + asset.sha256 + '"'
                supplied = e.get("HTTP_RANGE") if e.get("HTTP_IF_RANGE") in (None, etag) else None
                total = asset.size_bytes
                window = byte_window(total, supplied)
                if window is None:
                    return respond("416 Range Not Satisfiable", {"error": "Invalid byte range."},
                                   more=[("Content-Range", f"bytes */{total}")], private=True)
                begin, end = window
                video = action.endswith("video")
                kind = "video/mp4" if video else "text/vtt; charset=utf-8"
                name = filename_for(run, asset.revision_id, "video" if video else "captions")
                disposition = "attachment" if action.startswith("download-") else "inline"
                headers = [("Accept-Ranges", "bytes"), ("ETag", etag),
                           ("X-Cutline-Workspace", workspace), ("X-Cutline-Review-Scope", "owner/" + workspace),
                           ("Content-Disposition", f'{disposition}; filename="{name}"')]
                if supplied:
                    headers.append(("Content-Range", f"bytes {begin}-{end}/{total}"))
                payload = FilePart(source, begin, end) if method == "HEAD" else VerifiedWindow(asset, source, begin, end)
                try:
                    return respond("206 Partial Content" if supplied else "200 OK", payload, kind, headers, private=True)
                except BaseException:
                    if isinstance(payload, VerifiedWindow):
                        payload.close()
                    raise
            except APIError as error:
                status = HTTPStatus(error.status)
                return respond(f"{status.value} {status.phrase}", error.public(), private=True)
            except (Conflict, OSError, sqlite3.Error):
                return respond("409 Conflict", {"error": "The selected saved media is unavailable."}, private=True)

        library_selection = re.fullmatch(rf"/api/v3/runs/({RUN})/library-export-selection", path)
        if library_selection:
            # Request headers compare with, but cannot select, an authenticated
            # workspace. This flag is process configuration, not a request flag.
            if not library_selection_enabled():
                return respond("404 Not Found", {"error": "Saved export selection is unavailable."}, private=True)
            if not (owner_session or member):
                more = () if not self.credential else [("WWW-Authenticate", 'Basic realm="ReelFurnace", charset="UTF-8"')]
                return respond("401 Unauthorized", {"error": "Sign in before selecting a saved export."}, more=more, private=True)
            if not owner_session or member is not None:
                return respond("404 Not Found", {"error": "Saved export selection is unavailable."}, private=True)
            if method not in ("GET", "HEAD"):
                return respond("405 Method Not Allowed", {"error": "Use GET or HEAD to check a saved export."},
                               more=[("Allow", "GET, HEAD")], private=True)
            from .v3.execution import TrustedScope
            from .v3.library_export_selection import current_library_export_binding, verify_library_export_selection

            try:
                workspace = self.workspaces.active(cookie)
                review_identity = "owner/" + workspace
                query = verify_read_scope(workspace, review_identity)
                if query or e.get("QUERY_STRING"):
                    raise APIError(400, "LIBRARY_EXPORT_SELECTION_INVALID", "Use an exact saved export selection.")
                if workspace != DEFAULT:
                    return respond("404 Not Found", {"error": "Saved export selection is unavailable."}, private=True)
                # An exact digest is an equality comparison, not admission,
                # creative approval, or authorization for the media path.
                trusted = TrustedScope("owner", workspace)
                run_id = library_selection.group(1)
                inventory_pin = e.get("HTTP_X_CUTLINE_LIBRARY_INVENTORY")
                exact_pin = e.get("HTTP_X_CUTLINE_LIBRARY_SELECTION")
                if inventory_pin is not None:
                    if (not library_inventory_enabled() or exact_pin is not None
                            or not re.fullmatch(r"[a-f0-9]{64}", inventory_pin)):
                        raise APIError(400, "LIBRARY_EXPORT_SELECTION_INVALID", "Use the Library selection controls.")
                    from .v3.library_inventory import selection_pin
                    value = current_library_export_binding(self.store, trusted, run_id)
                    actual = selection_pin(run_id, value["execution_revision_id"], value["artifacts"])
                    if not hmac.compare_digest(actual, inventory_pin):
                        raise APIError(409, "LIBRARY_EXPORT_SELECTION_STALE", "Choose the current saved export in the Library.")
                    value = {**value, "inventory_pin": inventory_pin}
                else:
                    value = verify_library_export_selection(self.store, trusted, run_id, exact_pin)
                if os.getenv("CUTLINE_V3_LIBRARY_EXPORT_PLAYBACK") == "1":
                    from .v3.library_export_media import export_details, urls
                    value = {**value, "media": urls(value), "export": export_details(self.store, trusted, value)}
                return respond("200 OK", value, more=[("X-Cutline-Workspace", workspace),
                    ("X-Cutline-Review-Scope", review_identity)], private=True)
            except APIError as error:
                status = HTTPStatus(error.status)
                return respond(f"{status.value} {status.phrase}", error.public(), private=True)
            except (Conflict, sqlite3.Error, OSError):
                return respond("503 Service Unavailable", {"error": "Saved workspace data is unavailable."}, private=True)

        storyboard = re.fullmatch(rf"/api/v3/runs/({RUN})/compiled-storyboard", path)
        if storyboard:
            from .v3.compiled_storyboard import read_compiled_storyboard, unavailable
            if not (owner_session or member):
                more = () if public or not self.credential else [("WWW-Authenticate", 'Basic realm="ReelFurnace", charset="UTF-8"')]
                return respond("401 Unauthorized", {"error": "Sign in before reviewing a saved video."}, more=more, private=True)
            try:
                if (not owner_session or member is not None or public or self.live.deployment_enabled
                        or not getattr(self, "v3_compiled_storyboard_enabled", False)):
                    raise unavailable()
                if method not in ("GET", "HEAD"):
                    return respond("405 Method Not Allowed", {"error": "Use GET or HEAD for saved storyboard timing."},
                                   more=[("Allow", "GET, HEAD")], private=True)
                # Only the initialized owner's catalog resolves the cookie. In
                # particular do not instantiate a member or a cold named Store.
                workspace = self.workspaces.active(cookie)
                review_identity = "owner/" + workspace
                query = verify_read_scope(workspace, review_identity)
                if set(query) - {"workspace_scope", "review_scope"}:
                    raise APIError(400, "REQUEST_FIELDS", "Use a scoped saved-video link without additional fields.")
                if workspace != DEFAULT:
                    raise unavailable()
                value = read_compiled_storyboard(self.store, storyboard.group(1))
                return respond("200 OK", value, more=[("X-Cutline-Workspace", workspace),
                    ("X-Cutline-Review-Scope", review_identity)], private=True)
            except APIError as error:
                status = HTTPStatus(error.status)
                return respond(f"{status.value} {status.phrase}", error.public(), private=True)
            except (Conflict, sqlite3.Error, OSError):
                return respond("503 Service Unavailable", {"error": "Saved workspace data is unavailable."}, private=True)

        if not (owner_session or member) and (public or self.credential or self.accounts.login_enabled or self.live.deployment_enabled):
            if public and method in ("GET","HEAD") and (path in PAGES or path=="/onboarding"
                                                       or re.fullmatch(rf"/runs/({RUN})",path) or review_page or director_page or inspector_page):
                return redirect("/sign-in")
            more=() if public else [("WWW-Authenticate",'Basic realm="ReelFurnace", charset="UTF-8"')]
            return respond("401 Unauthorized",{"error":"Sign in at /sign-in."},more=more)
        is_v3 = path.startswith("/api/v3/")
        if (is_v3 or review_page or director_page or inspector_page or inspector_asset) and not (owner_session or member):
            return respond("401 Unauthorized",{"error":"Sign in before using V3 generation."})
        try:
            catalog=self.tenants.workspaces(member)
            workspace_id=catalog.active(cookie)
            store=catalog.store(workspace_id)
        except (Conflict, sqlite3.Error, OSError):
            return respond("503 Service Unavailable",{"error":"Saved workspace data is unavailable. No new provider request was started."})
        scope=f"{member or 'owner'}/{workspace_id}" if public else workspace_id
        review_scope=f"{member or 'owner'}/{workspace_id}"
        needs_setup=bool(member and self.tenants.needs_onboarding(catalog))
        google_signed_in=bool(google_session or member)
        def receipt_view():
            if not (google_session or member):
                return None
            # Use the same verified root browser session as the existing
            # session-bound YouTube reads; this performs no provider request.
            from hashlib import sha256
            session = self.accounts.youtube_session_hash(cookie, self.accounts._now(), member=member)
            if session is None:
                return None
            # Equality only; neither the cookie nor the private stored hash
            # is exposed and this value is never accepted as authentication.
            return sha256(("cutline-create-receipt-view-v1\0" + scope + "\0" + session).encode()).hexdigest()

        def receipt_view_headers():
            requested = e.get("HTTP_X_CUTLINE_CREATE_RECEIPT")
            if requested is None:
                return ()
            current_view = receipt_view()
            if (not isinstance(requested, str) or not re.fullmatch(r"[0-9a-f]{64}", requested)
                    or current_view is None or not hmac.compare_digest(requested, current_view)):
                raise Conflict("This tab's sign-in changed or cannot be confirmed. Reload Create to check the saved request.")
            return (("X-Cutline-Create-Receipt", current_view),)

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
        def member_admission(*,request_id=None,new_run=False,run_id=None):
            return self.tenants.admit(member,self.accounts.members,store,request_id=request_id,new_run=new_run,hosted=public,run_id=run_id)

        if is_v3 and method in ("GET", "HEAD"):
            try:
                verify_read_scope(scope, review_scope)
                value = v3_integration.api_for(self, member, workspace_id, store).get(path)
                if not isinstance(value, Artifact):
                    return respond("200 OK", value, more=[("X-Cutline-Workspace", scope),
                                   ("X-Cutline-Review-Scope", review_scope)], private=True)
                total = value.size_bytes
                begin, end = 0, total - 1
                etag = '"' + value.sha256 + '"'
                supplied = e.get("HTTP_RANGE")
                if e.get("HTTP_IF_RANGE") not in (None, etag):
                    supplied = None
                headers = [("Accept-Ranges", "bytes"), ("ETag", etag),
                           ("X-Cutline-Workspace", scope),
                           ("X-Cutline-Review-Scope", review_scope),
                           ("Content-Disposition", 'attachment; filename="' + value.filename + '"')]
                if supplied:
                    interval = re.fullmatch(r"bytes=(\d{0,16})-(\d{0,16})", supplied)
                    if interval and any(interval.groups()):
                        lo, hi = interval.groups()
                        if lo:
                            begin, end = int(lo), min(int(hi), end) if hi else end
                        elif int(hi) > 0:
                            begin = max(0, total - int(hi))
                        else:
                            begin = total
                    if not interval or not any(interval.groups()) or not 0 <= begin <= end < total:
                        return respond("416 Range Not Satisfiable", {"error": "Invalid byte range."},
                                       more=[("Content-Range", f"bytes */{total}")])
                    headers.append(("Content-Range", f"bytes {begin}-{end}/{total}"))
                kind = value.content_type
                if kind == "application/json":
                    kind += "; charset=utf-8"
                return respond("206 Partial Content" if supplied else "200 OK",
                               FilePart(value.path, begin, end), kind, headers, private=True)
            except APIError as error:
                status = HTTPStatus(error.status)
                return respond(f"{status.value} {status.phrase}", error.public())
            except Conflict:
                return respond("409 Conflict", {"error": "Saved V3 evidence is unavailable or incompatible."})
            except (OSError, sqlite3.Error):
                return respond("503 Service Unavailable", {"error": "Saved V3 data is unavailable."})

        if method in ("GET","HEAD"):
            if path=="/onboarding" and member:
                if not needs_setup:
                    return redirect("/create")
                return respond("200 OK",(WEB/"onboarding.html").read_bytes(),"text/html; charset=utf-8")
            if needs_setup and (path in PAGES or re.fullmatch(rf"/runs/({RUN})",path) or review_page or director_page or inspector_page):
                return redirect("/onboarding")

        if method in ("GET","HEAD"):
            if inspector_page or inspector_asset:
                if not self.v3_director_journal_enabled:
                    return respond("404 Not Found", {"error": "Offline plan inspection is not enabled."}, private=True)
                if inspector_asset and not known_path_shape(path):
                    return respond("404 Not Found", {"error": "Inspector asset not found."}, private=True)
                try:
                    if inspector_page:
                        query = verify_read_scope(scope, review_scope)
                        if set(query) - {"workspace_scope", "review_scope"}:
                            raise APIError(400, "REQUEST_FIELDS", "Use a saved inspector link.")
                    build = InspectorBuild.open(WEB / "plan-inspector-build")
                    if inspector_asset:
                        asset = build.asset(path)
                        if asset is None:
                            return respond("404 Not Found", {"error": "Inspector asset not found."}, private=True)
                        return respond("200 OK", asset[0], asset[1], private=True)
                    context = {"scope": scope, "account": member or "owner", "workspace": workspace_id,
                               "job": path.removeprefix("/plan-inspector/") if path != "/plan-inspector" else ""}
                    tags = "".join('<meta name="inspector-' + key + '" content="' + html.escape(value, quote=True) + '">'
                                   for key, value in context.items())
                    page = (WEB / "plan-inspector.html").read_text().replace("<!-- inspector-context -->", tags)
                    page = page.replace("<!-- inspector-workspace -->", html.escape(store.workspace()["name"]))
                    page = page.replace("<!-- inspector-build -->", build.tags())
                    return respond("200 OK", page.encode(), "text/html; charset=utf-8", private=True)
                except APIError as error:
                    return respond(f"{error.status} {HTTPStatus(error.status).phrase}", error.public(), private=True)
                except (BuildUnavailable, OSError):
                    return respond("503 Service Unavailable", {"error": "The read-only inspector build is unavailable. Original plan review remains available."}, private=True)
            if director_page:
                if not self.v3_director_journal_enabled:
                    return respond("404 Not Found", {"error": "Offline plan review is not enabled."}, private=True)
                try:
                    query = verify_read_scope(scope, review_scope)
                except APIError as error:
                    return respond(f"{error.status} {HTTPStatus(error.status).phrase}", error.public(), private=True)
                selected = query.get("plan", [""])
                if len(selected) != 1 or (selected[0] and not re.fullmatch(r"director_plan_[a-f0-9]{32}", selected[0])):
                    return respond("400 Bad Request", {"error": "Use a saved plan-review link."}, private=True)
                context = {"scope": scope, "account": member or "owner", "workspace": workspace_id,
                           "job": path.removeprefix("/director/") if path != "/director" else "", "plan": selected[0]}
                tags = "".join('<meta name="director-' + key + '" content="' + html.escape(value, quote=True) + '">'
                               for key, value in context.items())
                page = (WEB / "director.html").read_text().replace("<!-- director-context -->", tags)
                page = page.replace("<!-- director-workspace -->", html.escape(store.workspace()["name"]))
                return respond("200 OK", page.encode(), "text/html; charset=utf-8", private=True)
            if review_page:
                if not self.v3_review_ui_enabled:
                    return respond("404 Not Found", {"error": "Video review is not enabled."})
                try:
                    query = verify_read_scope(scope, review_scope)
                except APIError as error:
                    return respond(f"{error.status} {HTTPStatus(error.status).phrase}", error.public(), private=True)
                selected = query.get("session", [""])
                if len(selected) != 1 or (selected[0] and not re.fullmatch(r"review_session_[a-f0-9]{32}", selected[0])):
                    return respond("400 Bad Request", {"error": "Use a saved review-session link."}, private=True)
                context = {"scope": scope, "account": member or "owner", "workspace": workspace_id,
                           "run": path.removeprefix("/reviews/") if path != "/reviews" else "", "session": selected[0]}
                tags = "".join('<meta name="review-' + key + '" content="' + html.escape(value, quote=True) + '">'
                               for key, value in context.items())
                page = (WEB / "review.html").read_text().replace("<!-- review-context -->", tags)
                if (getattr(self, "v3_compiled_storyboard_enabled", False) and owner_session
                        and not member and not public and not self.live.deployment_enabled and workspace_id == DEFAULT):
                    page = page.replace("<!-- compiled-storyboard-script -->",
                                        '<script defer src="/review-storyboard.js"></script>')
                page = page.replace("<!-- review-workspace -->", html.escape(store.workspace()["name"]))
                return respond("200 OK", page.encode(), "text/html; charset=utf-8", private=True)
            page=PAGES.get(path)
            if re.fullmatch(rf"/runs/{RUN}",path):
                page="run.html"
            if page:
                raw = (WEB/page).read_bytes()
                if self.v3_review_ui_enabled:
                    raw = raw.replace(b"<!-- v3-review-link -->", b'<a class="link-button secondary" href="/reviews">Review saved videos</a>')
                if self.v3_director_journal_enabled:
                    raw = raw.replace(b"<!-- v3-director-link -->", b'<a class="link-button secondary" href="/director">Review an imported plan</a>')
                private_library = (page == "library.html" and library_selection_enabled()
                                   and owner_session and member is None and workspace_id == DEFAULT)
                if private_library and library_inventory_enabled():
                    raw = raw.replace(b"<!-- library-v3-selection -->",
                        b'<section class="panel" aria-labelledby="library-v3-title" id="library-v3-inventory">'
                        b'<h2 id="library-v3-title">Saved V3 runs</h2><p id="library-v3-status" role="status"></p>'
                        b'<ul id="library-v3-rows"></ul><button type="button" id="library-v3-next" hidden>Next page</button>'
                        b'<button type="button" id="library-v3-restart" hidden>Start again</button></section>'
                        b'<script defer src="/library-selection.js"></script>')
                elif private_library:
                    from .v3.execution import TrustedScope
                    from .v3.library_export_selection import recent_library_export_binding

                    try:
                        selection = recent_library_export_binding(store, TrustedScope("owner", DEFAULT))
                    except APIError:
                        selection = None
                    if selection is not None:
                        run = html.escape(selection["run_id"], quote=True)
                        digest = html.escape(selection["selection_digest"], quote=True)
                        card = ('<section class="panel" aria-labelledby="library-v3-title">'
                                '<h2 id="library-v3-title">Saved V3 export</h2>'
                                '<p>Check the exact verified revision before opening a review.</p>'
                                '<button type="button" id="library-selection-open" '
                                f'data-run="{run}" data-selection="{digest}" disabled>Check saved export</button>'
                                '<p id="library-selection-status" role="status"></p></section>'
                                '<script defer src="/library-selection.js"></script>')
                        raw = raw.replace(b"<!-- library-v3-selection -->", card.encode())
                if page == "library.html":
                    raw = raw.replace(b"<!-- library-v3-selection -->", b"")
                signed_create = page == "index.html" and bool(google_session or member)
                if signed_create:
                    try:
                        view = receipt_view() or "unavailable"
                    except (sqlite3.Error, OSError):
                        view = "unavailable"
                    raw = raw.replace(b"<!-- create-receipt-view -->",
                                      ('<meta name="create-receipt-view" content="' + view + '">').encode())
                return respond("200 OK",raw,"text/html; charset=utf-8",private=signed_create or private_library)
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
            try:
                headers = receipt_view_headers()
            except Conflict as error:
                return respond("409 Conflict",{"error":str(error)},private=True)
            except (sqlite3.Error,OSError):
                return respond("503 Service Unavailable",{"error":"The current sign-in cannot be verified yet."},private=True)
            return respond("200 OK",{"active":workspace_id,"workspace_scope":scope,"workspaces":catalog.list()},
                           more=headers,private=bool(headers))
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
            try:
                headers = receipt_view_headers()
            except Conflict as error:
                return respond("409 Conflict",{"error":str(error)},private=True)
            except (sqlite3.Error,OSError):
                return respond("503 Service Unavailable",{"error":"The current sign-in cannot be verified yet."},private=True)
            try:
                result=self.tenants.admission.lookup(member,workspace_id,submission.group(1),scope=scope)
                if result["admission"]["status"]=="unknown":
                    with store.tx(False) as cx:
                        row=cx.execute("SELECT run_id FROM submissions WHERE request_id=?",(submission.group(1),)).fetchone()
                    if row:
                        result["id"]=row["run_id"]
                        result["admission"]["status"]="admitted"
                return respond("200 OK",result,more=headers,private=bool(headers))
            except (Conflict,sqlite3.Error,OSError):
                return respond("503 Service Unavailable",{"error":"The submission outcome cannot be checked yet. Keep the same request ID."})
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
                return respond("404 Not Found",{"error":"This library page is no longer available. Reload to start again.",
                                                  "code":"LIBRARY_CURSOR_UNAVAILABLE"})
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
                                     "worker":self.supervisor.workspace_status(member,workspace_id) if self.supervisor else {"status":"not_started"},
                                     "topic_suggestions_enabled":show_suggest,"topic_suggestions":can_suggest})
        match = re.fullmatch(rf"/api/runs/({RUN})(?:/(video|captions|video-captioned|resume|replace|approve))?",path)
        if match and method in ("GET","HEAD"):
            rid,action = match.groups()
            view = store.view(rid)
            if view:
                if not action:
                    try:
                        # The table namespace and immutable run id identify the original legacy contract.
                        view.update(api_version="cutline.api.legacy.v1", action_version=saved_contract.ACTION,
                                    execution_schema=saved_contract.LEGACY, execution_revision_id=rid)
                        view["actions"]=actions.eligibility(store,rid,live_enabled=paid_workspace(),authenticated=bool(owner_session or member))
                        if view["actions"]["replace"].get("quote"):
                            view["replacement"]=view["actions"]["replace"]["quote"]
                    except (Conflict,sqlite3.Error,OSError):
                        blocked=actions.decision(False,"none","RECOVERY_AUTHORITY_UNAVAILABLE","The recovery ledger is unavailable. Restore saved account data before continuing.")
                        view["actions"]={"resume":blocked,"replace":blocked}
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
                if is_v3:
                    data = read_v3_request(e)
                else:
                    size = int(e.get("CONTENT_LENGTH") or 0)
                    if not 1<=size<=5000:
                        raise ValueError("Invalid request size.")
                    raw = e["wsgi.input"].read(size)
                    if len(raw) != size:
                        raise ValueError("The request body is incomplete.")
                    if match and match.group(2) in saved_contract.FIELDS:
                        try:
                            data = saved_contract.decode_action(raw)
                        except (ValueError, UnicodeError, RecursionError):
                            return respond("400 Bad Request",{"error_version":saved_contract.ERROR,"code":"INVALID_SAVED_ACTION",
                                "error":"Use one JSON object with unique fields and finite values for this saved-run action."})
                    else:
                        data = json.loads(raw)
                if type(data) is not dict:
                    raise ValueError("Invalid request.")
                auth_paths=("/auth/youtube/start","/api/youtube/disconnect","/api/youtube/check","/api/auth/sign-out","/api/auth/sign-out-others")
                if public and e.get("HTTP_ORIGIN")!=self.accounts.origin:
                    return respond("403 Forbidden",{"error":"Use this studio’s controls."})
                if is_v3:
                    verify_read_scope(scope, review_scope)
                if public or path not in auth_paths:
                    workspace_mutation()
                if is_v3:
                    if e.get("HTTP_X_CUTLINE_WORKSPACE") != scope:
                        raise Conflict("This tab’s account or workspace changed. Reload, then try again.")
                    expected_origin = self.accounts.origin or (e.get("wsgi.url_scheme", "http") + "://" + e.get("HTTP_HOST", ""))
                    if e.get("HTTP_ORIGIN") and e["HTTP_ORIGIN"] != expected_origin:
                        return respond("403 Forbidden", {"error": "Use this studio’s controls."})
                if needs_setup and path not in ("/api/settings","/api/auth/sign-out","/api/auth/sign-out-others","/api/runs"):
                    raise Conflict("Finish setting up your workspace first.")
                if is_v3:
                    code, value = v3_integration.api_for(self, member, workspace_id, store).post(path, data)
                    status = HTTPStatus(code)
                    return respond(f"{status.value} {status.phrase}", value,
                                   more=[("X-Cutline-Workspace", scope), ("X-Cutline-Review-Scope", review_scope)], private=True)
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
                    def create():
                        if needs_setup:
                            raise Conflict("Finish setting up your workspace first.")
                        if data.get("mode")!="live":
                            raise Conflict("Only live Gemini generation is available.")
                        if data.get("confirmed") is not True:
                            raise Conflict("Live mode requires explicit authorization.")
                        return store.create(data.get("topic"),data.get("voice"),data.get("mode"),data.get("cap"),data["request_id"],
                                           pin_provider=True,account=catalog.root,allow_legacy_key=allow_legacy,
                                           allow_new=workspace_live())
                    outcome=self.tenants.admission.submit(member,workspace_id,store,data,create,hosted=public,scope=scope)
                    return respond("201 Created",outcome)
                if match:
                    rid,action = match.groups()
                    if action in saved_contract.FIELDS:
                        error = saved_contract.validate_versions(data, action)
                        if error:
                            return respond("409 Conflict",error)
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
                        if not run:
                            return respond("404 Not Found",{"error":"This saved run is unavailable in this workspace."})
                        permission=actions.require_action(store,rid,"resume",data,live_enabled=paid_workspace(),authenticated=bool(owner_session or member))
                        with member_admission(run_id=rid) as ticket:
                            store.resume(rid,recovery_only=permission["kind"] in ("poll","local"),
                                         require_pin=permission["kind"]!="local",expected_revision=permission["revision"])
                            ticket.confirm(run_id=rid,active=True)
                        return respond("200 OK",{"ok":True})
                    if action=="replace":
                        run=store.view(rid)
                        if not run:
                            return respond("404 Not Found",{"error":"This saved run is unavailable in this workspace."})
                        if data.get("confirmed") is not True:
                            raise Conflict("Replacement requires explicit confirmation of the current quote.")
                        permission=actions.require_action(store,rid,"replace",data,live_enabled=paid_workspace(),authenticated=bool(owner_session or member))
                        with member_admission(run_id=rid) as ticket:
                            store.replace_rejected(rid,data.get("ceiling"),kind=data.get("kind"),quote_id=permission["revision"],require_pin=True)
                            ticket.confirm(run_id=rid,active=True)
                        return respond("200 OK",{"ok":True})
                    if action=="approve":
                        with store.tx() as cx:
                            count = cx.execute("UPDATE runs SET state='approved',updated=unixepoch() "
                                               "WHERE id=? AND state='review'", (rid,)).rowcount
                            if count!=1:
                                raise Conflict("Only a verified export can be approved.")
                            store.event(cx,rid,"review","Approved by studio owner")
                        return respond("200 OK",{"ok":True})
            except APIError as err:
                status = HTTPStatus(err.status)
                return respond(f"{status.value} {status.phrase}", err.public())
            except AdmissionError as err:
                status=HTTPStatus(err.status)
                return respond(f"{status.value} {status.phrase}",{"error":str(err),**err.outcome})
            except AuthorityUnavailable as err:
                return respond("503 Service Unavailable",{"error":str(err)})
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
                if match and isinstance(data,dict) and "action_version" in data:
                    return respond("409 Conflict",{"error_version":saved_contract.ERROR,"code":"SAVED_ACTION_HELD","error":str(err)})
                return respond("409 Conflict",{"error":str(err)})
            except (sqlite3.Error,OSError):
                return respond("503 Service Unavailable",{"error":"Saved workspace data is unavailable. Keep the existing request ID and check again."})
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
    from .restore_gate import HOLD, restore_held
    if restore_held(options.data):
        p.error(HOLD)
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
        studio.supervisor=Supervisor(studio, engine_factory=v3_integration.worker_factory(studio))
        thread = threading.Thread(target=studio.supervisor.serve,args=(stop,),daemon=True)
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



