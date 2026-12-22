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
from cutline.v3.audio import synthesize_offline
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.render import offline_handlers
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from tools.v3_render_fixture import SCRIPT, fixture_manifest
from review_export_browser import _click, _foreground_review, _ready_review_target, _wait


def check_local_recovery(fixture, previous, command, api, cdp, js, home, *, native_actuator=None):
    def stage(name):
        if native_actuator is not None:
            native_actuator.stage(name)

    stage("HELD_WORKER_SETUP")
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

    planned_audio = synthesize_offline(SCRIPT, home / "recovery-planning.wav")
    plan = fixture.plan(manifest=fixture_manifest(2, speech_metadata=planned_audio))
    status, _, admitted = fixture.admit(plan, request_id="actual-native-local-recovery")
    assert status == 201 and re.fullmatch(r"[a-f0-9-]{36}", admitted["id"])
    held = admitted["id"]
    run_url = "/api/v3/runs/" + held
    command_path = run_url + "/offline-render-recovery-commands"
    intent_path = run_url + "/offline-render-recovery-intent"
    probe_id = "rr_" + "f" * 32
    probe_outcome_path = command_path + "/" + probe_id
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
    probe_reads = []
    zoomed = False
    zoom_intents = []
    probe_open = threading.Event()
    unavailable_intent_probe = threading.Event()
    narrow_check = threading.Event()
    narrow_intent_captured = threading.Event()
    narrow_intent_release = threading.Event()
    narrow_intent_status = []

    def serve(environ, start):
        method, path = environ["REQUEST_METHOD"], environ["PATH_INFO"]
        if method in {"GET", "HEAD"}:
            scoped_probe = (method == "GET" and environ.get("HTTP_AUTHORIZATION") == fixture.studio.credential
                            and environ.get("HTTP_X_CUTLINE_WORKSPACE") == "default"
                            and environ.get("HTTP_X_CUTLINE_REVIEW_SCOPE") == "owner/default")
            if native_actuator is not None and zoomed and scoped_probe and path == intent_path:
                def mark_zoomed_intent(status, response_headers, exc_info=None):
                    zoom_intents.append(int(status.split()[0]))
                    return start(status, response_headers, exc_info)
                return fixture.studio(environ, mark_zoomed_intent)
            if (scoped_probe and probe_open.is_set() and path == intent_path and unavailable_intent_probe.is_set()
                    and probe_reads == [("original", 200), ("intent", 409), ("original", 200)]):
                unavailable_intent_probe.clear()
                probe_reads.append(("intent", 503))
                body = b'{"code":"FIXTURE_INTENT_READ_UNAVAILABLE"}'
                start("503 Service Unavailable", [("Content-Type", "application/json"),
                                                  ("Content-Length", str(len(body)))])
                return [body]
            if scoped_probe and probe_open.is_set() and path in {probe_outcome_path, intent_path}:
                # Forward genuine WSGI reads; keep only the bounded status trace.
                def observed(status, response_headers, exc_info=None):
                    probe_reads.append(("original" if path == probe_outcome_path else "intent",
                                        int(status.split()[0])))
                    return start(status, response_headers, exc_info)
                result = fixture.studio(environ, observed)
                if path == intent_path:
                    return result
                try:
                    body = b"".join(result)
                finally:
                    if hasattr(result, "close"):
                        result.close()
                receipt = json.loads(body)
                assert receipt == {"api_version": issued["api_version"],
                                   "schema_version": "cutline.offline-render-recovery-command.v1",
                                   "run_id": held, "request_id": probe_id,
                                   "scope": {"account_id": "owner", "workspace_id": "default"},
                                   "outcome": "unknown", "provider_dispatch_authorized": False}
                return [body]
            if narrow_check.is_set() and path == intent_path:
                # Witness the exact stock scoped intent read without changing
                # its response or granting another request.
                assert scoped_probe

                def observe_narrow_intent(status, response_headers, exc_info=None):
                    narrow_intent_status.append(int(status.split()[0]))
                    return start(status, response_headers, exc_info)

                response = fixture.studio(environ, observe_narrow_intent)
                try:
                    body = b"".join(response)
                finally:
                    if hasattr(response, "close"):
                        response.close()
                assert narrow_intent_status == [200]
                value = json.loads(body)
                assert value["run_id"] == held and value["scope"] == {"account_id": "owner", "workspace_id": "default"}
                assert value["execution_digest"] == exact["execution_digest"]
                assert value["may_start_paid_work"] is False
                narrow_intent_captured.set()
                assert narrow_intent_release.wait(8), "the native Check response was not released"
                return [body]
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

    stage("BASELINE_BROWSER_FLOW")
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
            if zoomed:
                native_actuator.press(selector)
                return
            _ready_review_target(js, selector)
            element = command(api + "/element", {"using": "css selector", "value": selector})
            identifier = element["element-6066-11e4-a52e-4f735466cecf"]
            command(api + "/element/" + identifier + "/value", {"text": "\ue007"})

        def native_keys(value, *, shift=False):
            actions = [{"type": "keyDown", "value": value}, {"type": "keyUp", "value": value}]
            if shift:
                actions = [{"type": "keyDown", "value": "\ue008"}, *actions,
                           {"type": "keyUp", "value": "\ue008"}]
            command(api + "/actions", {"actions": [{"type": "key", "id": "recovery-reflow-keyboard",
                                                     "actions": actions}]})

        def focused_visible(selector):
            return js("const e=document.querySelector(" + json.dumps(selector) + ");"
                      "if(!e || document.activeElement!==e || !document.hasFocus() || e.disabled"
                      " || e.closest('[hidden]') || !e.matches(':focus-visible')) return false;"
                      "const r=e.getBoundingClientRect();"
                      "return r.width>0 && r.height>0 && r.left>=0 && r.right<=innerWidth"
                      " && r.top>=0 && r.bottom<=innerHeight"
                      " && e.contains(document.elementFromPoint((r.left+r.right)/2,(r.top+r.bottom)/2));")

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
            # Reuse the existing held run and native owner page. Seed a synthetic
            # exact command just for the read-only lost-before-admission case.
            code, _, issued = fixture.call(intent_path, headers=scope_headers)
            assert code == 200 and issued["may_start_paid_work"] is False
            assert issued["scope"] == {"account_id": "owner", "workspace_id": "default"}
            assert issued["run_id"] == held and issued["execution_digest"] == exact["execution_digest"]
            probe_saved = canonical({"api_version": issued["api_version"], "confirmed_offline": True,
                                     "execution_digest": issued["execution_digest"],
                                     "incarnation": issued["incarnation"], "intent": issued["intent"],
                                     "intent_version": issued["schema_version"], "request_id": probe_id})
            js("const key=" + key_json + ";localStorage.setItem(key," + json.dumps(probe_saved) + ");"
               "const set=Storage.prototype.setItem, remove=Storage.prototype.removeItem;"
               "const witness=window.localRecoveryReadWitness={writes:0,stop:()=>{"
               "Storage.prototype.setItem=set;Storage.prototype.removeItem=remove;}};"
               "Storage.prototype.setItem=function(k,...args){if(this===localStorage&&k===key) witness.writes++;"
               "return Reflect.apply(set,this,[k,...args]);};"
               "Storage.prototype.removeItem=function(k,...args){if(this===localStorage&&k===key) witness.writes++;"
               "return Reflect.apply(remove,this,[k,...args]);};")
            try:
                key("#review-refresh")
                waiting("request is saved here")
                assert not js(visible_send) and not requests and not committed and not unexpected
                probe_open.set()
                # The real route refuses a one-attempt held render at this
                # injected fixture cap. Do not change any run/attempt rows.
                with patch("cutline.v3.offline_recovery_commands.MAX_LOCAL_ATTEMPTS", 1):
                    key(check)
                    waiting("No retry is available from this check.")
                assert probe_reads == [("original", 200), ("intent", 409)]
                assert js("return " + text + ".includes('This request is not proven rejected.')")
                assert not js(visible_send) and read_saved() == probe_saved
                unavailable_intent_probe.set()
                key(check)
                waiting("Current local recovery availability could not be checked.")
                assert probe_reads == [("original", 200), ("intent", 409), ("original", 200), ("intent", 503)]
                assert not unavailable_intent_probe.is_set()
                assert js("return " + text + ".includes('This request is not proven rejected.')")
                assert not js(visible_send) and read_saved() == probe_saved
                assert not requests and not committed and not unexpected and not armed.is_set()
                assert finance() == before_finance and graph.completed_assets(held) == sources
                assert js("return window.localRecoveryReadWitness.writes===0")
                print("PASS: ordinary Review keeps the original unknown result and exact saved bytes; "
                      "real scoped 409 hold and scoped second-read transport failure stay distinct, no retry or writes.",
                      flush=True)
            finally:
                probe_open.clear()
                unavailable_intent_probe.clear()
                js("window.localRecoveryReadWitness.stop();delete window.localRecoveryReadWitness;"
                   "localStorage.removeItem(" + key_json + ");")
            assert js("return localStorage.getItem(" + key_json + ")===null")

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
            # One in-place narrow viewport witness; no navigation, re-enrollment,
            # forced focus, or extra command admission. The existing 390px flow
            # resumes unchanged after restoring device metrics.
            cdp("Emulation.setDeviceMetricsOverride", width=320, height=844, deviceScaleFactor=1, mobile=True)
            try:
                _wait(lambda: js("return innerWidth===320 && document.hasFocus()"
                                 " && document.documentElement.scrollWidth<=innerWidth")
                      and js(visible_send), "320px stock opted-in recovery remains visible")
                for _ in range(48):
                    if focused_visible(check):
                        break
                    native_keys("\ue004")  # Tab; Chrome owns focus and scrolling.
                else:
                    raise AssertionError("320px Tab could not reach visible Check local recovery")
                native_keys("\ue004")
                assert focused_visible(send), "320px forward Tab did not reach visible Resume local render"
                native_keys("\ue004", shift=True)
                assert focused_visible(check), "320px reverse Tab did not return to visible Check local recovery"
                assert not requests and not unexpected and not committed and not armed.is_set()
                assert js("return localStorage.getItem(" + key_json + ")===null")
                # Count browser initiations even while the single-threaded WSGI
                # listener is waiting to deliver its genuine first response.
                js("const original=window.fetch, path=" + json.dumps(intent_path) + ";"
                   "const audit=window.narrowRecoveryCheck={attempts:0,stop:()=>{window.fetch=original;}};"
                   "window.fetch=function(input, options){if(input===path&&options?.method==='GET') audit.attempts++;"
                   "return Reflect.apply(original,this,arguments);};")
                narrow_check.set()
                try:
                    native_keys("\ue007")  # Enter on the naturally focused read-only button.
                    _wait(narrow_intent_captured.is_set, "320px Check reached the genuine scoped intent read", seconds=5)
                    assert focused_visible(check), "320px pending Check lost visible keyboard focus"
                    assert js("const e=document.querySelector(" + json.dumps(check) + ");"
                              "return !e.disabled && e.getAttribute('aria-disabled')==='true';")
                    assert not js(visible_send)
                    native_keys("\ue007")
                    native_keys("\ue007")
                    assert js("return window.narrowRecoveryCheck.attempts===1")
                    assert focused_visible(check), "repeated native Check changed focus during the owned read"
                    narrow_intent_release.set()
                    _wait(lambda: narrow_intent_status == [200] and js(visible_send)
                          and js("const e=document.querySelector(" + json.dumps(check) + ");"
                                 "return !e.disabled && !e.hasAttribute('aria-disabled');"),
                          "320px Check released its genuine scoped current intent", seconds=5)
                    assert js("return window.narrowRecoveryCheck.attempts===1")
                finally:
                    narrow_intent_release.set()
                    narrow_check.clear()
                    js("window.narrowRecoveryCheck.stop();delete window.narrowRecoveryCheck;")
                assert focused_visible(check), "320px Check lost visible keyboard focus after the verified read"
                native_keys("\ue004")
                assert focused_visible(send), "320px Tab could not reach Resume after the verified read"
                native_keys("\ue004", shift=True)
                assert focused_visible(check), "320px reverse Tab could not return to Check after the verified read"
                assert narrow_intent_status == [200] and not requests and not unexpected and not committed
                assert not armed.is_set() and js("return localStorage.getItem(" + key_json + ")===null")
                assert finance() == before_finance and graph.completed_assets(held) == sources
                assert js("return innerWidth===320 && document.documentElement.scrollWidth<=innerWidth")
                print("PASS: opted-in 320 CSS px local recovery; native Tab and reverse Tab, "
                      "one read-only Check, visible retained keyboard focus, no command or saved-key write.",
                      flush=True)
            finally:
                cdp("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
            assert js("return innerWidth===390 && document.documentElement.scrollWidth<=innerWidth")
            assert js(visible_send)
            if native_actuator is not None:
                native_actuator.enter_zoom()
                zoomed = True
                stage("NATIVE_NO_PAY_COPY")
                copy = "No new provider request or payment."
                _wait(lambda: js("return " + text + ".includes(" + json.dumps(copy) + ")")
                      and js(visible_send), "scoped no-pay controls ready after zoom reflow", seconds=3)
                assert js("return " + text + ".includes(" + json.dumps(copy) + ")")
                stage("NATIVE_CHECK_FOCUS")
                native_actuator.focus(check, fresh=True)
                stage("NATIVE_FORWARD_TAB")
                native_actuator.key("Tab")
                _wait(lambda: focused_visible(send), "visible Resume receives real forward Tab", seconds=3)
                assert focused_visible(send)
                stage("NATIVE_REVERSE_TAB")
                native_actuator.key("shift+Tab")
                _wait(lambda: focused_visible(check), "visible Check receives real reverse Tab", seconds=3)
                assert focused_visible(check)
                count = len(zoom_intents)
                stage("READ_ONLY_COMMAND_CHECK")
                key(check)
                _wait(lambda: len(zoom_intents) > count and js(visible_send), "read-only Check at native browser zoom")
                assert zoom_intents[count:] == [200]
                assert focused_visible(check) and js("return " + text + ".includes(" + json.dumps(copy) + ")")
                assert not requests and not unexpected and not committed
                assert js("return localStorage.getItem(" + key_json + ")===null")
                assert finance() == before_finance and graph.completed_assets(held) == sources
                native_actuator.verify_zoom()
                print("QA97_RECOVERY_NATIVE_200_READ_ONLY_CHECK", flush=True)
            js("window.fixtureWriteEvents=0;window.addEventListener('storage',e=>{"
               "if(e.key===" + key_json + ")window.fixtureWriteEvents++;});")
            stage("SEND_ONE_LOCAL_COMMAND")
            armed.set()
            key(send)
            waiting("not proven rejected")
            assert len(committed) == 1 and requests == [("POST", command_path)]
            if zoomed:
                native_actuator.verify_zoom()
                print("QA97_RECOVERY_NATIVE_200_SINGLE_LOCAL_COMMAND", flush=True)
            saved = read_saved()
            body = json.loads(saved)
            assert saved == canonical(body)
            assert body["request_id"] == committed[0]["request_id"]
            assert body["execution_digest"] == exact["execution_digest"] and body["incarnation"] == committed[0]["incarnation"]
            assert js("return window.fixtureWriteEvents===0"
                      " && document.activeElement===document.querySelector('#recovery-command-check')")
            outcome_path = command_path + "/" + body["request_id"]
            stage("SAME_SCOPED_RECEIPT")

            # Actual browser reload has no auto-send, no auto-outcome read.
            command(api + "/refresh", {})
            if zoomed:
                native_actuator.verify_zoom()
            else:
                _foreground_review(command, api, js)
            waiting("request is saved here")
            assert not js(visible_send) and read_saved() == saved
            assert requests == [("POST", command_path)]
            key(check)
            waiting("Local recovery was recorded")
            assert not js(visible_send) and read_saved() == saved
            assert requests == [("POST", command_path), ("GET", outcome_path)]

            activate(peer)
            if zoomed:
                native_actuator.enter_zoom()
            _wait(lambda: js("return window.localRecoveryWitness.storage===1"), "trusted sibling-tab storage event")
            assert js("return window.localRecoveryWitness.ownerWrite===localStorage.getItem(" + key_json + ")")
            # Existing focus curtains may clear the sibling's controls; only
            # an explicit scoped refresh and read restore the same receipt.
            if zoomed:
                native_actuator.verify_zoom()
            else:
                _foreground_review(command, api, js)
            key("#review-refresh")
            waiting("request is saved here")
            assert not js(visible_send) and read_saved() == saved
            key(check)
            waiting("Local recovery was recorded")
            assert not js(visible_send) and read_saved() == saved
            assert requests == [("POST", command_path), ("GET", outcome_path), ("GET", outcome_path)]
            assert not unexpected
            if zoomed:
                native_actuator.verify_zoom()
                print("QA97_RECOVERY_NATIVE_200_SAME_RECEIPT", flush=True)

            # Complete the already committed native-browser recovery, not a
            # second command or a separate synthetic run. Prior output and
            # this run's upstream asset revisions must remain unchanged.
            stage("LOCAL_WORKER_VERIFY")
            queued = fixture.call(run_url)[2]
            assert (queued["id"], queued["revision_id"], queued["state"], queued["exports"]) == (
                held, exact["revision_id"], "queued", [])
            assert graph.completed_assets(held) == sources
            worker = WorkspaceWorker(fixture.studio, None, "default", fixture.root)
            authority = fixture.studio.tenants.admission
            worker.set_dispatch_guard(lambda rid, **contract: authority.require_slot(
                None, "default", rid, **contract))
            for _ in range(16):
                if not worker.tick():
                    break
            else:
                raise AssertionError("The existing recovery did not become idle in 16 ticks.")
            status, _, result = fixture.call(run_url)
            assert status == 200 and result["state"] == "review"
            assert (result["id"], result["execution_digest"], result["revision_id"], result["scope"]) == (
                held, exact["execution_digest"], exact["revision_id"], exact["scope"])
            assert result["provider_dispatch_authorized"] is False and result["production_qualified"] is False
            kept = graph.completed_assets(held)
            assert {name: kept.get(name) for name in sources} == sources

            status, _, proof = fixture.call(run_url + "/export-technical-status", headers=scope_headers)
            assert (status, proof["reason"], proof["run_id"], proof["execution_revision_id"]) == (
                200, "VERIFY_PASSED", held, exact["revision_id"])
            current_exports = [assets.get(graph.artifact_for_run(held, logical))
                               for logical in ("_render", "_captions", "_verification")]
            assert {r.revision_id for r in current_exports}.isdisjoint(r.revision_id for r in exports)
            assert {row["revision_id"] for row in result["exports"]} == {r.revision_id for r in current_exports}
            assert proof["evidence"]["render_revision_id"] == current_exports[0].revision_id
            assert proof["evidence"]["verification_revision_id"] == current_exports[2].revision_id
            assert fixture.call(outcome_path, headers=scope_headers)[2] == committed[0]

            def download_exact(run_id, revisions, folder):
                output = home / folder
                output.mkdir(mode=0o700)
                cdp("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(output))
                command(api + "/url", {"url": origin + "/reviews/" + run_id})
                if zoomed:
                    native_actuator.verify_zoom()
                else:
                    _foreground_review(command, api, js)
                _wait(lambda: js("return document.querySelectorAll('#review-downloads a').length===3"
                                 " && !document.querySelector('#review-downloads').closest('[hidden]')"),
                      "native Review offers this run's own verified exports")
                for item, name in zip(revisions[:2], ("video.mp4", "captions.vtt")):
                    selector = (f'#review-downloads a[href^="/api/v3/runs/{run_id}'
                                f'/exports/{item.revision_id}?"]')
                    if zoomed:
                        native_actuator.verify_zoom()
                        native_actuator.press(selector)
                    else:
                        _ready_review_target(js, selector)
                        _click(command, api, selector)
                    received = output / name
                    _wait(lambda: received.is_file() and received.stat().st_size == item.size_bytes,
                          "exact verified " + name, seconds=12)
                    data = received.read_bytes()
                    assert sha256(data).hexdigest() == item.sha256
                    assert (data[4:8] == b"ftyp" if name.endswith(".mp4") else
                            data.startswith(b"WEBVTT") and b" --> " in data)

            stage("KEYBOARD_DOWNLOADS")
            download_exact(held, current_exports, "recovery-own-downloads")
            download_exact(previous, exports, "recovery-prior-downloads")
            if zoomed:
                native_actuator.reset_zoom()
            assert requests == [("POST", command_path), ("GET", outcome_path), ("GET", outcome_path)]
            assert not unexpected

    stage("FINAL_INVARIANTS")
    with graph.tx(False) as cx:
        counts = dict(cx.execute("SELECT kind,count(*) FROM v3_events WHERE run_id=? "
                                "AND kind IN ('resume','local_render_recovery_committed') GROUP BY kind", (held,)))
    assert counts == {"resume": 1, "local_render_recovery_committed": 1}
    with graph.tx(False) as cx:
        render_attempts = cx.execute(
            "SELECT a.state,a.transport,a.receipt,a.asset_revision_id FROM v3_attempts a "
            "JOIN v3_nodes n USING (run_id,node_id) WHERE a.run_id=? AND n.kind='render' ORDER BY a.rowid",
            (held,)).fetchall()
    assert [tuple(row) for row in render_attempts] == [
        ("failed", "local", None, None),
        ("completed", "local", None, current_exports[0].revision_id)]
    assert fixture.call(run_url)[2]["state"] == "review"
    assert fixture.call(prior_url + "/export-technical-status", headers=scope_headers)[2] == old_status[2]
    assert [assets.path(item, verify=True).read_bytes() for item in exports] == retained
    assert finance() == before_finance
    print("PASS: normal scoped Chrome recovery; real lock and sibling storage event, exactly one authorized fixture "
          "command, withheld ACK, reload receipt, own verified export, prior media retained and no spend.", flush=True)
    if zoomed:
        print("QA97_RECOVERY_NATIVE_200_VERIFIED_OWN_AND_PRIOR_EXPORTS", flush=True)
    print(f"Focused recovery: held Worker, native interactions and teardown in {time.monotonic() - timing:.1f}s",
          flush=True)
