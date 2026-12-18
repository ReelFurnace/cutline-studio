"""Accessible browser smoke against the real private Studio authoring boundary."""
import json
import os
from pathlib import Path
import threading
import time
from unittest.mock import patch
from wsgiref.simple_server import make_server

from cutline.db import Store
from cutline.server import Quiet, Studio
from tools.v3_render_fixture import fixture_manifest
from test_v3_continuity import entity_records


def check_repair_workbench(command, api, cdp, js, home):
    with patch.dict(os.environ, {"CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1",
            "CUTLINE_V3_REPAIR_SELECTION": "1", "CUTLINE_V3_LONG_SILENT_RENDER": "1", "CUTLINE_ENABLE_LIVE": "0"}):
        storage = Store(Path(home) / "repair-browser")
        studio = Studio(storage, "private-repair-browser-fixture")
        writes = []
        def app(env, start):
            if env["REQUEST_METHOD"] == "POST":
                writes.append(env["PATH_INFO"])
            return studio(env, start)

        with make_server("127.0.0.1", 0, app, handler_class=Quiet) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                cdp("Network.setExtraHTTPHeaders", headers={"Authorization": studio.credential})
                origin = "http://127.0.0.1:" + str(server.server_port)
                def wait(expression):
                    for _ in range(60):
                        if js("return Boolean(" + expression + ")"):
                            return
                        time.sleep(.1)
                    raise AssertionError((expression, js("return document.body.innerText.slice(-1500)")))

                for width in (320, 390):
                    cdp("Emulation.setDeviceMetricsOverride", width=width, height=844, deviceScaleFactor=1, mobile=True)
                    command(api+"/url", {"url": origin+"/reviews"})
                    wait("document.getElementById('repair-workbench').offsetHeight > 0")
                    assert js("return document.documentElement.scrollWidth <= innerWidth")
                    assert js("return document.querySelector('label[for=repair-manifest]').innerText.includes('manifest')")
                    assert js("return document.querySelector('label[for=repair-entities]').innerText.includes('Entity')")
                    assert js("return document.getElementById('repair-status').getAttribute('role') === 'status'")
                assert not writes
                studio.v3_repair_selection_enabled = False
                command(api+"/url", {"url": origin+"/reviews"})
                wait("document.getElementById('review-status').innerText.includes('Saved video list checked.')")
                assert js("return document.getElementById('repair-workbench').hidden")
                studio.v3_repair_selection_enabled = True
                command(api+"/url", {"url": origin+"/reviews"})
                wait("document.getElementById('repair-workbench').offsetHeight > 0")
                entities = entity_records()
                for row in entities:
                    row["reference_requirement"] = "optional"
                js("document.getElementById('repair-manifest').value=" + json.dumps(json.dumps(fixture_manifest(2))) +
                   ";document.getElementById('repair-entities').value=" + json.dumps(json.dumps(entities)) +
                   ";document.getElementById('repair-author-confirm').click();" +
                   "document.getElementById('repair-author-save').click();")
                wait("document.getElementById('repair-status').innerText.startsWith('Offline binding saved.')")
                assert writes == ["/api/v3/repair-workbench/bindings"], writes
                assert js("return document.getElementById('repair-queue').disabled")
                with storage.tx(False) as cx:
                    assert cx.execute("SELECT count(*) FROM v3_runs").fetchone()[0] == 0
                js("document.getElementById('repair-queue-confirm').click();document.getElementById('repair-queue').click();")
                wait("document.getElementById('repair-status').innerText.startsWith('Local test queued.')")
                assert len(writes) == 2 and writes[1].startswith("/api/v3/continuity-bindings/")
                assert js("return document.querySelector('#repair-run-link a').textContent === 'Open offline video run'")
                with storage.tx(False) as cx:
                    assert cx.execute("SELECT count(*) FROM v3_runs").fetchone()[0] == 1
                    assert cx.execute("SELECT count(*) FROM v3_events WHERE kind='continuity_origin_v1'").fetchone()[0] == 1
                    assert cx.execute("SELECT count(*) FROM budget_records").fetchone()[0] == 0
                    assert cx.execute("SELECT count(*) FROM v3_attempts").fetchone()[0] == 0
                wait("document.getElementById('long-silent-workbench').offsetHeight > 0")
                assert js("return document.documentElement.scrollWidth <= innerWidth")
                js("document.getElementById('long-silent-preview').click()")
                wait("document.getElementById('long-silent-status').innerText.includes('1830 frames (61.000 s)')")
                assert writes[-1] == "/api/v3/plans" and len(writes) == 3
                assert js("return document.getElementById('long-silent-queue').disabled")
                with storage.tx(False) as cx:
                    assert cx.execute("SELECT count(*) FROM v3_runs").fetchone()[0] == 1
                print("PASS: real browser private long-silence preview shows 1830 frames and does not queue without explicit consent.", flush=True)
                print("PASS: private repair workbench is readable at 320/390 CSS pixels; saves a real offline binding "
                      "and waits for explicit queue consent; one bound local run, no retry or spend.", flush=True)
            finally:
                server.shutdown()
                thread.join(timeout=5)
