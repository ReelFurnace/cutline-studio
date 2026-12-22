"""One-shot stock Review native keyboard/zoom/Orca synthetic probe."""
import base64
from contextlib import ExitStack
import json
import os
from pathlib import Path
import socket
import subprocess as sp
import sys
import tempfile
from threading import Thread
from urllib.request import build_opener, ProxyHandler
from unittest.mock import patch
from wsgiref.simple_server import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "tools")]
from cutline.db import Store
from cutline.server import Studio, Quiet
from cutline.v3.execution import TrustedScope
from cutline.v3.store import V3Store
from test_v3_routes import V3Routes
from tools.saved_reader_browser import seed
from tools.qa97_speech_probe import (
    capture, launch, readiness_challenges, start_chrome_session,
    sterile_control, stop, until, webdriver_command,
)

SCENARIO = "review-cancelled-live"
OLD, NEW = "Saved run: on hold.", "Saved run: cancelled."
_PHASE = "STARTUP"


def phase(name):
    global _PHASE
    _PHASE = name


def assert_that(ok):
    if not ok:
        raise RuntimeError("Synthetic evidence contract not satisfied.")


def finance(root):
    with root.tx(False) as cx:
        return [tuple(map(tuple, cx.execute("SELECT * FROM " + table + " ORDER BY rowid")))
                for table in ("budget_records", "v3_spend_reservations")]


def run(out, env, sink):
    phase("DESKTOP")
    assert_that(os.geteuid() != 0 and {n for _, n in socket.if_nameindex()} == {"lo"})
    out.mkdir(mode=0o700, exist_ok=False)
    with ExitStack() as stack:
        home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {"CUTLINE_V3_OFFLINE":"1","CUTLINE_V3_REVIEW_UI":"1",
            "CUTLINE_ENABLE_LIVE":"0","HOME":str(home),"PATH":os.defpath,"LANG":"C.UTF-8"}, clear=True))
        f = V3Routes()
        f.root = Store(home / "data")
        f.studio = Studio(f.root, "browser-fixture")
        f.auth = "Basic " + base64.b64encode(b"owner:browser-fixture").decode()
        assert_that(f.studio.worker is None and f.studio.supervisor is None)
        held, _, _, _ = seed(f)
        scope = V3Store(f.root, TrustedScope("owner", "default"))
        before = scope.get_run(held)
        assert_that(before["state"] == "hold" and before["cancel_requested"] is False
                    and before["attempt_count"] == 0)
        before_finance = finance(f.root)
        writes, reads = [], []
        def app(e, start):
            method, path = e["REQUEST_METHOD"], e["PATH_INFO"]
            if method not in {"GET", "HEAD"}:
                writes.append(method)
                start("405 Method Not Allowed", [("Content-Length", "0")])
                return [b""]
            reads.append((method, path))
            return f.studio(e, start)
        server = stack.enter_context(make_server("127.0.0.1", 0, app, handler_class=Quiet))
        serving = Thread(target=server.serve_forever, daemon=True)
        serving.start()
        stack.callback(serving.join, 5)
        stack.callback(server.shutdown)
        origin = "http://127.0.0.1:" + str(server.server_port)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        driver = sp.Popen(["chromedriver", "--port="+str(port)], env=env,
                          stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        stack.callback(stop, driver)
        http = build_opener(ProxyHandler({}))
        def wd(path, data=None, method=None, *, timeout=10):
            return webdriver_command(http, port, path, data, method, timeout=timeout)
        session = start_chrome_session(wd, driver, {"capabilities":{"alwaysMatch":{"browserName":"chrome",
            "goog:chromeOptions":{"args":["--force-renderer-accessibility","--disable-background-networking",
            "--no-first-run","--disable-sync","--user-data-dir="+str(home / "chrome")]}}}})
        api = "/session/" + session["sessionId"]
        stack.callback(lambda: wd(api, method="DELETE"))
        def js(expr):
            return wd(api + "/execute/sync", {"script":"return " + expr,"args":[]})
        def cdp(cmd, **params):
            return wd(api + "/goog/cdp/execute", {"cmd":cmd,"params":params})
        def key(k):
            pid = int(sp.check_output(["xdotool","getactivewindow","getwindowpid"],env=env,text=True,timeout=2).strip())
            for _ in range(30):
                if pid == driver.pid:
                    break
                assert_that(pid > 1)
                pid = int(Path("/proc",str(pid),"status").read_text().split("PPid:",1)[1].split()[0])
            else:
                assert_that(False)
            sp.run(["xdotool","key","--clearmodifiers",k], env=env, check=True, timeout=3)
        def at(sel):
            return js("document.hasFocus() && document.activeElement?.matches(" + json.dumps(sel) + ")")
        def tab_to(sel):
            for _ in range(80):
                if at(sel):
                    return
                key("Tab")
            assert_that(False)
        phase("ORCA_READY")
        def calibrate(tag, focus, phrase):
            with sterile_control(tag, focus, phrase) as (url, armed, release):
                wd(api+"/url", {"url":url})
                until(lambda: js("!!document.getElementById('sample')"))
                def focused():
                    return js("location.href==="+json.dumps(url)+" && document.hasFocus() && document.activeElement.id==='sample'")
                def empty():
                    return js("document.getElementById('heard').textContent===''")
                capture(home,"orca-focus-control-"+tag,[focus],lambda:tab_to("#sample"),env,sink,
                        gui=lambda:{"focus_expected":focused()}, control=True)
                assert_that(focused() and empty() and not armed.is_set() and not writes)
                key("Return")
                until(armed.is_set, 3)
                def deliver():
                    assert_that(focused() and empty() and armed.is_set() and not release.is_set() and not writes)
                    release.set()
                capture(home,"orca-polite-control-"+tag,[phrase],deliver,env,sink,control=True,
                        gui=lambda:{"focus_expected":focused(),
                        "dom_expected":js("document.getElementById('heard').textContent==="+json.dumps(phrase))})
        wd(api+"/window/maximize", {})
        readiness_challenges(calibrate)
        phase("REVIEW_READY")
        cdp("Network.enable")
        cdp("Network.setExtraHTTPHeaders", headers={"Authorization":f.auth})
        wd(api+"/url", {"url":origin+"/reviews/"+held})
        region = "document.querySelector('#review-saved-outcome')"
        status = "document.querySelector('#review-status')"
        refresh = "#review-refresh"
        link = "#review-list-link"
        def outcome(value):
            return js(f"{region}?.textContent === {json.dumps(value)} && !document.querySelector('#review-scoped-content').hidden")
        until(lambda: outcome(OLD))
        assert_that(js(f"{region}.getAttribute('role')==='status' && {region}.getAttribute('aria-live')==='polite'"
                       f" && {region}.getAttribute('aria-atomic')==='true'"))
        phase("NATIVE_ZOOM")
        def measures():
            return js("[innerWidth,outerWidth,devicePixelRatio,visualViewport.scale]")
        key("ctrl+0")
        base = measures()
        assert_that(base[0] >= 900 and base[2] > 0 and abs(base[3]-1) <= .01)
        changed = base
        for _ in range(6):
            previous = changed[2]
            key("ctrl+plus")
            def advanced():
                now = measures()
                return now if now[2] > previous else None
            changed = until(advanced, 3)
            if abs(changed[2] / base[2] - 2) <= .01:
                break
        assert_that(abs(changed[2]/base[2]-2)<=.01 and changed[1]==base[1]
                    and abs(2*changed[0]-base[0])<=4 and abs(changed[3]-base[3])<=.01)
        def no_overflow():
            return js("document.documentElement.scrollWidth<=innerWidth+1")
        def shown(sel):
            keyname = json.dumps(sel)
            return js("(() => { const e=document.querySelector("+keyname+");"
                      "if (!e || e.closest('[hidden]') || !e.getClientRects().length) return false; "
                      "const r=e.getBoundingClientRect(); return r.width>0 && r.height>0 && r.left>=-1 && r.right<=innerWidth+1; })()")
        assert_that(no_overflow() and shown(refresh) and shown("#review-saved-outcome"))
        phase("KEYBOARD")
        tab_to(refresh)
        assert_that(at(refresh + ":focus-visible") and shown(refresh))
        key("Tab")
        assert_that(at(link + ":focus-visible") and shown(link))
        key("shift+Tab")
        assert_that(at(refresh + ":focus-visible") and shown(refresh))
        wd(api+"/execute/sync", {"script":f"const el={region};"
            "const seen=[]; const ob=new MutationObserver(r=>{for(const _ of r) seen.push(el.textContent);});"
            "ob.observe(el,{childList:true,subtree:true,characterData:true}); window.qa97={el,seen,ob};", "args":[]})
        phase("PERSISTED_STATE")
        scope.cancel(held)
        after = scope.get_run(held)
        assert_that(after["state"]=="cancelled" and after["cancel_requested"] is True
                    and (after["revision_id"], after["attempt_count"])==(before["revision_id"],before["attempt_count"])
                    and any(e["kind"]=="cancel_requested" for e in after["events"])
                    and finance(f.root)==before_finance and outcome(OLD) and not writes)
        phase("ORCA_SPEECH")
        run_get = ("GET", "/api/v3/runs/" + held)
        shot = []
        def trigger():
            assert_that(not shot and not writes and at(refresh+":focus-visible") and outcome(OLD))
            shot.append(reads.count(run_get))
            key("Return")
        rec = capture(out,SCENARIO,["saved run cancelled"],trigger,env,sink,gui=lambda:{
            "dom_expected":outcome(NEW),
            "zoom_unchanged":abs(measures()[2]/base[2]-2)<=.01,
            "scope_focused":js("document.hasFocus()")})
        phase("VERIFY_READ_ONLY")
        assert_that(len(shot)==1 and reads.count(run_get)==shot[0]+1 and not writes
                    and js("window.qa97.seen")==[NEW] and no_overflow()
                    and scope.get_run(held)==after and finance(f.root)==before_finance)
        tab_to(refresh)
        checked = reads.count(run_get)
        key("Return")
        until(lambda: reads.count(run_get)>checked
              and js(f"!document.querySelector('#review-refresh').disabled && {status}.textContent.includes('Saved state checked')"))
        assert_that(reads.count(run_get)==checked+1 and js("window.qa97.seen")==[NEW]
                    and scope.get_run(held)==after and finance(f.root)==before_finance and not writes)
        wd(api+"/execute/sync", {"script":"window.qa97.ob.disconnect(); delete window.qa97;","args":[]})
        phase("ZOOM_RESET")
        key("ctrl+0")
        until(lambda: abs(measures()[2]/base[2]-1)<=.01,3)
        assert_that(measures()[1]==base[1] and abs(measures()[0]-base[0])<=2)
        record={"scenario":SCENARIO,"sample":rec,"chrome_version":session["capabilities"]["browserVersion"],
                "native_zoom_ratio":round(changed[2]/base[2],6),"initial_window":base[:2],
                "zoom_window":changed[:2],"browser_mutations":0,"provider_attempts":0,
                "saved_outcome_changes":1,"independent_listening":"pending"}
        (out/"report.json").write_text(json.dumps(record,sort_keys=True)+"\n")


if __name__ == "__main__":
    allowed = {"STARTUP","DESKTOP","ORCA_READY","REVIEW_READY","NATIVE_ZOOM","KEYBOARD",
               "PERSISTED_STATE","ORCA_SPEECH","VERIFY_READ_ONLY","ZOOM_RESET"}
    try:
        if len(sys.argv)!=2:
            raise ValueError()
        launch(Path(sys.argv[1]), app_probe=run)
    except Exception:
        print("QA97_HELD_" + (_PHASE if _PHASE in allowed else "UNKNOWN"),file=sys.stderr,flush=True)
        sys.exit(1)
    print("QA97_CAPTURED_REQUIRES_INDEPENDENT_LISTENING",flush=True)
