"""Native Chrome acceptance for the staging workspace-name fix; no live accounts.

Invoked by the non-root, loopback-only saved-reader Chrome lane. Only the two
workspace write routes are allowed, on a fresh local SQLite account per width.
"""
from contextlib import ExitStack
import json
import os
import ssl
import subprocess
import threading
import time
from unittest.mock import patch
from urllib.error import HTTPError
from uuid import uuid4
from wsgiref.simple_server import WSGIServer, make_server
from socketserver import ThreadingMixIn

from cutline.db import Store
from cutline.google_accounts import SESSION_COOKIE
from cutline.server import Quiet, Studio


def prepare_local_cert(home):
    """Trust only this temporary 127.0.0.1 server in the throwaway Chrome home."""
    cert, key = home/"names.crt", home/"names.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-addext", "basicConstraints=critical,CA:FALSE", "-addext", "extendedKeyUsage=serverAuth",
                    "-keyout", str(key), "-out", str(cert)], check=True, stderr=subprocess.DEVNULL)
    # Chrome uses this existing NSS location on Linux (including M146+).
    db = home/".pki/nssdb"
    db.mkdir(parents=True)
    subprocess.run(["certutil", "-d", "sql:"+str(db), "-N", "--empty-password"], check=True)
    subprocess.run(["certutil", "-d", "sql:"+str(db), "-A", "-n", "cutline-qa-loopback-leaf",
                    "-t", "P,,", "-i", str(cert)], check=True)


def check_library_keyboard_restart(store, command, api, js, origin, library_trace):
    # Use the same fixture IDs and deliberately tied insert order as WSGI paging.
    from test_library_paging_contract import EXCLUDED, NEWEST, TIED, TIED_IDS, LibraryPagingContract
    seed = LibraryPagingContract._seed
    with store.tx() as cx:
        assert cx.execute("SELECT count(*) FROM runs").fetchone()[0] == 0
        for ordinal, run_id in enumerate(TIED_IDS):
            seed(cx, run_id, TIED, "review" if ordinal % 2 == 0 else "approved")
            if ordinal == 19:
                seed(cx, EXCLUDED[0], TIED, "hold")
        seed(cx, EXCLUDED[1], TIED + 2, "running")
    ordered = list(reversed(TIED_IDS))
    marker = ordered[29]
    new_first_page = [NEWEST, *ordered[:29]]
    unavailable = ("before=" + marker, 404, "LIBRARY_CURSOR_UNAVAILABLE")
    first = ("", 200, None)

    def wait(description, predicate):
        end = time.monotonic() + 6
        while time.monotonic() < end:
            if predicate():
                return
            time.sleep(.05)
        raise AssertionError(description)

    def links():
        return js("return [...document.querySelectorAll('#library .library-title')]"
                  ".map(link=>link.getAttribute('href'))")

    def run_links(ids):
        return ["/runs/" + run_id for run_id in ids]

    def press(value):
        command(api + "/actions", {"actions": [{"type": "key", "id": "library-keyboard",
                "actions": [{"type": "keyDown", "value": value}, {"type": "keyUp", "value": value}]}]})

    command(api + "/url", {"url": origin + "/library"})
    wait("stock Library did not show the ordered first tied page",
         lambda: links() == run_links(ordered[:30]))
    assert js("return innerWidth===390 && location.pathname==='/library'")
    assert library_trace == [first]
    seen_document = js("return performance.timeOrigin")
    with store.tx() as cx:
        seed(cx, NEWEST, TIED + 1, "review")
        assert cx.execute("UPDATE runs SET state='hold' WHERE id=? AND state IN ('review','approved')",
                          (marker,)).rowcount == 1

    # Native keyboard navigation only; do not focus or activate either control via JS.
    deadline = time.monotonic() + 6
    for _ in range(100):
        if js("return document.activeElement?.id==='library-more'"):
            break
        if time.monotonic() >= deadline:
            raise AssertionError("Tab did not reach Load older Shorts")
        press("\uE004")
    else:
        raise AssertionError("Tab did not reach Load older Shorts")
    press("\uE006")
    wait("the stale cursor did not expose Start again",
         lambda: js("let a=document.getElementById('library-restart');"
                    "return !!a && !a.hidden && document.activeElement===a"))
    assert js("const a=document.getElementById('library-restart'),r=a.getBoundingClientRect(),s=getComputedStyle(a);"
              "return a.matches(':focus-visible') && a.getAttribute('href')==='/library' && a.innerText==='Start again'"
              " && s.visibility==='visible' && s.outlineStyle!=='none' && parseFloat(s.outlineWidth)>0"
              " && r.width>0 && r.height>0 && r.bottom>0 && r.top<innerHeight"
              " && !document.querySelector('#library a') && document.getElementById('library-more').hidden")
    assert js("const s=document.getElementById('library-page-status');"
              "return s.getAttribute('role')==='status' && s.textContent.includes('This page is no longer available')")
    assert library_trace == [first, unavailable], "the stale cursor must not automatically retry"
    press("\uE006")
    wait("Enter on Start again did not navigate to the fresh ordered Library",
         lambda: js("return location.pathname==='/library' && performance.timeOrigin") != seen_document
                 and links() == run_links(new_first_page))
    assert js("return location.origin") == origin
    assert js("return document.getElementById('library-restart').hidden && "
              "!document.getElementById('library-more').hidden")
    assert library_trace == [first, unavailable, first], "expected one explicit first-page restart"
    with store.tx(False) as cx:
        assert cx.execute("SELECT count(*) FROM budget_records").fetchone()[0] == 0


def check_workspace_names(command, api, cdp, js, home):
    trace = []
    library_trace = None
    accepted_posts = {"/api/settings", "/api/workspaces"}

    def app(environ, start):
        path, verb = environ["PATH_INFO"], environ["REQUEST_METHOD"]
        if verb not in ("GET", "HEAD") and (library_trace is not None or verb != "POST" or path not in accepted_posts):
            trace.append((path, 405))
            start("405 Method Not Allowed", [("Content-Length", "0")])
            return [b""]
        observed = []
        paging = library_trace if verb == "GET" and path == "/api/library" else None
        def result(status, headers):
            if verb == "POST":
                trace.append((path, int(status.split()[0])))
            if paging is not None:
                observed.append(int(status.split()[0]))
            return start(status, headers)
        response = studio(environ, result)
        if paging is not None:
            status, = observed
            code = None
            if status == 404:
                # Stock JSON WSGI response; read only its machine code, never log its body or credentials.
                assert isinstance(response, list) and len(response) == 1 and len(response[0]) <= 4096
                code = json.loads(response[0]).get("code")
            paging.append((environ["QUERY_STRING"], status, code))
        return response

    def wait(description, predicate):
        end = time.monotonic() + 6
        while time.monotonic() < end:
            if predicate():
                return
            time.sleep(.05)
        raise AssertionError(description)

    def elem(id_):
        value = command(api+"/element", {"using": "css selector", "value": "#"+id_})
        return api+"/element/"+value["element-6066-11e4-a52e-4f735466cecf"]

    def click(id_):
        # WebDriver's default upward scroll can put a field behind the fixed
        # mobile masthead. Scroll like a user first; never force a DOM click.
        target = "document.getElementById("+json.dumps(id_)+")"
        js("let e="+target+";e?.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'})")
        wait(id_+" center not pointer-reachable", lambda: js(
            "let e="+target+"; if (!e || e.matches(':disabled')) return false;"
            "let r=e.getBoundingClientRect(); if (!r.width || !r.height) return false;"
            "let x=(Math.max(0,r.left)+Math.min(innerWidth,r.right))/2,"
            "y=(Math.max(0,r.top)+Math.min(innerHeight,r.bottom))/2;"
            "return e.contains(document.elementFromPoint(x,y))"))
        try:
            command(elem(id_)+"/click", {})
        except HTTPError as exc:
            # The raw driver message can include markup, field values and URLs.
            try:
                kind = json.loads(exc.read(8192))["value"]["error"]
            except (ValueError, TypeError, KeyError):
                kind = None
            safe = {"element click intercepted", "element not interactable",
                    "no such element", "stale element reference"}
            raise AssertionError((id_, "native click", exc.code,
                                  kind if isinstance(kind,str) and kind in safe else "webdriver error")) from None

    def type_text(id_, value):
        # Native text insertion, not DOM .value assignment: maxLength must bite
        # on the old markup even for surrogate pairs and combining characters.
        click(id_)
        js("document.activeElement.select()")
        cdp("Input.insertText", text=value)
        actual = js("return document.activeElement.value")
        assert actual == value, (id_, "native input changed", len(value), len(actual))

    def post(button, path, status):
        before = len(trace)
        click(button)
        wait(f"{button}: missing {status} response", lambda: len(trace) > before)
        assert trace[before:] == [(path, status)], (button, trace[before:])

    def ready(input_id):
        wait(input_id+" enabled", lambda: js(
            "let e=document.getElementById("+json.dumps(input_id)+");return !!e && !e.matches(':disabled')"))

    def error(id_):
        wait(id_+" visible with length error", lambda: js(
            "let e=document.getElementById("+json.dumps(id_)+"); "
            "return !!e && !e.hidden && e.textContent.includes('80')"))

    with ExitStack() as stack:
        server = stack.enter_context(make_server("127.0.0.1", 0, app, handler_class=Quiet))
        origin = "https://127.0.0.1:"+str(server.server_port)
        cert, key = home/"names.crt", home/"names.key"
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        stack.enter_context(patch.dict(os.environ, {"CUTLINE_PUBLIC_SIGNUP":"1",
            "CUTLINE_PUBLIC_ORIGIN":origin, "CUTLINE_GOOGLE_OWNER_SUB":"offline-owner",
            "CUTLINE_GOOGLE_CLIENT_ID":"local.apps.googleusercontent.com",
            "CUTLINE_GOOGLE_CLIENT_SECRET":"synthetic-offline", "CUTLINE_ENABLE_LIVE":"0",
            "CUTLINE_PUBLIC_LIVE":"0", "CUTLINE_V3_OFFLINE":"1"}))
        studio = Studio(Store(home/"names-db"), None)
        assert studio.accounts.login_enabled and studio.worker is None and studio.supervisor is None
        assert not studio.live.deployment_enabled
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        cdp("Network.setExtraHTTPHeaders", headers={})
        for width in (320, 390):
            cdp("Network.clearBrowserCookies")
            cdp("Emulation.setDeviceMetricsOverride", width=width, height=844, deviceScaleFactor=1, mobile=True)
            now = studio.accounts._now()
            token = studio.accounts._create_member_session("unicode-test-"+str(width), "", now+3600, now+3600)
            assert cdp("Network.setCookie", name=SESSION_COOKIE, value=token, url=origin,
                       path="/", secure=True, httpOnly=True, sameSite="Lax")["success"]
            member = studio.accounts.member(SESSION_COOKIE+"="+token)
            assert member
            catalog = studio.tenants.workspaces(member)
            initial = catalog.list()
            default = catalog.store("default")
            def onboarding(value, status):
                command(api+"/url", {"url":origin+"/onboarding"})
                ready("setup-name")
                assert js("return innerWidth")==width
                type_text("setup-name", value)
                click("setup-next")
                type_text("setup-brief", "Short science explainers for curious viewers.")
                click("setup-next")
                post("setup-skip", "/api/settings", status)

            # Onboarding trims and NFC-normalizes only on save. 81 must stay
            # unsaved, and the user must still be able to finish without a key.
            onboarding("e\u0301"*81, 400)
            error("setup-error")
            assert catalog.list() == initial and studio.tenants.needs_onboarding(catalog)
            onboarding("  "+"e\u0301"*80+"  ", 200)
            wait("onboarding completed", lambda: js("return location.pathname === '/create'"))
            assert default.workspace()["name"] == "é"*80 and not studio.tenants.needs_onboarding(catalog)

            command(api+"/url", {"url":origin+"/settings"})
            ready("workspace-name")
            click("workspace-create")
            hindi = ("हिंदी😀"*20)[:80]
            before = catalog.list()
            type_text("workspace-new-name", hindi+"क")
            post("workspace-dialog-confirm", "/api/workspaces", 400)
            error("workspace-dialog-error")
            assert catalog.list() == before
            type_text("workspace-new-name", hindi)
            post("workspace-dialog-confirm", "/api/workspaces", 200)
            wait("new workspace became active", lambda: js(
                "return document.getElementById('workspace-name')?.value === "+json.dumps(hindi)))
            wid, = (w["id"] for w in catalog.list() if w["name"] == hindi)
            assert wid != "default"

            ready("workspace-name")
            type_text("workspace-brief", "The required brief for this new science workspace.")
            type_text("workspace-name", "😀"*81)
            post("workspace-save", "/api/settings", 400)
            error("error")
            assert catalog.store(wid).workspace()["name"] == hindi
            type_text("workspace-name", "😀"*80)
            post("workspace-save", "/api/settings", 200)
            command(api+"/url", {"url":origin+"/settings"})
            ready("workspace-name")
            assert js("return document.getElementById('workspace-name').value") == "😀"*80
            assert catalog.store(wid).workspace()["name"] == "😀"*80
            assert default.workspace()["name"] == "é"*80
            for status_id in ("account-key-status", "provider-key-status"):
                assert js("const visible=document.getElementById("+json.dumps(status_id)+"),"
                          "speaker=document.getElementById("+json.dumps(status_id.replace("-status","-announcement"))+");"
                          "return visible.isConnected && !visible.hidden && !visible.closest('[role=status],[aria-live],[role=alert]') && "
                          "speaker.isConnected && !speaker.hidden && speaker.getAttribute('role')==='status' && "
                          "speaker.getAttribute('aria-live')==='polite' && speaker.getAttribute('aria-atomic')==='true'")
        assert len(trace) == 12 and all(path in accepted_posts for path, _ in trace), trace
        print("PASS: 12 native form submissions at 320/390; Unicode NFC/astral/Hindi 80 accepted, "
              "81 rejected; reloaded SQLite names match; no provider or other mutation.")
        # The final 390px member and selected workspace are already verified by the real Settings UI.
        # From here the local WSGI harness rejects any HTTP method other than GET/HEAD.
        library_trace = []
        check_library_keyboard_restart(catalog.store(wid), command, api, js, origin, library_trace)
        assert len(trace) == 12, "the scoped Library restart attempted a mutating request"
        print("PASS: stock Library keyboard restart after one typed stale cursor; exact fresh tied first page; no app writes.")


def check_create_receipt_read(command, api, cdp, js, home):
    """Qualify an already-saved synthetic receipt across renewal and explicit recovery."""
    class LocalServer(ThreadingMixIn, WSGIServer):
        daemon_threads = True

    holds = tuple((threading.Event(), threading.Event()) for _ in range(2))
    finished, reloaded = threading.Event(), threading.Event()
    trace, rejected_writes, unbound_receipt_reads = [], [], []
    marker_header = "X-Cutline-Create-Receipt"
    marker_env = "HTTP_X_CUTLINE_CREATE_RECEIPT"
    rid = str(uuid4())
    receipt_path = "/api/submissions/" + rid

    def serve(environ, start):
        path, method = environ["PATH_INFO"], environ["REQUEST_METHOD"]
        if method not in ("GET", "HEAD"):
            rejected_writes.append(method)
            start("405 Method Not Allowed", [("Content-Length", "0")])
            return [b""]
        if method == "GET" and path.startswith("/api/submissions/") and (
                path != receipt_path or marker_env not in environ):
            unbound_receipt_reads.append(path)
            start("404 Not Found", [("Content-Length", "0")])
            return [b""]
        if method != "GET" or path not in (receipt_path, "/api/workspaces") or marker_env not in environ:
            return studio(environ, start)
        response = []
        made = studio(environ, lambda status, headers: response.append((status, headers)))
        try:
            body = b"".join(made)
        finally:
            if hasattr(made, "close"):
                made.close()
        status, headers = response[0]
        decoded = json.loads(body)
        trace.append((path, int(status.split()[0]), marker_header in dict(headers), set(decoded)))
        if path == receipt_path:
            ordinal = sum(record[0] == receipt_path for record in trace)
            if status != "200 OK" or ordinal not in (1, 2, 3) or (ordinal == 3 and not reloaded.is_set()):
                start("503 Service Unavailable", [("Content-Length", "0")])
                return [b""]
            admission = decoded.get("admission", {})
            if (decoded.get("id") != run_id or admission.get("status") != "admitted"
                    or admission.get("request_id") != rid or admission.get("workspace_scope") != member + "/default"):
                raise AssertionError("the receipt did not match the exact admitted synthetic request")
            if ordinal <= len(holds):
                reached, release = holds[ordinal - 1]
                reached.set()
                if not release.wait(12):
                    start("503 Service Unavailable", [("Content-Length", "0")])
                    return [b""]
        elif not reloaded.is_set():
            finished.set()
        elif (status != "200 OK" or marker_header not in dict(headers)
              or decoded.get("workspace_scope") != member + "/default"):
            raise AssertionError("the reloaded tab did not confirm the original account and workspace")
        start(status, headers)
        return [body]

    def wait(predicate, description):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.05)
        raise AssertionError(description)

    with ExitStack() as stack:
        server = stack.enter_context(make_server(
            "127.0.0.1", 0, serve, server_class=LocalServer, handler_class=Quiet))
        origin = "https://127.0.0.1:" + str(server.server_port)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(home / "names.crt", home / "names.key")
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        stack.enter_context(patch.dict(os.environ, {
            "CUTLINE_PUBLIC_SIGNUP": "1", "CUTLINE_PUBLIC_ORIGIN": origin,
            "CUTLINE_GOOGLE_OWNER_SUB": "offline-owner", "CUTLINE_GOOGLE_CLIENT_ID": "local.apps.googleusercontent.com",
            "CUTLINE_GOOGLE_CLIENT_SECRET": "synthetic-offline", "CUTLINE_ENABLE_LIVE": "0",
            "CUTLINE_PUBLIC_LIVE": "0", "CUTLINE_V3_OFFLINE": "1",
        }))
        studio = Studio(Store(home / "create-receipt-db"), None)
        assert studio.accounts.login_enabled and not studio.live.deployment_enabled
        assert studio.worker is None and studio.supervisor is None
        now = studio.accounts._now()
        member_subject = "synthetic-receipt-account"
        session = studio.accounts._create_member_session(member_subject, "", now+3600, now+3600)
        member = studio.accounts.member(SESSION_COOKIE+"="+session)
        assert member
        store = studio.tenants.workspaces(member).store("default")
        store.save_workspace({"name": "Receipt workspace", "brief": "Synthetic fixture", "voice": "Kore", "cap": 550})
        run_id = store.create("Synthetic saved receipt", "Kore", "fixture", 0, request_id=rid)
        assert run_id and len(store.list()) == 1
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)

        initial = command(api + "/window")
        children = []
        def activate(handle):
            command(api + "/window", {"handle": handle})
            cdp("Network.enable")
            cdp("Network.setExtraHTTPHeaders", headers={})

        def clean_browser():
            for _, release in holds:
                release.set()
            for handle in reversed(children):
                activate(handle)
                command(api + "/window", method="DELETE")
            activate(initial)
            cdp("Network.clearBrowserCookies")
        stack.callback(clean_browser)

        def put_session(value):
            cdp("Network.deleteCookies", name=SESSION_COOKIE, url=origin)
            assert cdp("Network.setCookie", name=SESSION_COOKIE, value=value, url=origin,
                       path="/", secure=True, httpOnly=True, sameSite="Lax")["success"]

        activate(initial)
        cdp("Network.clearBrowserCookies")
        put_session(session)
        command(api + "/url", {"url": origin + "/create"})
        storage_key = "cutline.pending-create.v1:" + member + "/default"
        pending = json.dumps({"id": rid, "signature": "a" * 64})
        js("sessionStorage.setItem(" + json.dumps(storage_key) + "," + json.dumps(pending) + ")")
        command(api + "/refresh", {})
        button = "document.querySelector('#check-submission')"
        wait(lambda: js("return !document.querySelector('#submission-recovery')?.hidden && "
                        + button + " && !" + button + ".disabled"), "stock Create Check did not become available")
        def check_saved():
            js(button + "?.scrollIntoView({block:'center',behavior:'instant'})")
            element = command(api + "/element", {"using": "css selector", "value": "#check-submission"})
            command(api + "/element/" + element["element-6066-11e4-a52e-4f735466cecf"] + "/click", {})

        # Observe the stock fetch signal without altering request or response.
        js("window.qaReceiptVisibility={hidden:0, signals:[]};"
           "document.addEventListener('visibilitychange',()=>{"
           "if(document.hidden) window.qaReceiptVisibility.hidden++;});"
           "const realFetch=window.fetch;"
           "window.fetch=function(input, options){"
           "if(typeof input==='string' && input.startsWith('/api/submissions/'))"
           "window.qaReceiptVisibility.signals.push(options?.signal);"
           "return Reflect.apply(realFetch,this,arguments);};")
        assert js("return document.visibilityState") == "visible"
        check_saved()
        assert holds[0][0].wait(8), "the first saved receipt was not processed"
        assert js("return window.qaReceiptVisibility.signals[0]?.aborted") is False

        other = command(api + "/window/new", {"type": "tab"})["handle"]
        children.append(other)
        activate(other)
        cdp("Page.bringToFront")
        wait(lambda: js("return document.visibilityState==='visible'"), "the second native tab did not foreground")
        activate(initial)
        cdp("Page.bringToFront")
        wait(lambda: js("return document.visibilityState==='visible' && window.qaReceiptVisibility.hidden>0"
                        " && window.qaReceiptVisibility.signals[0]?.aborted && !" + button + ".disabled"),
             "the original native tab did not observe hide and abort the held read")
        holds[0][1].set()
        assert js("return location.pathname") == "/create"
        assert js("return sessionStorage.getItem(" + json.dumps(storage_key) + ")") == pending
        assert len(trace) == 1 and not finished.is_set()
        assert trace[0][:3] == (receipt_path, 200, True) and "admission" in trace[0][3]
        assert not rejected_writes and not unbound_receipt_reads and len(store.list()) == 1

        # Keep the original tab visible for the independent server 409 witness.
        hidden_count = js("return window.qaReceiptVisibility.hidden")
        check_saved()
        assert holds[1][0].wait(8), "the second saved receipt was not processed"
        assert js("return window.qaReceiptVisibility.signals[1]?.aborted") is False
        renewal_time = studio.accounts._now()
        renewed = studio.accounts._create_member_session(
            member_subject, SESSION_COOKIE+"="+session, renewal_time+3600, renewal_time+3600)
        assert studio.accounts.member(SESSION_COOKIE+"="+renewed) == member and session != renewed
        assert studio.accounts.member(SESSION_COOKIE+"="+session) is None
        put_session(renewed)
        assert js("return document.visibilityState==='visible' && window.qaReceiptVisibility.signals[1]?.aborted===false")
        assert js("return window.qaReceiptVisibility.hidden") == hidden_count
        holds[1][1].set()
        assert finished.wait(8), "the separate current-session confirmation did not arrive"
        wait(lambda: js("return document.querySelector('#submission-status')?.textContent."
                        "includes('The saved request is unchanged.')"), "the browser did not preserve the held request")
        assert js("return location.pathname") == "/create"
        assert js("return sessionStorage.getItem(" + json.dumps(storage_key) + ")") == pending
        assert len(trace) == 3
        assert trace[1][:3] == (receipt_path, 200, True) and "admission" in trace[1][3]
        assert trace[2] == ("/api/workspaces", 409, False, {"error"})
        assert not rejected_writes and not unbound_receipt_reads and len(store.list()) == 1

        # Reloading into the renewed, original workspace retains the existing
        # receipt record. Recovery must remain an explicit GET-only action.
        command(api + "/refresh", {})
        wait(lambda: js("return !document.querySelector('#submission-recovery')?.hidden && "
                        + button + " && !" + button + ".disabled"), "reloaded Create did not offer saved Check")
        assert len(trace) == 3, "mount must not check or resend the pending request"
        assert js("return sessionStorage.getItem(" + json.dumps(storage_key) + ")") == pending
        reloaded.set()
        check_saved()
        wait(lambda: js("return location.pathname") == "/runs/" + run_id,
             "explicit Check in the original workspace did not open the same saved run")
        assert len(trace) == 5
        assert trace[3][:3] == (receipt_path, 200, True) and "admission" in trace[3][3]
        assert trace[4][:3] == ("/api/workspaces", 200, True)
        assert js("return sessionStorage.getItem(" + json.dumps(storage_key) + ")") is None
        assert not rejected_writes and not unbound_receipt_reads and len(store.list()) == 1
        print("PASS: native Create aborted a held read on actual tab hide without a follow-up; a separate "
              "visible-tab renewal rejected the old marker; only explicit GET-only recovery after reload opened "
              "the original run, with no writes or duplicates.")
