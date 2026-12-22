"""Hosted-only, independent native Chrome proof for the #280 no-pay acknowledgment.

Run only in a disposable non-root, loopback-only hosted namespace. This file
does not change the app, its feature defaults, or any existing browser suite.
"""
from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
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
from cutline.server import Quiet
from cutline.v3.execution import canonical, digest_json
from cutline.v3.repair_quote_rehearsal import ACKNOWLEDGEMENT
from review_export_browser import _click, _foreground_review, _ready_review_target, _wait
from test_v3_repair_selection_app import RepairSelectionAppTests

SCOPED = {"HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/default"}


def prior_snapshot(fixture):
    run_path = "/api/v3/runs/" + fixture.run_id
    status, _, actual = fixture.call(run_path, headers=SCOPED)
    assert status == 200 and actual["state"] == "review" and len(actual["exports"]) == 3
    status, _, technical = fixture.call(run_path + "/export-technical-status", headers=SCOPED)
    assert status == 200 and technical["reason"] == "VERIFY_PASSED"
    status, _, review = fixture.call(run_path + "/review-sessions/" + fixture.review["session_id"], headers=SCOPED)
    assert status == 200 and review["current_binding"] is True and review["review"] is not None
    proofs = {}
    for item in actual["exports"]:
        revision = fixture.assets.get(item["revision_id"])
        value = fixture.assets.path(revision, verify=True).read_bytes()
        assert sha256(value).hexdigest() == revision.sha256
        assert item["url"] == run_path + "/exports/" + revision.revision_id
        proofs[item["label"]] = (revision, value)
    assert set(proofs) == {"Clean video", "Captions", "Technical evidence"}
    assert proofs["Clean video"][1][4:8] == b"ftyp" and proofs["Captions"][1].startswith(b"WEBVTT")
    assert json.loads(proofs["Technical evidence"][1])["technical_status"] == "pass"
    return technical, review, proofs


def authority_snapshot(fixture):
    with fixture.store.tx(False) as cx:
        # The rehearsal may append only its own two rows. No worker, attempt,
        # existing event, output, or financial row may be created or changed.
        return {table: tuple(tuple(row) for row in cx.execute(f"SELECT * FROM {table} ORDER BY rowid"))
                for table in ("v3_runs", "v3_nodes", "v3_attempts", "v3_assets", "v3_events", "budget_records",
                              "v3_spend_reservations", "v3_spend_events", "v3_spend_holds")}


def launch_chrome(stack, home):
    chrome, driver = shutil.which("google-chrome"), shutil.which("chromedriver")
    required = ("ffmpeg", "ffprobe", "prlimit")
    if not chrome or not driver or not all(shutil.which(name) for name in required):
        raise RuntimeError("Preinstalled Chrome, ChromeDriver and local media tools are required; no skip.")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen([driver, "--port=" + str(port)])
    stack.callback(lambda: (process.terminate(), process.wait(timeout=5)))
    client = build_opener(ProxyHandler({}))

    def command(path, data=None, method=None):
        raw = None if data is None else json.dumps(data).encode()
        req = Request("http://127.0.0.1:" + str(port) + path, data=raw, method=method,
                      headers={"Content-Type": "application/json"})
        with client.open(req, timeout=15) as reply:
            return json.load(reply)["value"]

    def ready():
        if process.poll() is not None:
            raise RuntimeError("ChromeDriver exited before starting.")
        try:
            return command("/status")["ready"]
        except OSError:
            return False

    _wait(ready, "native Chrome driver started", seconds=8)
    session = command("/session", {"capabilities": {"alwaysMatch": {"browserName": "chrome",
        "goog:chromeOptions": {"binary": chrome, "args": ["--headless=new", "--disable-background-networking",
            "--disable-sync", "--no-first-run", "--user-data-dir=" + str(home / "profile")]}}}})
    browser_version = session["capabilities"]["browserVersion"]
    assert type(browser_version) is str and re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,3}", browser_version)
    print("Repair rehearsal Chrome:", browser_version, flush=True)
    api = "/session/" + session["sessionId"]
    stack.callback(lambda: command(api, method="DELETE"))

    def cdp(cmd, **params):
        return command(api + "/goog/cdp/execute", {"cmd": cmd, "params": params})

    def js(source):
        return command(api + "/execute/sync", {"script": source, "args": []})

    return command, api, cdp, js, browser_version


def run():
    if os.geteuid() == 0 or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise RuntimeError("Requires a non-root, loopback-only hosted browser namespace.")
    with ExitStack() as stack:
        home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {"HOME": str(home), "PATH": os.defpath, "LANG": "C.UTF-8",
            "CUTLINE_ENABLE_LIVE": "0", "CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1",
            "CUTLINE_V3_REPAIR_SELECTION": "1", "CUTLINE_V3_REPAIR_QUOTE_REHEARSAL": "1"}, clear=True))
        for name in ("ffmpeg", "ffprobe", "prlimit"):
            if not shutil.which(name):
                raise RuntimeError("Preinstalled local media tools are required; no skip.")
        started = time.monotonic()
        fixture = RepairSelectionAppTests()
        # Reuse the scoped native #90 fixture's actual authoring/admission,
        # Render+Verify, submitted simulated Review and saved proposal. Do
        # not run the unittest lifecycle, copy its SQLite template or mux again.
        with patch("socket.socket", side_effect=AssertionError("Fixture preparation cannot use the network")):
            fixture._open_fixture(home / "studio")
            fixture._render_origin()
            fixture._prepare_fixture_review()
            status, _, selected = fixture.call(fixture.path, data=fixture.selection(), headers=SCOPED)
        assert status == 200 and selected["status"] == "selected"
        assert selected["provider_dispatch_authorized"] is False
        assert re.fullmatch(r"[a-f0-9-]{36}", fixture.run_id)
        run_path = "/api/v3/runs/" + fixture.run_id
        path = run_path + "/repair-quote-rehearsal"
        prepare, ack = path + "/prepare", path + "/acknowledge"
        prepare_status, _, empty = fixture.call(path, headers=SCOPED)
        assert prepare_status == 200 and empty["status"] == "empty"
        status, _, basis = fixture.call(run_path + "/repair-quote-basis", headers=SCOPED)
        assert status == 200 and basis["selection_version"] == selected["version"]
        assert len(basis["replacement_candidates"]) == len(basis["unchanged_shots"]) == 1
        prior = prior_snapshot(fixture)
        foreign = fixture.studio.workspaces.create("Repair browser separated workspace")
        assert foreign != "default"
        before = authority_snapshot(fixture)
        assert not any(before[k] for k in ("budget_records", "v3_spend_reservations",
                                           "v3_spend_events", "v3_spend_holds"))
        print(f"Repair rehearsal prepared one verified prior export in {time.monotonic() - started:.1f}s", flush=True)

        expected_steps = [(prepare, "default", 201), (ack, "default", 201), (ack, foreign, 404)]
        received, unexpected = [], []

        def serve(environ, start):
            method, resource = environ["REQUEST_METHOD"], environ["PATH_INFO"]
            if method in {"GET", "HEAD"}:
                return fixture.studio(environ, start)
            step = len(received)
            workspace = environ.get("HTTP_X_CUTLINE_WORKSPACE")
            cookie = environ.get("HTTP_COOKIE", "").split(";")
            cookie_scope = [part.strip().split("=", 1)[1] for part in cookie
                            if part.strip().startswith("reelfurnace-workspace=")]
            if (step >= len(expected_steps) or method != "POST" or (resource, workspace) != expected_steps[step][:2]
                    or environ.get("HTTP_AUTHORIZATION") != fixture.studio.credential
                    or environ.get("HTTP_X_CUTLINE_REVIEW_SCOPE") != "owner/" + workspace
                    or (workspace == foreign and cookie_scope != [foreign])
                    or (workspace == "default" and cookie_scope not in ([], ["default"]))):
                unexpected.append(True)
                start("405 Method Not Allowed", [("Content-Length", "0")])
                return [b""]
            length = int(environ["CONTENT_LENGTH"])
            assert 0 < length <= 4096
            raw = environ["wsgi.input"].read(length)
            assert len(raw) == length
            payload = json.loads(raw)
            if step == 2:
                assert canonical(payload) == canonical(received[1][1]), "Foreign probe reuses the exact original document"
            environment = {**environ, "wsgi.input": BytesIO(raw)}
            reply = []
            body = fixture.studio(environment, lambda s, h: reply.append((s, h)))
            try:
                response = b"".join(body)
            finally:
                if hasattr(body, "close"):
                    body.close()
            response_status, headers = reply[0]
            assert int(response_status.split()[0]) == expected_steps[step][2]
            received.append((resource, payload, json.loads(response)))
            start(response_status, headers)
            return [response]

        server = stack.enter_context(make_server("127.0.0.1", 0, serve, handler_class=Quiet))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(server.shutdown)
        origin = "http://127.0.0.1:" + str(server.server_port)
        location = (origin + "/reviews/" + fixture.run_id + "?session=" + fixture.review["session_id"]
                    + "&workspace_scope=default&review_scope=owner%2Fdefault")

        command, api, cdp, js, browser_version = launch_chrome(stack, home)
        cdp("Network.enable")
        cdp("Network.setExtraHTTPHeaders", headers={"Authorization": fixture.studio.credential})
        cdp("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)

        def key(selector, value="\ue007"):
            _ready_review_target(js, selector)
            element = command(api + "/element", {"using": "css selector", "value": selector})
            ident = element["element-6066-11e4-a52e-4f735466cecf"]
            command(api + "/element/" + ident + "/value", {"text": value})

        command(api + "/url", {"url": location})
        _foreground_review(command, api, js)
        _wait(lambda: js("return document.querySelector('#review-status').textContent.includes('Saved state checked')"),
              "scoped original Review loaded")
        key("#review-refresh")
        # The selected row may briefly enable Check before syncRepair has
        # completed the per-run workbench load and rehearsals capability
        # verification. The form must already be visible, and only then may
        # the scoped quote button's enabled state be used.
        _wait(lambda: js("return !document.querySelector('#repair-edit-form').closest('[hidden]')"),
              "current submitted Review repair workbench is visible")
        _ready_review_target(js, "#repair-quote-check")
        assert js("return innerWidth===390 && document.documentElement.scrollWidth<=innerWidth"
                  " && document.querySelector('#repair-rehearsal').hidden")
        assert not received and not unexpected

        key("#repair-quote-check")
        _ready_review_target(js, "#repair-rehearsal-prepare")
        affected = ", ".join(basis["affected_shots"]) or "none"
        unchanged = ", ".join(basis["unchanged_shots"]) or "none"
        expected_impact = f"Needs reassessment: {affected}. Preserved shots: {unchanged}."
        assert js("const status=document.querySelector('#repair-quote-status').textContent;"
                  "return (status.includes('1 replacement candidates; 1 unchanged shots kept') || status.includes("
                  + json.dumps(expected_impact) + "))"
                  " && status.includes('Paid replacements cannot start')"
                  " && document.querySelector('#repair-rehearsal').innerText.includes('not a price or payment approval')"
                  " && document.querySelector('#repair-rehearsal-ack').disabled")
        assert not received and not unexpected
        key("#repair-rehearsal-prepare")
        _wait(lambda: js("return document.querySelector('#repair-rehearsal-status').textContent"
                         ".includes('Not a payment quote.')"), "real prepared offline receipt")
        assert [step[0] for step in received] == [prepare]
        prepared = received[0][2]
        receipt = prepared["receipt"]
        assert prepared["receipt_sha256"] == digest_json(receipt)
        assert receipt["maximum_provider_cost_cents"] is None and receipt["is_paid_quote"] is False
        assert receipt["basis_sha256"] == basis["basis_sha256"] and receipt["selection_version"] == selected["version"]
        assert receipt["affected_shots"] == basis["affected_shots"] and receipt["unchanged_shots"] == basis["unchanged_shots"]
        assert receipt["provider_dispatch_authorized"] is False and prepared["real_consent"] is False
        assert receipt["scope"] == {"account_id": "owner", "workspace_id": "default"} and receipt["run_id"] == fixture.run_id
        assert js("return document.querySelector('#repair-rehearsal-ack').disabled"
                  " && !document.querySelector('#repair-rehearsal-confirm').checked")
        assert js("return document.querySelector('#repair-rehearsal-confirm').closest('label').textContent"
                  ".includes('does not authorize a purchase')")
        key("#repair-rehearsal-confirm", "\ue00d")
        assert js("return document.querySelector('#repair-rehearsal-confirm').checked")
        key("#repair-rehearsal-ack")
        _wait(lambda: js("return document.querySelector('#repair-rehearsal-status').textContent"
                         ".includes('No purchase or regeneration authorized.')"), "real explicit offline acknowledgment")
        assert [step[0] for step in received] == [prepare, ack]
        approved = received[1][2]
        sent = received[1][1]
        assert sent["confirmed"] is True and sent["acknowledgement"] == ACKNOWLEDGEMENT
        assert sent["receipt_sha256"] == prepared["receipt_sha256"] and sent["receipt_id"] == receipt["receipt_id"]
        assert sent["synthetic_work_units"] == receipt["synthetic_work_units"]
        assert approved["status"] == "acknowledged"
        assert approved["acknowledgement"]["receipt_sha256"] == prepared["receipt_sha256"]
        assert approved["acknowledgement"]["acknowledgement"] == ACKNOWLEDGEMENT
        for proof in (approved, approved["receipt"], approved["acknowledgement"]):
            assert proof["real_consent"] is False and proof["provider_dispatch_authorized"] is False
        assert authority_snapshot(fixture) == before

        cookie_name = "reelfurnace-workspace"
        installed = cdp("Network.setCookie", name=cookie_name, value=foreign,
                        url=origin, path="/", sameSite="Lax", httpOnly=True)
        assert installed["success"] is True
        try:
            observed = [item for item in cdp("Network.getCookies", urls=[origin])["cookies"]
                        if item["name"] == cookie_name]
            actual, = observed
            assert actual["value"] == foreign and actual["httpOnly"] is True and actual["path"] == "/"
            assert js("return !document.cookie.includes('reelfurnace-workspace=');")
            js("window.dispatchEvent(new Event('focus'));")
            _wait(lambda: js("return document.querySelector('#review-status').textContent.includes('Review paused')"
                             " && document.querySelector('#repair-rehearsal').closest('[hidden]')"
                             " && document.querySelector('#repair-rehearsal-ack').disabled"
                             " && !document.querySelector('#repair-rehearsal-status').textContent"), "actual workspace curtain")
            js("document.querySelector('#repair-rehearsal-ack').dispatchEvent(new MouseEvent('click'));")
            assert [step[0] for step in received] == [prepare, ack]
            denied = command(api + "/execute/async", {
                "script": "const [path,workspace,payload,done]=arguments;"
                          "fetch(path,{method:'POST',cache:'no-store',redirect:'error',credentials:'same-origin',"
                          "headers:{'X-Cutline-Workspace':workspace,'X-Cutline-Review-Scope':'owner/'+workspace,"
                          "'X-Cutline-Intent':'studio','Content-Type':'application/json'},body:JSON.stringify(payload)})"
                          ".then(async r=>{const x=await r.json();done([r.status,x.code,!Object.hasOwn(x,'receipt')"
                          "&&!Object.hasOwn(x,'acknowledgement')]);}).catch(()=>done(null));",
                "args": [ack, foreign, received[1][1]]})
            assert denied == [404, "REPAIR_REHEARSAL_UNAVAILABLE", True]
            assert [step[0] for step in received] == [prepare, ack, ack] and not unexpected
        finally:
            cdp("Network.deleteCookies", name=cookie_name, url=origin)
        assert not any(item["name"] == cookie_name for item in cdp("Network.getCookies", urls=[origin])["cookies"])

        status, _, check = fixture.call(path, headers=SCOPED)
        assert status == 200 and check["receipt_sha256"] == approved["receipt_sha256"]
        assert check["receipt"] == approved["receipt"] and check["acknowledgement"] == approved["acknowledgement"]
        assert authority_snapshot(fixture) == before and prior_snapshot(fixture) == prior
        with fixture.store.tx(False) as cx:
            prepare_count = cx.execute("SELECT count(*) FROM v3_repair_rehearsal_quotes").fetchone()[0]
            ack_count = cx.execute("SELECT count(*) FROM v3_repair_rehearsal_acknowledgements").fetchone()[0]
        assert (prepare_count, ack_count) == (1, 1)

        command(api + "/url", {"url": location})
        _foreground_review(command, api, js)
        _wait(lambda: js("return document.querySelectorAll('#review-downloads a').length===3"
                         " && !document.querySelector('#review-downloads').closest('[hidden]')"),
              "original verified downloads remain available")
        directory = home / "retained"
        directory.mkdir(mode=0o700)
        cdp("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(directory))
        for label, filename in (("Clean video", "video.mp4"), ("Captions", "captions.vtt")):
            item, expected = prior[2][label]
            selector = '#review-downloads a[href^="' + run_path + "/exports/" + item.revision_id + '?"]'
            _ready_review_target(js, selector)
            _click(command, api, selector)
            artifact = directory / filename
            _wait(lambda: artifact.is_file() and artifact.stat().st_size == item.size_bytes,
                  "original verified " + filename, seconds=12)
            assert artifact.read_bytes() == expected
        assert [step[0] for step in received] == [prepare, ack, ack] and not unexpected
        assert authority_snapshot(fixture) == before and prior_snapshot(fixture) == prior
        print("PASS: 390px native repair rehearsal; one real keyboard acknowledgment, exact foreign-cookie denial, "
              "original MP4/VTT downloads and Verify preserved; no provider, spend or new render queued.",
              flush=True)
        evidence = {
            "qualification": "private_offline_normal_review_rehearsal_v1",
            "real_browser": browser_version,
            "native_viewport_css_px": 390,
            "ack_action": "native_keyboard_explicit_checkbox_and_ack",
            "cookie_authority": "one_actual_registered_foreign_httponly_cookie",
            "scope_curtain_event": "test_dispatched_focus",
            "verified_prior_video_sha256": prior[2]["Clean video"][0].sha256,
            "verified_prior_caption_sha256": prior[2]["Captions"][0].sha256,
            "verified_prior_report_sha256": prior[2]["Technical evidence"][0].sha256,
            "successful_prepare_count": prepare_count,
            "successful_ack_count": ack_count,
            "foreign_denial_status": denied[0],
            "foreign_receipt_disclosed": not denied[2],
            "provider_dispatch_authorized": approved["provider_dispatch_authorized"],
            "real_payment_consent": approved["real_consent"],
            "additional_render_queued": False,
            "finance_changed": False,
            "caption_repair_or_creative_qualified": False,
        }
    print(json.dumps(evidence, sort_keys=True, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    run()
