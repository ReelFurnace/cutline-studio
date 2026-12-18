"""Real browser + authenticated, read-only loopback Studio with synthetic saved runs.

The baseline uses saved synthetic state. The ordinary export check also runs the
real offline worker and downloads its verified media. Neither uses a provider
or evaluates creative quality.
"""
import base64
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.request import build_opener, ProxyHandler, Request
from wsgiref.simple_server import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from cutline.db import Store
from cutline.server import Studio, Quiet
from cutline.v3.caption_hold import SpeechWindowEvidence
from cutline.v3.execution import TrustedScope, canonical
from cutline.v3.registry import offline_profiles
from cutline.v3.speech_execution import compile_pinned_speech
from cutline.v3.store import V3Store
from test_v3_pinned_caption_alignment import CASE as PINNED_AUDIO, scene
from test_v3_routes import V3Routes
from settings_key_feedback_browser import check_key_feedback, check_lifecycle
from director_brief_browser import check_director_brief
from workspace_names_browser import check_workspace_names, prepare_local_cert
from repair_workbench_browser import check_repair_workbench
from review_export_browser import check_owner_export
from quiet_join_review_browser import check_quiet_join_review
from normalization_review_browser import check_normalization_review


def seed(f):
    plan = f.plan()
    status, _, result = f.admit(plan)
    assert status == 201, (status, result)
    held = result["id"]
    with f.root.tx() as cx:
        cx.execute("UPDATE v3_runs SET state='hold',public_error='Saved input missing' WHERE id=?", (held,))
        cx.execute("UPDATE v3_nodes SET state='failed',reason='Local audio unavailable' "
                   "WHERE run_id=? AND node_id='silence:quiet'", (held,))
    # This is a presentation fixture, not source-evidence creation by the
    # graph worker. The real worker/WSGI hold contract is tested separately.
    audio = (PINNED_AUDIO[0], (*PINNED_AUDIO[1][:3], 74), (*PINNED_AUDIO[2][:3], 76))
    scope = TrustedScope("owner", "default")
    compiled = compile_pinned_speech(canonical(scene(audio, four=False)), capabilities=offline_profiles(),
                                     scope=scope, caption_evidence=True)
    assert compiled.valid, compiled.issues
    graph = V3Store(f.root, scope)
    speech_held = graph.create(compiled.revision, request_id="browser-speech-hold")
    window = SpeechWindowEvidence("voice_placement", "voice", "asset_" + "0"*32, "1"*64, "2"*64, 74, 39600, 16000)
    code = window.code()
    assert code == "SPEECH_WINDOW_SHORT"
    with graph.tx() as cx:
        cx.execute("UPDATE v3_runs SET state='hold',public_error=? WHERE id=?",
                   (window.public_message(code), speech_held))
        cx.execute("UPDATE v3_nodes SET state='failed',reason=? WHERE node_id='compile:timeline' AND run_id=?",
                   (f"{code}: A local node stopped. Saved inputs were kept; review the issue before resuming.", speech_held))
    future = f.archive_fixture(plan, lambda d: d.update(schema_version="fixture.execution.future"))
    legacy = f.root.create("Legacy saved browser fixture", "Kore", "fixture", 0)
    with f.root.tx() as cx:
        cx.execute("UPDATE runs SET state='hold',public_error='Original saved hold' WHERE id=?", (legacy,))
    return held, speech_held, future, legacy


def run(evidence_dir=None):
    if os.geteuid() == 0 or {name for _,name in socket.if_nameindex()} != {"lo"}:
        raise RuntimeError("Requires a non-root user inside a loopback-only network namespace.")
    chrome, driver = shutil.which("google-chrome"), shutil.which("chromedriver")
    if not chrome or not driver:
        raise RuntimeError("Preinstalled Google Chrome and ChromeDriver are required; no download or skip.")
    with ExitStack() as stack:
        home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {"CUTLINE_V3_OFFLINE":"1","CUTLINE_V3_REVIEW_UI":"1",
            "CUTLINE_ENABLE_LIVE":"0","HOME":str(home),"PATH":os.defpath,"LANG":"C.UTF-8"}, clear=True))
        f = V3Routes()
        f.root = Store(home / "data")
        f.studio = Studio(f.root, "browser-fixture")
        f.auth = "Basic " + base64.b64encode(b"owner:browser-fixture").decode()
        assert f.studio.worker is None and f.studio.supervisor is None
        writes = []
        def app(e, start):
            if e["REQUEST_METHOD"] not in {"GET", "HEAD"}:
                writes.append(e["PATH_INFO"])
                start("405 Method Not Allowed", [("Content-Length","0")])
                return [b""]
            return f.studio(e, start)
        server = stack.enter_context(make_server("127.0.0.1", 0, app, handler_class=Quiet))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(server.shutdown)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        prepare_local_cert(home)
        process = subprocess.Popen([driver, "--port="+str(port)])
        stack.callback(lambda: (process.terminate(), process.wait(timeout=5)))
        origin = "http://127.0.0.1:"+str(server.server_port)
        opener = build_opener(ProxyHandler({}))
        def command(path, data=None, method=None):
            raw = None if data is None else json.dumps(data).encode()
            req = Request("http://127.0.0.1:"+str(port)+path, data=raw, method=method,
                          headers={"Content-Type":"application/json"})
            with opener.open(req, timeout=15) as r:
                return json.load(r)["value"]
        for _ in range(50):
            try:
                if command("/status")["ready"]:
                    break
            except OSError:
                time.sleep(.1)
        session = command("/session", {"capabilities":{"alwaysMatch":{"browserName":"chrome",
            "goog:chromeOptions":{"binary":chrome,"args":["--headless=new","--disable-background-networking",
                "--disable-sync","--no-first-run","--user-data-dir="+str(home/"profile")]}}}})
        print("Actual Google Chrome:", session["capabilities"]["browserVersion"], flush=True)
        api = "/session/" + session["sessionId"]
        stack.callback(lambda: command(api, method="DELETE"))
        def cdp(cmd, **params):
            return command(api+"/goog/cdp/execute", {"cmd":cmd,"params":params})
        cdp("Network.enable")
        cdp("Network.setExtraHTTPHeaders", headers={"Authorization":f.auth})
        def js(source):
            return command(api+"/execute/sync", {"script":source,"args":[]})
        def page(path, width, expression):
            cdp("Emulation.setDeviceMetricsOverride", width=width,height=844,deviceScaleFactor=1,mobile=width < 768)
            command(api+"/url", {"url":origin+path})
            for _ in range(60):
                if js("return Boolean("+expression+")"):
                    break
                time.sleep(.1)
            else:
                raise AssertionError((width,path,js("return document.body.innerText.slice(0,1200)")))
            assert js("return innerWidth") == width
            assert js("return document.documentElement.scrollWidth <= innerWidth"), (width,path,"overflow")
        widths = (320,390)
        for width in widths:
            page("/reviews", width, "document.querySelector('#review-runs')?.innerText.includes('No saved videos')")
        held, speech_held, future, legacy = seed(f)
        for width in widths:
            page("/reviews/"+held,width,"document.querySelector('#review-run-hold')?.innerText.includes('Saved input missing')")
            js("document.querySelector('.review-run-details summary').click()")
            assert js("return document.querySelector('#review-scenes').innerText.includes('scene_0 · shot_1')")
            assert js("return document.querySelector('#review-steps').innerText.includes('failed · Local audio unavailable')")
            assert js("return document.querySelector('#review-audio').innerText.includes('quiet · quiet_placement')")
            assert js("return document.querySelector('#review-start').disabled && !document.querySelector('#review-video').currentSrc")
            assert js("return document.documentElement.scrollWidth <= innerWidth")
            page("/reviews/"+speech_held,width,
                 "document.querySelector('#review-run-hold')?.innerText.includes('8.333 ms too short')")
            assert js("return document.querySelector('#review-run-hold').getAttribute('role') === 'status'")
            assert js("return document.querySelector('#review-run-hold').innerText.includes('needs 75 frames at 30 fps')")
            assert js("return document.querySelector('#review-start').disabled && !document.querySelector('#review-video').currentSrc")
            page("/reviews/"+future,width,"document.querySelector('#review-error')?.innerText.includes('compatible version')")
            assert js("return document.querySelector('#review-start').disabled")
            page("/runs/"+legacy,width,"document.querySelector('#run-detail')?.innerText.includes('Original saved hold')")
        assert not writes, writes
        print("PASS: 10 real Chrome visits at 320/390 CSS pixels; empty, partially populated/held, typed speech hold, "
              "unsupported revision, and legacy. No HTTP mutations or external interfaces.")
        # The archived/read-only baseline deliberately seeds incomplete saved
        # records. Do not mix it with real shared-queue admission.
        command(api+"/url", {"url": "about:blank"})
        f = V3Routes()
        f.root = Store(home / "ordinary-export-data")
        f.studio = Studio(f.root, "browser-fixture")
        f.auth = f.studio.credential
        assert f.studio.worker is None and f.studio.supervisor is None
        check_owner_export(f, command, api, cdp, js, home, page)
        assert not writes, writes
        check_workspace_names(command, api, cdp, js, home)
        check_key_feedback(command,api,cdp,js)
        check_lifecycle(command,api,cdp,js)
        check_director_brief(command, api, cdp, js, home, evidence_dir)
        check_repair_workbench(command, api, cdp, js, home)
        check_normalization_review(command, api, cdp, js, home)
        check_quiet_join_review(command, api, cdp, js, home)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        run()
    elif sys.argv[1:2] == ["--director-evidence"] and len(sys.argv) == 3:
        evidence_dir = Path(sys.argv[2])
        if evidence_dir.is_symlink() or not evidence_dir.is_dir() or any(evidence_dir.iterdir()):
            raise SystemExit("Provide an empty normal directory for synthetic browser screenshots.")
        run(evidence_dir.resolve(strict=True))
    else:
        raise SystemExit("Usage: saved_reader_browser.py [--director-evidence DIRECTORY]")
