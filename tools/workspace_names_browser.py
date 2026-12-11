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
from wsgiref.simple_server import make_server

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


def check_workspace_names(command, api, cdp, js, home):
    trace = []
    accepted_posts = {"/api/settings", "/api/workspaces"}

    def app(environ, start):
        path, verb = environ["PATH_INFO"], environ["REQUEST_METHOD"]
        if verb not in ("GET", "HEAD") and (verb != "POST" or path not in accepted_posts):
            trace.append((path, 405))
            start("405 Method Not Allowed", [("Content-Length", "0")])
            return [b""]
        def result(status, headers):
            if verb == "POST":
                trace.append((path, int(status.split()[0])))
            return start(status, headers)
        return studio(environ, result)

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
