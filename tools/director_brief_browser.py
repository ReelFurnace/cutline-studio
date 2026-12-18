"""Private imported-plan authoring via native Chrome and genuine WSGI only."""
import json
import os
from pathlib import Path
from threading import Thread
import time
from unittest.mock import patch
from wsgiref.simple_server import make_server

from cutline.db import Store
from cutline.server import Quiet, Studio
from cutline.v3.execution import TrustedScope
from cutline.v3.store import V3Store


def check_director_brief(command, api, cdp, js, home):
    packet = json.loads((Path(__file__).resolve().parents[1] /
                         "tests/fixtures/v3_director/corpus.json").read_text())
    cases = {case["id"]: case for case in packet["cases"]}
    root = Store(home / "director-brief-data")
    with patch.dict(os.environ, {"CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_DIRECTOR_JOURNAL": "1", "CUTLINE_V3_REVIEW_UI": "1",
                                 "CUTLINE_ENABLE_LIVE": "0", "CUTLINE_PUBLIC_ACCOUNTS": "0"}):
        studio = Studio(root, "offline-director-browser-fixture")
    assert studio.v3_director_journal_enabled and studio.worker is None and studio.supervisor is None
    writes = []
    import_paths = {"/api/v3/director/contexts", "/api/v3/director/jobs"}

    def application(environ, respond):
        method, path = environ["REQUEST_METHOD"], environ["PATH_INFO"]
        if method not in {"GET", "HEAD"}:
            writes.append((method, path))
            if method != "POST" or path not in import_paths:
                respond("405 Method Not Allowed", [("Content-Length", "0")])
                return [b""]
        return studio(environ, respond)

    def wait(expression):
        end = time.monotonic() + 7
        while time.monotonic() < end:
            if js("return Boolean(" + expression + ")"):
                return
            time.sleep(.05)
        raise AssertionError((expression, js("return document.body.innerText.slice(0, 1600)")))

    def key(value):
        command(api + "/actions", {"actions": [{"type": "key", "id": "director-brief-keyboard",
            "actions": [{"type": "keyDown", "value": value}, {"type": "keyUp", "value": value}]}]})

    def tab_to(name):
        for _ in range(75):
            if js("return document.activeElement.id === " + json.dumps("director-" + name)):
                return
            key("\ue004")
        raise AssertionError("Director keyboard target unreachable: " + name)

    def field_values(case, budget):
        brief = case["brief"]
        return {"brief": brief["brief"], "genre": brief["genre"], "audience": brief["audience"],
                "narration": brief["narration"], "factual": brief["factual_mode"],
                "target": str(brief["duration_policy"]["target_frames"] // 30),
                "maximum": str(brief["duration_policy"]["maximum_frames"] // 30),
                "minimum-mode": "off", "minimum": "", "quote-cap": budget,
                "sources": json.dumps(brief["sources"]), "modes": json.dumps(brief["required_video_modes"]),
                "response": json.dumps(case["candidate"])}

    with make_server("127.0.0.1", 0, application, handler_class=Quiet) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            cdp("Network.clearBrowserCookies")
            cdp("Network.setExtraHTTPHeaders", headers={"Authorization": studio.credential})
            cdp("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
            for index, (width, case_id, shots) in enumerate(((320, "silent_window_30", 2),
                    (390, "science_prism_30", 4), (1440, "science_water_cycle_30", 7))):
                cdp("Emulation.setDeviceMetricsOverride", width=width, height=844, deviceScaleFactor=1, mobile=width < 500)
                command(api + "/url", {"url": f"http://127.0.0.1:{server.server_port}/director"})
                wait("document.querySelector('#director-import-save')?.disabled === false")
                assert js("return innerWidth") == width
                assert js("return document.documentElement.scrollWidth <= innerWidth")
                values = field_values(cases[case_id], "0.001" if index == 0 else "5.07")
                js("""for (const [name,value] of Object.entries(VALUES)) {
                    const field=document.getElementById("director-"+name);
                    field.value=value;
                    field.dispatchEvent(new Event("change",{bubbles:true}));
                }""".replace("VALUES", json.dumps(values)))
                assert js("return document.getElementById('director-minimum').disabled")
                if index == 0:
                    tab_to("minimum-mode")
                    key("\ue015")
                    wait("document.getElementById('director-minimum-mode').value === 'on'")
                    key("\ue004")
                    assert js("return document.activeElement.id === 'director-minimum'")
                    # Turn the minimum off from the keyboard, then attempt invalid cost.
                    # Shift+Tab uses both keys in one WebDriver action.
                    command(api + "/actions", {"actions": [{"type": "key", "id": "director-brief-keyboard", "actions": [
                        {"type": "keyDown", "value": "\ue008"}, {"type": "keyDown", "value": "\ue004"},
                        {"type": "keyUp", "value": "\ue004"}, {"type": "keyUp", "value": "\ue008"}]}]})
                    assert js("return document.activeElement.id === 'director-minimum-mode'")
                    key("\ue013")
                    wait("document.getElementById('director-minimum').disabled")
                    tab_to("import-save")
                    key("\ue007")
                    wait("document.getElementById('director-error').textContent.includes('Nothing was sent')")
                    assert js("return document.activeElement.id === 'director-error'")
                    assert not writes
                    js("document.getElementById('director-quote-cap').value='5.07'")
                tab_to("import-save")
                key("\ue007")
                wait("document.getElementById('director-state').textContent.includes('valid_draft') && "
                     "document.getElementById('director-state').textContent.includes('" + str(shots) + " shots') && "
                     "document.activeElement.id === 'director-state-title'")
                assert js("return document.getElementById('director-shots').children.length") == shots
                assert js("return document.getElementById('director-state').textContent.includes('900 frames')")
                assert js("return document.getElementById('director-state').textContent.includes('$5.07 USD · not spending approval')")
                assert js("return document.getElementById('director-admit').disabled")
                assert js("return document.getElementById('director-audio').textContent.includes('Intentional silence')")
                assert js("return document.documentElement.scrollWidth <= innerWidth")
                assert writes == [("POST", "/api/v3/director/contexts"), ("POST", "/api/v3/director/jobs")] * (index + 1), writes
            check_create_handoff(command, api, cdp, js, wait, key, studio, server.server_port, writes)
            scope = TrustedScope("owner", "default")
            with V3Store(root, scope).tx(False) as con:
                for table in ("v3_runs", "budget_records"):
                    assert con.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0
            print("PASS: private Director authoring at 320/390/1440 CSS px; native keyboard and focused validation; "
                  "2/4/7 actual 900-frame imports; exact non-authorizing input; zero render or spending records.", flush=True)
        finally:
            cdp("Emulation.setEmulatedMedia", features=[])
            command(api + "/url", {"url": "about:blank"})
            server.shutdown()
            thread.join(timeout=5)


def check_create_handoff(command, api, cdp, js, wait, key, studio, port, writes):
    """Exercise two real tabs with copied session envelopes against one lease."""
    origin = f"http://127.0.0.1:{port}"
    token_key = "cutline.plan-handoff.input.v1:owner/default"
    ledger_key = "cutline.plan-handoff.leases.v1"
    status = "document.getElementById('director-create-handoff-status').textContent"
    brief_base = "Carry this synthetic private brief, not a key or authorization."
    current_input = brief_base
    previous = list(writes)
    first = command(api + "/window")

    def activate(handle):
        command(api + "/window", {"handle": handle})
        cdp("Network.enable")
        cdp("Network.setExtraHTTPHeaders", headers={"Authorization": studio.credential})

    def tab_to_id(element):
        for _ in range(75):
            if js("return document.activeElement.id === " + json.dumps(element)):
                return
            key("\ue004")
        raise AssertionError("Handoff control not keyboard reachable: " + element)

    def stage(suffix):
        nonlocal current_input
        current_input = brief_base + " " + suffix
        cdp("Emulation.setDeviceMetricsOverride", width=390,height=844,deviceScaleFactor=1,mobile=True)
        command(api+"/url", {"url": origin + "/create"})
        wait("document.querySelector('#create-brief-handoff-start')?.disabled === false")
        assert js("return document.getElementById('queue').disabled")
        js("document.getElementById('topic').value=" + json.dumps(current_input))
        tab_to_id("create-brief-handoff-start")
        key("\ue007")
        wait("location.pathname === '/director' && document.querySelector('#director-create-handoff-apply')?.disabled === false")
        url = js("return location.href")
        assert current_input not in url and "synthetic" not in url and "#create-brief=" in url
        assert js("return document.getElementById('director-brief').value") != current_input
        assert current_input not in js("return localStorage.getItem(" + json.dumps(ledger_key) + ")")
        return url

    def apply():
        tab_to_id("director-create-handoff-apply")
        key("\ue007")

    target = stage("first")
    # Pending imports are authoritative, even with a valid handoff present.
    old = js("return sessionStorage.getItem('cutline.director-ui.v1:owner/default')")
    restore = json.loads(old)
    restore["pending"] = {"kind": "context", "path": "/api/v3/director/contexts",
        "body": json.dumps({"api_version":"cutline.api.v3","request_id":"existing-context","sources":[]}),
        "continuation": {"request_id":"existing-job","mode":"offline_import","responses":["retained pending input"]}}
    retained = json.dumps(restore)
    js("sessionStorage.setItem('cutline.director-ui.v1:owner/default'," + json.dumps(retained) + ")")
    command(api+"/refresh", {})
    wait("document.querySelector('#director-pending')?.hidden === false && !document.getElementById('director-import-fields').disabled")
    assert js("return document.getElementById('director-create-handoff-apply').disabled")
    after_pending = json.loads(js("return sessionStorage.getItem('cutline.director-ui.v1:owner/default')"))
    assert after_pending["pending"] == restore["pending"]
    js("sessionStorage.setItem('cutline.director-ui.v1:owner/default'," + json.dumps(old) + ")")
    command(api+"/refresh", {})
    wait("document.querySelector('#director-create-handoff-apply')?.disabled === false")
    apply()
    wait("document.getElementById('director-brief').value === " + json.dumps(current_input))
    assert js("return document.activeElement.id") == "director-brief"
    assert js("return document.getElementById('director-create-handoff').hidden")
    target = stage("race")
    copied = js("return sessionStorage.getItem(" + json.dumps(token_key) + ")")
    assert json.loads(copied)["brief"] == current_input
    # New WebDriver tab has its own sessionStorage. Reproduce a duplicate tab
    # by copying only the synthetic handoff envelope into it.
    second = command(api + "/window/new", {"type": "tab"})["handle"]
    try:
        activate(second)
        command(api+"/url", {"url": target})
        wait("document.querySelector('#director-create-handoff-apply')?.disabled === false")
        js("sessionStorage.setItem(" + json.dumps(token_key) + "," + json.dumps(copied) + ")")
        activate(first)
        js("""navigator.locks.request('cutline.plan-handoff.v1', () => new Promise(resolve => {
            window.releaseHandoffTestLock=resolve;
        }));""")
        wait("typeof window.releaseHandoffTestLock === 'function'")
        # Compete in the shipped helper itself. UI refresh from shifting window
        # focus is exercised separately, not allowed to serialize this race.
        race = """const h=window.CutlinePlanHandoff, token=h.nonce(location.pathname,location.hash);
            window.race={state:'waiting'};
            h.apply('default',token,()=>true,brief=>{window.race={state:'used',brief}})
             .catch(()=>{window.race={state:'rejected'}});"""
        js(race)
        wait("window.race?.state === 'waiting'")
        activate(second)
        js(race)
        wait("window.race?.state === 'waiting'")
        activate(first)
        js("window.releaseHandoffTestLock()")
        outcomes = []
        for handle in (first, second):
            activate(handle)
            wait("['used','rejected'].includes(window.race?.state)")
            result = js("return window.race")
            if result["state"] == "used":
                assert result["brief"] == current_input
            outcomes.append(result["state"] == "used")
        assert outcomes.count(True) == 1, outcomes
    finally:
        activate(second)
        command(api + "/window", method="DELETE")
        activate(first)

    stage("scope check")
    # Prove native keyboard access while the original scope is still live.
    tab_to_id("director-create-handoff-apply")
    assert js("return document.activeElement.id === 'director-create-handoff-apply'")
    other = studio.workspaces.create("Synthetic handoff alternate")
    installed = cdp("Network.setCookie", url=origin, name="reelfurnace-workspace",
                    value=other, path="/", httpOnly=True)
    assert installed.get("success", True)
    # Do not Tab into a control already withdrawn by a scoped reread.
    ready = "document.activeElement.id === 'director-create-handoff-apply' && !document.activeElement.disabled"
    if js("return " + ready):
        key("\ue007")
    wait("(" + status + ".includes('no longer safe')) || "
         "(document.getElementById('director-create-handoff').hidden && "
         "document.getElementById('director-status').textContent.includes('account or workspace changed'))")
    assert js("return document.getElementById('director-brief').value") != current_input
    cdp("Network.clearBrowserCookies")
    assert writes == previous, writes
    print("PASS: actual Create→Plan Review keyboard handoff, no automatic apply, pending command retained, "
          "two-tab simultaneous single-use lease, stale workspace refusal, and zero HTTP writes.", flush=True)
