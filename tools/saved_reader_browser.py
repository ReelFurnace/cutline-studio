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
import re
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
from workspace_names_browser import check_create_receipt_read, check_workspace_names, prepare_local_cert
from repair_workbench_browser import check_repair_workbench
from review_export_browser import ExportDownloadWitness, check_owner_export, _click, _foreground_review, _ready_review_target, _wait
from library_export_browser import check_older_library_export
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


def check_exact_library_selection(fixture, command, api, js, page, origin, record):
    from cutline.v3.library_export_selection import recent_library_export_binding

    binding = recent_library_export_binding(fixture.root, TrustedScope("owner", "default"))
    assert binding is not None, "missing ordinary fixture export"
    run, pin = binding["run_id"], binding["selection_digest"]
    shell = "/library/review/" + run
    selection = "/api/v3/runs/" + run + "/library-export-selection"
    ready = "document.querySelector('#library li a') || document.querySelector('#library .collection-empty')"
    button = "#library-selection-open"
    status = "document.querySelector('#library-selection-review')?.textContent"
    events = []

    def watcher(environ, start):
        path = environ["PATH_INFO"]
        query = environ["QUERY_STRING"]
        mode = environ["REQUEST_METHOD"]
        if path == shell:
            kind = "NONCE" if (re.fullmatch(r"handoff=[a-f0-9-]{36}", query) and pin not in query) else (
                "CLEAN" if not query else "UNEXPECTED_QUERY")
        elif path == selection:
            kind = "EXACT" if (mode == "GET" and not query
                and environ.get("HTTP_X_CUTLINE_LIBRARY_SELECTION") == pin
                and environ.get("HTTP_X_CUTLINE_WORKSPACE") == "default"
                and environ.get("HTTP_X_CUTLINE_REVIEW_SCOPE") == "owner/default") else "UNEXPECTED_SELECTION"
        elif (path.startswith(("/reviews", "/api/v3/runs/"))
                or (path.startswith("/api/runs/") and path.endswith(("/video", "/captions")))):
            kind = "ORDINARY_OR_MEDIA"
        else:
            return start

        def observed(status, headers, exc_info=None):
            result = start(status, headers, exc_info)
            if len(events) < 20:
                events.append((kind, int(status.split()[0])))
            else:
                events[-1] = ("CAPPED", 0)
            return result

        return observed

    def database():
        with fixture.root.tx(False) as cx:
            assert not cx.execute("SELECT count(*) FROM budget_records").fetchone()[0]
            assert not cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0]
            return tuple(cx.iterdump())

    def open_card():
        if not js("return document.hasFocus()"):
            _click(command, api, ".page-heading h1")
        _ready_review_target(js, button)
        _click(command, api, button)

    def safe_shell():
        assert js("return innerWidth===390 && location.origin===" + json.dumps(origin)
                  + " && location.pathname===" + json.dumps(shell) + " && !location.search && !location.hash"
                  " && !document.querySelector('video,a[href^=\"/reviews/\"],a[href*=\"/exports/\"],form,button')")

    def settle(phrase):
        _wait(lambda: js("return (" + status + " || '').includes(" + json.dumps(phrase) + ")"),
              "scoped Library selection terminal status")
        safe_shell()

    previous = database()
    record[0] = watcher
    try:
        page("/library", 390, ready)
        assert js("return !document.querySelector('#library-selection-open')")
        with patch.dict(os.environ, {"CUTLINE_V3_LIBRARY_EXPORT_SELECTION": "1"}):
            page(shell, 390, status)
            settle("could not be checked")
            assert events == [("CLEAN", 200)], "direct shell must hold without a metadata read"
            page("/library", 390, "document.querySelector('#library-selection-open:not([disabled])')")
            open_card()
            settle("The exact saved revision was verified")
            assert events == [("CLEAN", 200), ("NONCE", 200), ("EXACT", 200)], "one exact metadata GET only"
            command(api + "/refresh", {})
            settle("could not be checked")
            assert events == [("CLEAN", 200), ("NONCE", 200), ("EXACT", 200), ("CLEAN", 200)], "reload cannot repeat lookup"
            page("/library", 390, "document.querySelector('#library-selection-open:not([disabled])')")
            assert database() == previous, "private selection must not change fixture DB"
            # Change only disposable fixture state after the real issued card
            # has loaded. No browser or app mutation is authorized.
            with fixture.root.tx() as cx:
                assert cx.execute("UPDATE v3_runs SET state='hold' WHERE id=? AND state='review'", (run,)).rowcount == 1
            try:
                held = database()
                open_card()
                settle("could not be checked")
                assert events == [("CLEAN", 200), ("NONCE", 200), ("EXACT", 200), ("CLEAN", 200),
                                  ("NONCE", 200), ("EXACT", 409)], "held prior card must not open a different export"
                assert database() == held, "held selection must not change fixture DB"
            finally:
                with fixture.root.tx() as cx:
                    assert cx.execute("UPDATE v3_runs SET state='review' WHERE id=? AND state='hold'", (run,)).rowcount == 1
        assert database() == previous, "fixture state restoration did not match"
    finally:
        record[0] = None
    print("PASS: native exact Library metadata at 390 CSS px; header-only pin, direct/reload/held refusal, "
          "no fallback, media or app writes.", flush=True)
    with patch.dict(os.environ, {"CUTLINE_V3_LIBRARY_EXPORT_SELECTION": "1",
                                 "CUTLINE_V3_LIBRARY_EXPORT_PLAYBACK": "1"}):
        page("/library", 390, "document.querySelector('#library-selection-open:not([disabled])')")
        open_card()
        _wait(lambda: js("return document.querySelector('video')?.readyState >= 1"), "exact Library MP4 metadata")
        assert js("return document.querySelector('video').duration > 2")
        js("const p = document.querySelector('video'); p.textTracks[0].mode = 'showing'; p.currentTime = 1.5")
        _wait(lambda: js("const p = document.querySelector('video');"
                         "return p && !p.seeking && Math.abs(p.currentTime-1.5)<0.25 && "
                         "p.readyState>=2 && p.querySelector('track').readyState===2"), "native Library seek and captions")
        assert js("const p = document.querySelector('video'); return p.textTracks[0].cues.length > 0")
        assert js("return document.querySelectorAll('a[href*=\"/library-export-media/\"]').length === 2")
        command(api + "/refresh", {})
        settle("could not be checked")
    with patch.dict(os.environ, {"CUTLINE_V3_LIBRARY_EXPORT_SELECTION": "1",
                                 "CUTLINE_V3_LIBRARY_V3_INVENTORY": "1"}):
        pick = "#library-v3-rows button"
        page("/library", 390, "document.querySelector('#library-v3-rows button')")
        assert js("return !document.querySelector('#library-selection-open')")
        _ready_review_target(js, pick)
        _click(command, api, pick)
        settle("The exact saved revision was verified")
    assert database() == previous, "Library playback must not change fixture DB"
    print("PASS: native exact Library playback and seek, saved captions and protected download links; no writes.", flush=True)


def run(evidence_dir=None, *, local_recovery_only=False):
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
        export_download = ExportDownloadWitness()
        selection_watch = [None]
        def app(e, start):
            if e["REQUEST_METHOD"] not in {"GET", "HEAD"}:
                writes.append(e["PATH_INFO"])
                start("405 Method Not Allowed", [("Content-Length","0")])
                return [b""]
            watch = selection_watch[0]
            observed = watch(e, start) if watch is not None else start
            return f.studio(e, export_download.observe(e, observed))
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
        if local_recovery_only:
            from local_recovery_browser import check_local_recovery
            from review_export_browser import prepare_owner_export

            phase = time.monotonic()
            previous, _, _, _ = prepare_owner_export(f, home, shots=2)
            print(f"Focused recovery: verified the two-shot prior export in {time.monotonic() - phase:.1f}s",
                  flush=True)
            check_local_recovery(f, previous, command, api, cdp, js, home)
            assert not writes, writes
            return
        widths = (320,390)
        for width in widths:
            page("/reviews", width, "document.querySelector('#review-runs')?.innerText.includes('No saved videos')")
        held, speech_held, future, legacy = seed(f)
        for width in widths:
            page("/reviews/"+held,width,"document.querySelector('#review-run-hold')?.innerText.includes('Saved input missing')")
            _foreground_review(command, api, js)
            _wait(lambda: js("return !document.querySelector('#review-scoped-content').hidden"),
                  "held Review scope stays visible after native focus")
            _ready_review_target(js, "#review-refresh")
            _click(command, api, "#review-refresh")
            _wait(lambda: js("const panel=document.querySelector('#review-recovery');"
                             "return !panel.closest('[hidden]')"
                             " && panel.innerText.includes('Check whether this saved work can resume locally.')"
                             " && panel.innerText.includes('Checking does not start a render.')"),
                  "bound read-only held recovery at the current mobile size")
            assert js("return !document.querySelector('#review-recovery').querySelector('button,a,input,form')")
            js("document.querySelector('.review-run-details summary').click()")
            assert js("return document.querySelector('#review-scenes').innerText.includes('scene_0 · shot_1')")
            steps = js("return Array.from(document.querySelectorAll('#review-steps li'), item => item.innerText)")
            assert steps.count("Silence: Needs attention") == 1, steps
            assert not any("failed" in step.lower() or "Local audio unavailable" in step for step in steps), steps
            assert js("return document.querySelector('#review-audio').innerText.includes('quiet · quiet_placement')")
            assert js("return document.querySelector('#review-start').disabled && !document.querySelector('#review-video').currentSrc")
            assert js("return document.documentElement.scrollWidth <= innerWidth")
            if width == 390:
                # The initial hold is the existing presentation fixture. The
                # terminal change is a real Store operation, not a JSON rewrite.
                base_outcome = "Saved run: on hold."
                cancelled_outcome = "Saved run: cancelled."
                outcome = "document.querySelector('#review-saved-outcome')"
                _wait(lambda: js("return " + outcome + ".textContent === " + json.dumps(base_outcome)),
                      "the held fixture paints a scoped outcome")
                js("const region=" + outcome + "; const seen=[];"
                   "const observer=new MutationObserver(records=>{for(const _ of records) seen.push(region.textContent);});"
                   "observer.observe(region,{childList:true,subtree:true,characterData:true});"
                   "window.savedOutcomeWitness={region,seen,observer};")
                scoped_store = V3Store(f.root, TrustedScope("owner", "default"))
                before = scoped_store.get_run(held)
                assert before["state"] == "hold" and not before["cancel_requested"] and before["attempt_count"] == 0
                scoped_store.cancel(held)
                after = scoped_store.get_run(held)
                assert (after["state"], after["revision_id"], after["attempt_count"]) == (
                    "cancelled", before["revision_id"], before["attempt_count"])
                assert any(event["kind"] == "cancel_requested" for event in after["events"])
                _click(command, api, "#review-refresh")
                _wait(lambda: js("return " + outcome + ".textContent === " + json.dumps(cancelled_outcome)),
                      "native Review reads the persisted cancellation")
                assert js("return window.savedOutcomeWitness.seen") == [cancelled_outcome]
                _click(command, api, "#review-refresh")
                _wait(lambda: js("return !document.querySelector('#review-refresh').disabled && "
                                 "document.querySelector('#review-status').textContent.includes('Saved state checked')"),
                      "same-outcome refresh finishes")
                assert js("return window.savedOutcomeWitness.region === " + outcome)
                assert js("return window.savedOutcomeWitness.seen") == [cancelled_outcome]
                assert js("return document.documentElement.scrollWidth <= innerWidth")
                assert not writes

                # Switch the browser's actual active workspace without a
                # product write. The original tab still carries its old pins.
                other = f.studio.workspaces.create("Other saved-reader fixture workspace")
                installed = cdp("Network.setCookie", url=origin, name="reelfurnace-workspace",
                                value=other, path="/", httpOnly=True)
                assert installed.get("success", True)
                try:
                    assert js("window.dispatchEvent(new Event('focus'));"
                              "return document.querySelector('#review-scoped-content').hidden"
                              " && document.querySelector('#review-recovery').hidden"
                              " && !document.querySelector('#review-recovery-reason').textContent;")
                    _wait(lambda: js("return document.querySelector('#review-status').textContent.includes('Review paused')"),
                          "old held Review denied after an actual workspace change")
                    assert js("return document.querySelector('#review-recovery').hidden"
                              " && !document.querySelector('#review-recovery-reason').textContent")
                    # A new-scope authenticated GET reaches the actual dedicated
                    # route, but cannot discover the old workspace's saved run.
                    denied = command(api+"/execute/async", {
                        "script": "const [path,workspace,done]=arguments;"
                                  "fetch(path,{cache:'no-store',credentials:'same-origin',redirect:'error',"
                                  "headers:{'X-Cutline-Workspace':workspace,'X-Cutline-Review-Scope':'owner/'+workspace}})"
                                  ".then(async r=>{const body=await r.json();"
                                  "done([r.status,body.code==='OFFLINE_RECOVERY_UNAVAILABLE',!Object.hasOwn(body,'recovery')]);})"
                                  ".catch(()=>done(null));",
                        "args": ["/api/v3/runs/"+held+"/offline-recovery", other]})
                    assert denied == [404, True, True], "Foreign saved run recovery was not concealed"
                    assert js("return document.querySelector('#review-scoped-content').hidden && !" +
                              outcome + ".textContent")
                    assert js("return window.savedOutcomeWitness.seen") == [cancelled_outcome, ""]
                    print("PASS: native Review paints one persisted cancellation, does not rewrite on refresh, "
                          "and clears the old outcome on an actual workspace denial; no manual speech claim.",
                          flush=True)
                finally:
                    js("window.savedOutcomeWitness.observer.disconnect();delete window.savedOutcomeWitness;")
                    cdp("Network.clearBrowserCookies")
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
        print("PASS: read-only held recovery at 320/390; an actual workspace change clears status and conceals the old run.",
              flush=True)
        # The archived/read-only baseline deliberately seeds incomplete saved
        # records. Do not mix it with real shared-queue admission.
        command(api+"/url", {"url": "about:blank"})
        f = V3Routes()
        f.root = Store(home / "ordinary-export-data")
        with patch.dict(os.environ, {"CUTLINE_V3_REVIEW_STORYBOARD": "1"}):
            f.studio = Studio(f.root, "browser-fixture")
        assert f.studio.v3_compiled_storyboard_enabled
        f.auth = f.studio.credential
        assert f.studio.worker is None and f.studio.supervisor is None
        check_owner_export(f, command, api, cdp, js, home, page, export_download=export_download)
        assert not writes, writes
        check_exact_library_selection(f, command, api, js, page, origin, selection_watch)
        check_older_library_export(f, command, api, cdp, js, home, page, export_download, selection_watch)
        assert not writes, writes
        check_workspace_names(command, api, cdp, js, home)
        check_create_receipt_read(command, api, cdp, js, home)
        check_key_feedback(command,api,cdp,js)
        check_lifecycle(command,api,cdp,js)
        check_director_brief(command, api, cdp, js, home, evidence_dir)
        check_repair_workbench(command, api, cdp, js, home)
        check_normalization_review(command, api, cdp, js, home)
        check_quiet_join_review(command, api, cdp, js, home)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        run()
    elif sys.argv[1:] == ["--local-recovery-only"]:
        run(local_recovery_only=True)
    elif sys.argv[1:2] == ["--director-evidence"] and len(sys.argv) == 3:
        evidence_dir = Path(sys.argv[2])
        if evidence_dir.is_symlink() or not evidence_dir.is_dir() or any(evidence_dir.iterdir()):
            raise SystemExit("Provide an empty normal directory for synthetic browser screenshots.")
        run(evidence_dir.resolve(strict=True))
    else:
        raise SystemExit("Usage: saved_reader_browser.py [--director-evidence DIRECTORY | --local-recovery-only]")
