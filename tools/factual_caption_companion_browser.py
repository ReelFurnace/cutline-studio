"""Opt-in hosted Chrome proof for the test-only warm factual Review companion.

This tool must run in a non-root loopback-only CI namespace. It never mounts
production Studio, reads a user's browser profile, or qualifies cold storage.
"""
import copy
from contextlib import ExitStack, closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
from socketserver import ThreadingMixIn
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener
from wsgiref.simple_server import WSGIServer, make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from cutline.db import Store
from cutline.server import Quiet, Studio
from cutline.v3.audio import synthesize_offline
from cutline.v3.factual_diagnostics import PrivateFactualDiagnostics
from cutline.v3.review_service import ReviewService
from factual_caption_companion_fixture import make_companion
import test_v3_director_execution as bridge
import test_v3_factual_diagnostics as native

PAGE = "/__fixture/review-caption"
DATA = "/api/v3/__fixture/private-caption"
SCOPE = DATA + "-scope"
COOKIE = "reelfurnace-workspace"
EXPECTED_SWITCH = "No verified caption match is available for this claim."
CONFIRMED = "Saved caption matches the declared text at "
_WINDOW = re.compile(rb"00:([0-5]\d:[0-5]\d\.\d{3}) --> 00:([0-5]\d:[0-5]\d\.\d{3})")


def independent_displayed_window(reader, run, session):
    """Use one exact retained VTT cue, not the diagnostic or DOM display."""
    record = reader.session(run, session)["binding"]["artifacts"]["_captions"]
    asset = reader.assets.get(record["revision_id"])
    path = reader.assets.path(asset, verify=True)
    payload = path.read_bytes()
    assert (len(payload) == asset.size_bytes == record["size_bytes"]
            and hashlib.sha256(payload).hexdigest() == asset.sha256 == record["sha256"])
    lines = [part.splitlines() for part in payload.split(b"\n\n")]
    cue, = [part for part in lines
            if len(part) >= 3 and b" ".join(b" ".join(part[2:]).split()) == native._TEXT.encode()]
    match = _WINDOW.fullmatch(cue[1])
    assert match is not None
    s1, s2 = (stamp.decode("ascii") for stamp in match.groups())
    assert s1 < s2
    return s1 + "\u2013" + s2

INSTRUMENT = """
const [dataPath, scopePath] = arguments;
const realFetch = window.fetch.bind(window);
const observation = document.querySelector("#observation");
const probe = window.__warmCaptionProbe = {net: [], text: [], lifecycle: [], ignoreOne: false};
for (const event of ["focus", "blur", "visibilitychange", "pagehide", "pageshow"]) {
  const target = event === "visibilitychange" ? document : window;
  target.addEventListener(event, () => probe.lifecycle.push(event));
}
new MutationObserver(() => probe.text.push(observation.textContent)).observe(observation,
  {childList: true, characterData: true, subtree: true});
window.fetch = async (input, init) => {
  const path = new URL(input, location.href).pathname;
  const ignoredAbort = path === dataPath && probe.ignoreOne;
  if (ignoredAbort) {
    probe.ignoreOne = false;
    init = {...init};
    delete init.signal;
  }
  try {
    const response = await realFetch(input, init);
    if (path === dataPath || path === scopePath) probe.net.push([path, response.status, ignoredAbort]);
    return response;
  } catch (error) {
    if (path === dataPath || path === scopePath) probe.net.push([path, 0, ignoredAbort]);
    throw error;
  }
};
"""

class ThreadedLoopback(ThreadingMixIn, WSGIServer):
    """A held response must not block status requests or browser teardown."""
    daemon_threads = True
    block_on_close = False


class Seed(bridge.BridgeFixture):
    _arrange = native.FactualDiagnosticReadTests._arrange
    _rows = staticmethod(native.FactualDiagnosticReadTests._rows)

    @staticmethod
    def assertEqual(a, b):
        assert a == b, "Native fixture arrangement did not reach the expected state."

    def __init__(self, home):
        self.temp = SimpleNamespace(name=str(home))
        self.legacy = Store(home / "workspace")
        self.studio = Studio(self.legacy, "warm-caption-browser-fixture")
        self.case = copy.deepcopy(native.journal_fixtures.corpus.CORPUS["cases"][0])
        self.brief = {k: v for k, v in self.case["brief"].items() if k != "sources"}
        self.setup_bridge()
        self.reader = ReviewService(self.bridge.store)
        self.speech_measurement = synthesize_offline(native._TEXT, home / "measure.wav")
        self.run, self.session = self._arrange("native-companion-chrome")
        self.expected_window = independent_displayed_window(self.reader, self.run, self.session)
        self.catalog = self.studio.tenants.workspaces(None)
        self.other = self.catalog.create("Other saved fixture workspace")
        assert self.catalog.active(COOKIE + "=" + self.other) == self.other != "default"
        cap = PrivateFactualDiagnostics.from_startup(self.studio)
        self.app = make_companion(self.studio, cap, self.reader, self.bridge, run=self.run, session=self.session,
                                 claims=(native._CLAIM, native._WRONG_CUT),
                                 javascript=(ROOT / "tests/factual-caption-companion.cjs").read_bytes())


class StagedTransport:
    """Delays one exact real native response only between completed WSGI and send."""
    def __init__(self, seed):
        self.seed = seed
        self.lock = threading.Lock()
        self.pending = None
        self.received = []
        self.blocked_writes = []
        self.failure = False

    def arm(self):
        with self.lock:
            assert self.pending is None
            staged = (threading.Event(), threading.Event())
            self.pending = staged
            return staged

    def __call__(self, env, start):
        path = env["PATH_INFO"]
        if env["REQUEST_METHOD"] != "GET":
            self.blocked_writes.append(path)
            start("405 Method Not Allowed", [("Content-Length", "0"), ("Cache-Control", "no-store")])
            return [b""]
        if path not in {PAGE, PAGE + "/browser.js", DATA, SCOPE}:
            # Don't touch an ordinary route in this profile (favicon etc.).
            start("404 Not Found", [("Content-Length", "0"), ("Cache-Control", "no-store")])
            return [b""]
        status = []
        captured = list(self.seed.app(env, lambda code, hdrs: status.extend((code, hdrs))))
        with self.lock:
            self.received.append((path, int(status[0].split()[0])))
            staged = self.pending if path == DATA else None
            if staged is not None:
                self.pending = None
        if staged is not None:
            # The active owner read and its exact locator really finished.
            assert status[0].startswith("200 ") and json.loads(b"".join(captured))["observation"] == "saved_caption_match"
            ready, deliver = staged
            ready.set()
            if not deliver.wait(40):
                self.failure = True
                start("504 Gateway Timeout", [("Content-Length", "0")])
                return [b""]
        start(*status)
        return captured


def until(fn, reason, *, seconds=15):
    expires = time.monotonic() + seconds
    while time.monotonic() < expires:
        if fn():
            return
        time.sleep(.04)
    raise AssertionError(reason)


def run():
    if os.geteuid() == 0 or {n for _, n in socket.if_nameindex()} != {"lo"}:
        raise RuntimeError("Use a non-root loopback-only network namespace.")
    chrome, driver = (shutil.which(exe) for exe in ("google-chrome", "chromedriver"))
    if not chrome or not driver:
        raise RuntimeError("Preinstalled genuine Chrome and ChromeDriver required; no download or skip.")
    with ExitStack() as stack:
        home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {"CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1",
            "CUTLINE_V3_DIRECTOR_JOURNAL": "1", "CUTLINE_V3_FACTUAL_DIAGNOSTICS": "1", "CUTLINE_ENABLE_LIVE": "0",
            "HOME": str(home), "PATH": os.defpath, "LANG": "C.UTF-8"}, clear=True))
        seed = Seed(home)
        snapshot = seed._rows(seed.reader)
        real_tx = seed.legacy.tx

        def read_only(write=True, *args, **kwargs):
            if write is not False:
                raise AssertionError("The companion must not begin a domain write transaction.")
            return real_tx(False, *args, **kwargs)

        stack.enter_context(patch.object(seed.legacy, "tx", side_effect=read_only))
        transport = StagedTransport(seed)
        server = stack.enter_context(make_server("127.0.0.1", 0, transport,
                                     server_class=ThreadedLoopback, handler_class=Quiet))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(server.shutdown)
        with closing(socket.socket()) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        process = subprocess.Popen([driver, "--port=" + str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        stack.callback(lambda: (process.terminate(), process.wait(timeout=5)))
        opener = build_opener(ProxyHandler({}))
        origin = "http://127.0.0.1:" + str(server.server_port)

        def command(path, body=None, method=None):
            data = None if body is None else json.dumps(body).encode()
            req = Request("http://127.0.0.1:" + str(port) + path, data=data, method=method,
                          headers={"Content-Type": "application/json"})
            with opener.open(req, timeout=15) as response:
                return json.load(response)["value"]

        def ready():
            try:
                return command("/status")["ready"]
            except (URLError, OSError):
                return False

        until(ready, "Genuine ChromeDriver did not start.")
        browser = command("/session", {"capabilities": {"alwaysMatch": {"browserName": "chrome",
            "goog:chromeOptions": {"binary": chrome, "args": ["--headless=new", "--disable-background-networking",
                "--disable-sync", "--no-first-run", "--user-data-dir=" + str(home / "profile")]}}}})
        wd = "/session/" + browser["sessionId"]
        stack.callback(lambda: command(wd, method="DELETE"))

        def cdp(command_name, /, **params):
            return command(wd + "/goog/cdp/execute", {"cmd": command_name, "params": params})

        def js(source, *args):
            return command(wd + "/execute/sync", {"script": source, "args": args})

        def select(handle):
            command(wd + "/window", {"handle": handle})

        def click():
            node = command(wd + "/element", {"using": "css selector", "value": "#observe"})
            element = node["element-6066-11e4-a52e-4f735466cecf"]
            command(wd + "/element/" + element + "/click", {})

        def shown():
            return js("return document.querySelector('#observation').textContent;")

        def network():
            return js("return window.__warmCaptionProbe.net;")

        def lifecycle():
            return js("return window.__warmCaptionProbe.lifecycle.length;")

        def assert_no_observation():
            assert CONFIRMED not in shown()
            assert all(CONFIRMED not in line for line in js("return window.__warmCaptionProbe.text;"))

        def quiet_settle():
            # The wrapped fetch's fulfillment schedules app continuations. Let
            # microtasks and two actual paints drain without a blind sleep.
            command(wd + "/execute/async", {"script":
                "const done=arguments[0]; requestAnimationFrame(()=>requestAnimationFrame(done));", "args": []})

        def assert_current_cookie(value):
            assert any(c["name"] == COOKIE and c["value"] == value and c["httpOnly"] is True
                       for c in cdp("Network.getCookies", urls=[origin])["cookies"])
            assert js("return !document.cookie.includes(arguments[0] + '=');", COOKIE)

        def switch_cookie(value):
            assert cdp("Network.setCookie", name=COOKIE, value=value, url=origin,
                       sameSite="Lax", httpOnly=True)["success"] is True
            assert_current_cookie(value)

        cdp("Network.enable")
        cdp("Network.setExtraHTTPHeaders", headers={"Authorization": seed.studio.credential})
        cdp("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        first = command(wd + "/window")
        command(wd + "/url", {"url": origin + PAGE})
        select(first)

        def readiness():
            state = js("return {exactPage: location.origin===arguments[0] && location.pathname===arguments[1], "
                       "complete: document.readyState==='complete', control: Boolean(document.querySelector('#observe')), "
                       "statusLine: Boolean(document.querySelector('#observation')), "
                       "focused: document.hasFocus(), visible: document.visibilityState==='visible'};", origin, PAGE)
            with transport.lock:
                # Keep only bounded numeric HTTP statuses for known fixture paths.
                state["pageHttp"] = [code for path, code in transport.received if path == PAGE][-3:]
                state["scriptHttp"] = [code for path, code in transport.received if path == PAGE + "/browser.js"][-3:]
            return state

        def ready_fixture(require, phase):
            last = {}
            def checked():
                last.update(readiness())
                return require(last)
            try:
                until(checked, "Warm fixture browser readiness: " + phase)
            except AssertionError:
                print(json.dumps({"warm_fixture_readiness": phase, **last}, sort_keys=True), flush=True)
                raise

        ready_fixture(lambda s: s["exactPage"] and s["complete"] and s["control"] and s["statusLine"]
                      and s["pageHttp"][-1:] == [200] and s["scriptHttp"][-1:] == [200], "authenticated_page_load")
        # Bring the real WebDriver-selected target forward before native input;
        # this does not spoof focus or inject a focus event.
        cdp("Page.bringToFront")
        ready_fixture(lambda s: s["exactPage"] and s["focused"] and s["visible"], "native_foreground")
        js(INSTRUMENT, DATA, SCOPE)
        assert js("return innerWidth===390 && document.documentElement.scrollWidth<=390 "
                  "&& !document.querySelector('video');")
        click()
        reference = (CONFIRMED + seed.expected_window +
                     ". Spoken words, on-screen text and factual sources were not checked. Independent review is still needed.")
        until(lambda: shown() == reference, "The exact independently parsed retained VTT clock was not displayed.")

        # Case A: same tab, exact registered HttpOnly workspace state changes
        # without a focus event. Initial native result is already sealed.
        js("window.__warmCaptionProbe.text=[]; window.__warmCaptionProbe.net=[];")
        before_events = lifecycle()
        ready_response, release = transport.arm()
        try:
            click()
            assert ready_response.wait(15), "No genuine held positive data response."
            assert shown() == ""
            switch_cookie(seed.other)
            assert lifecycle() == before_events, "Cookie regression must not pass by focus invalidation."
        finally:
            release.set()
        until(lambda: [SCOPE, 404, False] in network(), "App never did the fresh native cookie-bound check.")
        quiet_settle()
        assert network() == [[DATA, 200, False], [SCOPE, 404, False]]
        assert lifecycle() == before_events
        assert EXPECTED_SWITCH in shown()
        assert_no_observation()
        switch_cookie("default")
        click()
        until(lambda: shown() == reference, "A fresh check after native scope recovery did not work.")

        # Case B: browser focus/visibility invalidates a previously authorized
        # reply even if one handler deliberately continues despite abort.
        js("window.__warmCaptionProbe.text=[];window.__warmCaptionProbe.net=[];"
           "window.__warmCaptionProbe.ignoreOne=true;")
        events_before = lifecycle()
        ready_response, release = transport.arm()
        other_tab = None
        try:
            click()
            assert ready_response.wait(15), "No genuine held positive same-scope result."
            other_tab = command(wd + "/window/new", {"type": "tab"})["handle"]
            select(other_tab)
            cdp("Page.bringToFront")
            select(first)
            cdp("Page.bringToFront")
            until(lambda: lifecycle() > events_before and js("return document.hasFocus() && "
                  "document.visibilityState==='visible';"), "WebDriver did not trigger actual focus/visibility.")
            assert shown() == ""
        finally:
            release.set()
        until(lambda: [DATA, 200, True] in network(), "Late HTTP 200 didn't arrive through ignore-abort probe.")
        quiet_settle()
        assert network() == [[DATA, 200, True]], "Stale old result shouldn't initiate another scope read."
        assert shown() == "" and lifecycle() > events_before
        assert_no_observation()
        click()
        until(lambda: shown() == reference, "A fresh explicit check after focus recovery did not work.")
        if other_tab is not None:
            select(other_tab)
            command(wd + "/window", method="DELETE")
            select(first)
        assert not transport.failure and not transport.blocked_writes
        assert seed._rows(seed.reader) == snapshot
        print(json.dumps({"scope": "warm_enrolled_fixture_only", "real_browser": browser["capabilities"]["browserVersion"],
            "auth": "fixture_owner_basic_and_native_registered_httponly_workspace_cookie",
            "cookie_race": "old_200_then_fresh_404_no_stale_locator",
            "focus_race": "old_200_ignored_abort_no_restore_no_scope_fetch", "domain_write_count": 0,
            "ordinary_app_or_cold_storage_or_human_qualified": False}))


if __name__ == "__main__":
    run()
