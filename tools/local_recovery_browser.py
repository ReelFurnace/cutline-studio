"""Hosted Chrome: scoped local Render recovery, with one intentional lost ACK."""
from contextlib import ExitStack
from hashlib import sha256
import json
import re
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
from wsgiref.simple_server import make_server

from cutline.server import Quiet
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.render import offline_handlers
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from review_export_browser import _click, _foreground_review, _ready_review_target, _wait


def check_local_recovery(fixture, previous, command, api, cdp, js, home):
    timing = time.monotonic()
    graph = V3Store(fixture.root, TrustedScope("owner", "default"))
    assets = AssetStore(graph)
    prior_url = "/api/v3/runs/" + previous
    scope_headers = {"HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/default"}
    old_status = fixture.call(prior_url + "/export-technical-status", headers=scope_headers)
    assert old_status[0] == 200 and old_status[2]["reason"] == "VERIFY_PASSED"
    exports = [assets.get(graph.artifact_for_run(previous, logical))
               for logical in ("_render", "_captions", "_verification")]
    retained = [assets.path(item, verify=True).read_bytes() for item in exports]
    assert retained[0][4:8] == b"ftyp" and retained[1].startswith(b"WEBVTT") and b" --> " in retained[1]

    status, _, admitted = fixture.admit(fixture.plan(), request_id="actual-native-local-recovery")
    assert status == 201 and re.fullmatch(r"[a-f0-9-]{36}", admitted["id"])
    held = admitted["id"]
    run_url = "/api/v3/runs/" + held
    command_path = run_url + "/offline-render-recovery-commands"
    storage_key = "cutline.local-render-recovery.v1:owner/default:" + held
    key_json = json.dumps(storage_key)
    handlers = offline_handlers()
    render = handlers["render"]

    def disk_is_full(context, destination):
        with patch("cutline.v3.media_probe.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            return render(context, destination)

    handlers["render"] = disk_is_full
    Worker(graph, handlers=handlers).run_until_idle(held)
    status, _, exact = fixture.call(run_url)
    assert status == 200 and exact["state"] == "hold" and not exact["exports"]
    assert exact["public_error"].startswith("MEDIA_DISK_SPACE:")
    sources = graph.completed_assets(held)
    assert sources
    print(f"Focused recovery: reached genuine local Render preflight hold in {time.monotonic() - timing:.1f}s",
          flush=True)

    def finance():
        with graph.tx(False) as cx:
            return [cx.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in
                    ("v3_spend_reservations", "v3_spend_events", "budget_records")]

    before_finance = finance()
    assert before_finance == [0, 0, 0]
    assert not fixture.studio.v3_local_render_recovery
    requests, unexpected, committed = [], [], []
    armed = threading.Event()

    def serve(environ, start):
        method, path = environ["REQUEST_METHOD"], environ["PATH_INFO"]
        if method in {"GET", "HEAD"}:
            if path.startswith(command_path + "/"):
                requests.append((method, path))
            return fixture.studio(environ, start)
        # This second loopback listener exists only for this one fixture and
        # denies every other mutation. Do not change the saved-reader server.
        if (method != "POST" or path != command_path or not armed.is_set() or committed
                or environ.get("HTTP_AUTHORIZATION") != fixture.studio.credential
                or environ.get("HTTP_X_CUTLINE_WORKSPACE") != "default"
                or environ.get("HTTP_X_CUTLINE_REVIEW_SCOPE") != "owner/default"):
            unexpected.append(method)
            start("405 Method Not Allowed", [("Content-Length", "0")])
            return [b""]
        armed.clear()
        result = []
        source = fixture.studio(environ, lambda status, headers: result.append((status, headers)))
        try:
            receipt = json.loads(b"".join(source))
        finally:
            if hasattr(source, "close"):
                source.close()
        # The actual service has returned success after its real transaction.
        # Keep its receipt private and withhold only that transport ACK.
        assert result[0][0].split()[0] == "201" and receipt["outcome"] == "local_transition_committed"
        assert receipt["run_id"] == held and receipt["scope"] == {"account_id": "owner", "workspace_id": "default"}
        assert receipt["provider_dispatch_authorized"] is False
        committed.append(receipt)
        requests.append((method, path))
        body = b'{"code":"FIXTURE_ACK_WITHHELD"}'
        start("503 Service Unavailable", [("Content-Type", "application/json"), ("Content-Length", str(len(body)))])
        return [body]

    with ExitStack() as stack:
        server = stack.enter_context(make_server("127.0.0.1", 0, serve, handler_class=Quiet))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(server.shutdown)
        origin = "http://127.0.0.1:" + str(server.server_port)
        old_window = command(api + "/window")
        opened = []

        def activate(handle):
            command(api + "/window", {"handle": handle})
            cdp("Network.enable")
            cdp("Network.setExtraHTTPHeaders", headers={"Authorization": fixture.studio.credential})

        def close_tabs():
            for handle in reversed(opened):
                activate(handle)
                command(api + "/window", method="DELETE")
            activate(old_window)

        stack.callback(close_tabs)

        def add_tab():
            handle = command(api + "/window/new", {"type": "tab"})["handle"]
            opened.append(handle)
            activate(handle)
            return handle

        send = "#recovery-command-send"
        check = "#recovery-command-check"
        text = "document.querySelector('#recovery-command-status').textContent"
        visible_send = "const e=document.querySelector('#recovery-command-send');return !e.disabled&&!e.closest('[hidden]');"
        ready = "document.querySelector('#review-status').textContent.includes('Saved state checked')"

        def waiting(message):
            _wait(lambda: js("return " + text + ".includes(" + json.dumps(message) + ")"), message)

        def key(selector):
            _ready_review_target(js, selector)
            element = command(api + "/element", {"using": "css selector", "value": selector})
            identifier = element["element-6066-11e4-a52e-4f735466cecf"]
            command(api + "/element/" + identifier + "/value", {"text": "\ue007"})

        def navigate():
            cdp("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
            command(api + "/url", {"url": origin + "/reviews/" + held})
            _foreground_review(command, api, js)
            _wait(lambda: js("return " + ready), "normal held Review loaded")
            key("#review-refresh")
            _wait(lambda: js("return " + ready +
                             " && !document.querySelector('#review-recovery').closest('[hidden]')"),
                  "scoped read-only recovery reloaded")
            assert js("return isSecureContext && typeof navigator.locks.request==='function'"
                      " && innerWidth===390 && document.documentElement.scrollWidth<=innerWidth")

        def read_saved():
            value = js("return localStorage.getItem(" + key_json + ");")
            assert value is not None and len(value) <= 4096
            return value

        owner = add_tab()
        navigate()
        # Real route, explicit scope, disabled by default before the opt-in.
        disabled = command(api + "/execute/async", {
            "script": "const [path,done]=arguments;"
                      "fetch(path,{cache:'no-store',credentials:'same-origin',redirect:'error',"
                      "headers:{'X-Cutline-Workspace':'default','X-Cutline-Review-Scope':'owner/default'}})"
                      ".then(async response=>done([response.status,Object.hasOwn(await response.json(),'incarnation')]))"
                      ".catch(()=>done(null));", "args": [run_url + "/offline-render-recovery-intent"]})
        assert disabled == [404, False]
        assert js("return document.querySelector('#recovery-command').hidden"
                  " && localStorage.getItem(" + key_json + ")===null")

        with patch.object(fixture.studio, "v3_local_render_recovery", True):
            peer = add_tab()
            navigate()
            _wait(lambda: js(visible_send), "peer has genuine local intent")
            js("window.localRecoveryWitness={storage:0,ownerWrite:null,locked:false};"
               "const k=" + key_json + ";"
               "window.addEventListener('storage',e=>{if(e.isTrusted&&e.storageArea===localStorage"
               " &&e.key===k&&e.oldValue===null&&typeof e.newValue==='string'){"
               "window.localRecoveryWitness.storage++;window.localRecoveryWitness.ownerWrite=e.newValue;}});"
               "void navigator.locks.request(k,()=>{window.localRecoveryWitness.locked=true;"
               "return new Promise(resolve=>{window.releaseRecoveryFixtureLock=resolve;});});")
            _wait(lambda: js("return window.localRecoveryWitness.locked"), "actual peer Web Lock held")
            activate(owner)
            navigate()
            _wait(lambda: js(visible_send), "owner obtained current intent after foreground")
            key(send)
            waiting("Another tab is checking or sending local recovery")
            assert not requests and not unexpected and not committed
            assert js("return localStorage.getItem(" + key_json + ")===null")

            activate(peer)
            js("window.releaseRecoveryFixtureLock();")
            assert js("return window.localRecoveryWitness.storage===0")
            # Check lock release in the same real manager, rather than assume
            # completion immediately after resolving the peer's callback.
            released = command(api + "/execute/async", {
                "script": "const [key,done]=arguments;navigator.locks.request(key,()=>true)"
                          ".then(done,()=>done(false));", "args": [storage_key]})
            assert released is True
            activate(owner)
            navigate()
            _wait(lambda: js(visible_send), "fresh owner intent after real peer lock release")
            js("window.fixtureWriteEvents=0;window.addEventListener('storage',e=>{"
               "if(e.key===" + key_json + ")window.fixtureWriteEvents++;});")
            armed.set()
            key(send)
            waiting("not proven rejected")
            assert len(committed) == 1 and requests == [("POST", command_path)]
            saved = read_saved()
            body = json.loads(saved)
            assert saved == canonical(body)
            assert body["request_id"] == committed[0]["request_id"]
            assert body["execution_digest"] == exact["execution_digest"] and body["incarnation"] == committed[0]["incarnation"]
            assert js("return window.fixtureWriteEvents===0"
                      " && document.activeElement===document.querySelector('#recovery-command-check')")
            outcome_path = command_path + "/" + body["request_id"]

            # Actual browser reload has no auto-send, no auto-outcome read.
            command(api + "/refresh", {})
            _foreground_review(command, api, js)
            waiting("request is saved here")
            assert not js(visible_send) and read_saved() == saved
            assert requests == [("POST", command_path)]
            key(check)
            waiting("Local recovery was recorded")
            assert not js(visible_send) and read_saved() == saved
            assert requests == [("POST", command_path), ("GET", outcome_path)]

            activate(peer)
            _wait(lambda: js("return window.localRecoveryWitness.storage===1"), "trusted sibling-tab storage event")
            assert js("return window.localRecoveryWitness.ownerWrite===localStorage.getItem(" + key_json + ")")
            # Existing focus curtains may clear the sibling's controls; only
            # an explicit scoped refresh and read restore the same receipt.
            _foreground_review(command, api, js)
            key("#review-refresh")
            waiting("request is saved here")
            assert not js(visible_send) and read_saved() == saved
            key(check)
            waiting("Local recovery was recorded")
            assert not js(visible_send) and read_saved() == saved
            assert requests == [("POST", command_path), ("GET", outcome_path), ("GET", outcome_path)]
            assert not unexpected

            # The previous export is still available through the real Chrome
            # Review download links after the new run's recovery.
            output = home / "recovery-prior-downloads"
            output.mkdir(mode=0o700)
            cdp("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(output))
            command(api + "/url", {"url": origin + "/reviews/" + previous})
            _foreground_review(command, api, js)
            _wait(lambda: js("return document.querySelectorAll('#review-downloads a').length===3"
                             " && !document.querySelector('#review-downloads').closest('[hidden]')"),
                  "previous verified Review downloads still available")
            for item, name in zip(exports[:2], ("video.mp4", "captions.vtt")):
                selector = '#review-downloads a[href^="' + prior_url + '/exports/' + item.revision_id + '?"]'
                _ready_review_target(js, selector)
                _click(command, api, selector)
                received = output / name
                _wait(lambda: received.is_file() and received.stat().st_size == item.size_bytes,
                      "previous verified " + name, seconds=12)
                assert sha256(received.read_bytes()).hexdigest() == item.sha256
            assert not unexpected

    with graph.tx(False) as cx:
        counts = dict(cx.execute("SELECT kind,count(*) FROM v3_events WHERE run_id=? "
                                "AND kind IN ('resume','local_render_recovery_committed') GROUP BY kind", (held,)))
    assert counts == {"resume": 1, "local_render_recovery_committed": 1}
    assert fixture.call(run_url)[2]["state"] == "queued" and graph.completed_assets(held) == sources
    assert fixture.call(prior_url + "/export-technical-status", headers=scope_headers)[2] == old_status[2]
    assert [assets.path(item, verify=True).read_bytes() for item in exports] == retained
    assert finance() == before_finance
    print("PASS: normal scoped Chrome recovery; real lock and sibling storage event, exactly one authorized fixture "
          "command, withheld ACK, reload receipt, previous media retained and no spend.", flush=True)
    print(f"Focused recovery: held Worker, native interactions and teardown in {time.monotonic() - timing:.1f}s",
          flush=True)
