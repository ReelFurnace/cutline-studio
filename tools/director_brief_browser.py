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
    with patch.dict(os.environ, {"CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_DIRECTOR_JOURNAL": "1",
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
