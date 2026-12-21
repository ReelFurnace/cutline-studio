"""Hosted-only native witness of one deliberately synthetic planning-budget hold."""
import base64
from contextlib import ExitStack
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import struct
import sys
import tempfile
from threading import Thread
from unittest.mock import patch
from urllib.parse import urlsplit
from wsgiref.simple_server import make_server

if not __debug__ or sys.flags.optimize:
    raise SystemExit("Native budget witness requires assertions.")
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from cutline.db import Store
from cutline.server import Studio
from cutline.v3 import director_journal, registry
from tools import director_duration_native_browser as native
from tools.review_export_browser import _wait

POSTS = ("/api/v3/director/contexts", "/api/v3/director/jobs")
SCOPE = {"account_id": "owner", "workspace_id": "default"}
ISSUE = ("ESTIMATE_EXCEEDS_BUDGET", "$.shots")
SCREENS = ("01-synthetic-budget-held.png", "02-original-ceiling-focused.png")
JOURNAL = {"v3_director_" + table for table in ("contexts", "jobs", "intents", "responses", "assessments", "results")}
REVIEW_BASELINE = {"v3_plan_lineage_admissions", "v3_plan_lineage_plans", "v3_plan_lineage_edits", "v3_timing_plans"}
_CHROME_PHASES = {"chrome_driver_spawn", "chrome_driver_readiness", "chrome_session", "chrome_session_http_error",
                  "chrome_session_timeout", "chrome_session_transport", "chrome_version"}
_PHASES = {"setup", "review_baseline", "chrome", "chrome_device_metrics", "chrome_reduced_motion", "open", "submit",
           "held_wire", "held_render", "held_focus", "held_identity", "held_rows", "keyboard", "readonly_refresh",
           "network", "screens"} | _CHROME_PHASES
_phase = "setup"


def stage(name):
    global _phase
    assert name in _PHASES
    _phase = name


def warm_stock_review_schema(app, cookie):
    """Initialize stock read-side schemas on a missing synthetic job, before the baseline."""
    session = cookie.split(";", 1)[0]
    assert app.accounts.authenticated(session)
    meta = []
    result = app({"REQUEST_METHOD":"GET", "PATH_INFO":"/api/v3/director/jobs/director_job_" + "0" * 32 + "/review",
                  "QUERY_STRING":"", "HTTP_COOKIE":session, "HTTP_X_CUTLINE_WORKSPACE":"default",
                  "HTTP_X_CUTLINE_REVIEW_SCOPE":"owner/default", "wsgi.input":BytesIO(b"")},
                 lambda status, headers: meta.append(status))
    try:
        raw = b"".join(result)
    finally:
        if hasattr(result, "close"):
            result.close()
    assert len(meta) == 1 and meta[0].startswith("404 ")
    assert json.loads(raw)["code"] == "DIRECTOR_JOB_UNAVAILABLE"


def screenshot(command, api, js, output, name, target):
    assert name in SCREENS
    js("document.getElementById(" + json.dumps("director-" + target) +
       ").scrollIntoView({block:'center',behavior:'instant'})")
    encoded = command(api + "/screenshot")
    assert type(encoded) is str and len(encoded) <= 2_666_668
    raw = base64.b64decode(encoded, validate=True)
    assert 24 <= len(raw) <= 2_000_000 and raw[:16] == b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    assert struct.unpack(">II", raw[16:24]) == (390, 844)
    with (output / name).open("xb") as target_file:
        target_file.write(raw)
    return sha256(raw).hexdigest()


def run(out):
    native.require_namespace()
    os.umask(0o077)
    assert out.is_absolute() and out.resolve() == out and out.parent == Path("/tmp").resolve()
    assert re.fullmatch(r"cutline-native-budget-output\.[A-Za-z0-9]{8}", out.name)
    native.private_identity(out, directory=True)
    assert not any(out.iterdir())
    chrome, driver = (shutil.which(exe) for exe in ("google-chrome", "chromedriver"))
    assert chrome and driver and all(Path(path).is_absolute() for path in (chrome, driver))
    observed, result_documents, unexpected = [], [], []
    with ExitStack() as stack:
        home = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="cutline-native-budget-", dir="/tmp"))).resolve()
        env = native.home_env(home)
        for key in ("CUTLINE_V3_DIRECTOR_FREEZE", "CUTLINE_V3_DIRECTOR_NATIVE_DURATION_ADOPT"):
            del env[key]
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        native.prepare_local_cert(home)
        data_root = home / "studio"
        assert not os.path.lexists(data_root)
        fixture = json.loads((ROOT / "tests/fixtures/v3_director/corpus.json").read_bytes())["cases"][0]
        brief = fixture["brief"]
        settings = {"brief": brief["brief"], "genre": brief["genre"], "audience": brief["audience"],
                    "narration": brief["narration"], "factual": brief["factual_mode"], "target": "30", "maximum": "60",
                    "minimum-mode": "off", "minimum": "", "quote-cap": "0.01", "sources": json.dumps(brief["sources"]),
                    "modes": json.dumps(brief["required_video_modes"]), "response": json.dumps(fixture["candidate"])}
        assert brief["duration_policy"] == {"minimum_frames": None, "target_frames": 900, "maximum_frames": 1800}
        bootstrap = None

        def application(e, start):
            nonlocal bootstrap
            path, method = e["PATH_INFO"], e["REQUEST_METHOD"]
            if path == native.BOOTSTRAP and method == "GET" and not e["QUERY_STRING"] and bootstrap is not None:
                cookie, bootstrap = bootstrap, None
                start("303 See Other", [("Location", "/director"), ("Set-Cookie", cookie),
                                        ("Cache-Control", "no-store"), ("Content-Length", "0")])
                return [b""]
            if method in {"GET", "HEAD"}:
                return app(e, start)
            if (method != "POST" or len(observed) >= len(POSTS) or path != POSTS[len(observed)]
                    or e.get("HTTP_ORIGIN") != origin or e.get("HTTP_AUTHORIZATION")
                    or e.get("HTTP_X_CUTLINE_INTENT") != "studio"
                    or e.get("HTTP_X_CUTLINE_WORKSPACE") != "default"
                    or e.get("HTTP_X_CUTLINE_REVIEW_SCOPE") != "owner/default"
                    or not app.accounts.authenticated(e.get("HTTP_COOKIE", ""))):
                unexpected.append(True)
                start("405 Method Not Allowed", [("Content-Length", "0")])
                return [b""]
            length = e.get("CONTENT_LENGTH", "")
            assert length.isdecimal() and 1 <= int(length) <= 262144
            raw = e["wsgi.input"].read(int(length))
            assert len(raw) == int(length)
            submitted = json.loads(raw)
            if path == POSTS[1]:
                assert submitted["quote_ceiling_cents"] == 1
                assert submitted["brief"]["brief"] == settings["brief"]
                assert submitted["responses"] == [settings["response"]]
            response = []
            iterable = app({**e, "wsgi.input": BytesIO(raw)}, lambda status, headers: response.append((status, headers)))
            try:
                received = b"".join(iterable)
            finally:
                if hasattr(iterable, "close"):
                    iterable.close()
            status, headers = response[0]
            hdr = dict(headers)
            assert status.startswith("201 ") and hdr.get("X-Cutline-Review-Scope") == "owner/default"
            assert hdr.get("X-Cutline-Workspace") == "default"
            doc = json.loads(received)
            if path == POSTS[1]:
                assert doc["scope"] == SCOPE and doc["state"] == "rejected"
                assert doc["provider_requests"] == 0 and doc["provider_dispatch_authorized"] is False
                assert doc["newly_model_generated"] is False and doc["production_qualified"] is False
                director_result = doc["result"]["director_result"]
                assert director_result["manifest"] is None and len(doc["attempts"]) == 1
                assert ISSUE in [(i["code"], i["path"]) for i in director_result["issues"]]
                result_documents.append(doc["job_id"])
            observed.append(path)
            start(status, headers)
            return [received]

        server = stack.enter_context(make_server("127.0.0.1", 0, application, handler_class=native.FixtureTransport))
        origin = f"https://127.0.0.1:{server.server_port}"
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(home / "names.crt", home / "names.key")
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        os.environ["CUTLINE_PUBLIC_ORIGIN"] = origin
        app = Studio(Store(data_root), None)
        assert app.accounts.login_enabled and app.credential is None
        assert app.worker is None and app.supervisor is None and not app.live.deployment_enabled
        assert app.v3_director_journal_enabled and app.v3_export_technical_status_enabled
        assert registry.OFFLINE.output_usd_per_second == Decimal("0")
        # The only price-bearing input is a synthetic test inside the journal.
        # Stock preflight, registry, real model calls and quoted policy are not changed.
        priced = replace(registry.OFFLINE, output_usd_per_second=Decimal("0.10"))
        stack.enter_context(patch.object(director_journal, "offline_profiles", return_value={priced.profile_id: priced}))
        stack.enter_context(patch("cutline.v3.costing.BudgetLedger.reserve", side_effect=AssertionError("No reservation")))
        stack.enter_context(patch("cutline.v3.provider_adapters.OmniAdapter.submit", side_effect=AssertionError("No provider dispatch")))
        bootstrap = native.fixture_owner_cookie(app, origin)
        native.warm_stock_director(app, bootstrap)
        stage("review_baseline")
        assert not any(native.snapshot_observed_rows(data_root).values())
        warm_stock_review_schema(app, bootstrap)
        before = native.snapshot_observed_rows(data_root)
        # A scoped stock GET materializes empty lineage/timing schemas. Keep
        # making absence distinct from an empty table after this exact baseline.
        assert not any(before.values()) and all(before[key] is not None for key in JOURNAL | REVIEW_BASELINE)
        assert not observed and not unexpected and not result_documents
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(server.shutdown)

        stage("chrome")
        try:
            command, api, cdp, js, version = native.launch_chrome(stack, home, chrome, driver)
        except Exception:
            # Reuse only the exact known static stage from the same launcher;
            # never examine or print transport messages, bodies, or browser logs.
            if native._PHASE in _CHROME_PHASES:
                stage(native._PHASE)
            raise
        stage("chrome_device_metrics")
        cdp("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        stage("chrome_reduced_motion")
        cdp("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
        def node(target):
            return "document.getElementById(" + json.dumps("director-" + target) + ")"
        def press(value):
            command(api + "/actions", {"actions": [{"type": "key", "id": "budget-witness-keyboard",
                    "actions": [{"type": "keyDown", "value": value}, {"type": "keyUp", "value": value}]}]})
        def activate(target):
            for _ in range(75):
                if js("return document.activeElement===" + node(target)):
                    press("\ue007")
                    return
                press("\ue004")
            raise AssertionError("Expected a keyboard-reachable Director control.")
        def unchanged_form(ceiling):
            return js("const fields=Object.entries(" + json.dumps({**settings, "quote-cap": ceiling}) + ");"
                      "return fields.every(([name,value])=>document.getElementById('director-'+name).value===value)")
        def active(target):
            return js("return document.activeElement===" + node(target))
        def holding():
            return js("const state=" + node("state") + ".textContent; const issues=" + node("issues") + ".textContent;"
                      "return state.includes('Saved staterejected') && state.includes('$0.01 USD · not spending approval') "
                      "&& state.includes('Paid generation estimateUnavailable') "
                      "&& state.includes('Authorized paid exposureNo paid spending authorized') "
                      "&& issues.includes('ESTIMATE_EXCEEDS_BUDGET') && " + node("admit") + ".disabled && "
                      + node("prepare") + ".disabled && " + node("shots") + ".children.length===0")

        stage("open")
        command(api + "/url", {"url": origin + native.BOOTSTRAP})
        _wait(lambda: js("return !" + node("import-save") + ".disabled"), "owned Director is ready", seconds=8)
        assert js("return location.pathname==='/director' && isSecureContext && innerWidth===390 "
                  "&& !document.querySelector('meta[name=director-duration-actions]')")
        cookies = cdp("Network.getCookies", urls=[origin + "/director"])["cookies"]
        owner_cookie, = (row for row in cookies if row["name"] == native.SESSION_COOKIE)
        assert owner_cookie["httpOnly"] and owner_cookie["secure"] and owner_cookie["sameSite"] == "Lax"
        del cookies, owner_cookie
        stage("submit")
        js("for (const [key,val] of Object.entries(" + json.dumps(settings) + ")) {"
           "const e=document.getElementById('director-'+key);e.value=val;e.dispatchEvent(new Event('change',{bubbles:true}));}")
        assert unchanged_form("0.01")
        activate("import-save")
        def ready_held():
            stage("held_wire")
            assert not unexpected
            if tuple(observed) != POSTS:
                return False
            stage("held_render")
            if not holding():
                return False
            stage("held_focus")
            return active("state-title")
        _wait(ready_held, "genuine scoped budget hold", seconds=8)
        stage("held_identity")
        assert tuple(observed) == POSTS and not unexpected and len(result_documents) == 1
        job, = result_documents
        assert re.fullmatch(r"director_job_[a-f0-9]{32}", job) and js("return location.pathname") == "/director/" + job
        stage("held_rows")
        held = native.snapshot_observed_rows(data_root)
        assert {name for name in before if held[name] != before[name]} == JOURNAL
        assert all(sum(held[name].values()) == 1 for name in JOURNAL)
        stage("screens")
        held_digest = screenshot(command, api, js, out, SCREENS[0], "state-title")
        stage("keyboard")
        _wait(lambda: js("return !" + node("edit-constraint-focus") + ".disabled"), "editable budget hold", seconds=8)
        activate("edit-constraint-focus")
        assert active("quote-cap") and unchanged_form("0.01") and holding()
        assert tuple(observed) == POSTS and not unexpected and native.snapshot_observed_rows(data_root) == held
        stage("screens")
        focus_digest = screenshot(command, api, js, out, SCREENS[1], "quote-cap")
        assert active("quote-cap") and held_digest != focus_digest

        stage("readonly_refresh")
        target = node("quote-cap")
        js("const e=" + target + ";e.value='2.00';e.dispatchEvent(new Event('input',{bubbles:true}));")
        activate("refresh")
        _wait(lambda: holding() and unchanged_form("2.00"), "old saved cap read beside edited form", seconds=8)
        command(api + "/refresh", {})
        _wait(lambda: holding() and unchanged_form("2.00"), "same rejected job after browser reload", seconds=8)
        assert js("return location.pathname") == "/director/" + job
        assert tuple(observed) == POSTS and len(result_documents) == 1 and not unexpected
        assert native.snapshot_observed_rows(data_root) == held
        stage("network")
        actual = []
        for item in command(api + "/se/log", {"type": "performance"}):
            event = json.loads(item["message"])["message"]
            if event["method"] != "Network.requestWillBeSent":
                continue
            req = event["params"]["request"]
            url = urlsplit(req["url"])
            if url.scheme not in {"http", "https"}:
                continue
            assert f"{url.scheme}://{url.netloc}" == origin
            if req["method"] not in {"GET", "HEAD"}:
                assert req["method"] == "POST"
                actual.append(url.path)
        assert tuple(actual) == POSTS
        assert sorted(p.name for p in out.iterdir()) == sorted(SCREENS)
        receipt = {"proof":"synthetic_director_budget_keyboard_v1", "browser":version, "css_viewport":390,
                   "fixture_only":True, "actual_director_posts":2, "new_writes_after_rejection":0,
                   "planning_ceiling_cents":1, "authoritative_budget_rejection":True,
                   "edit_constraints_focused_original_cap":True, "rejected_record_unchanged_after_edited_reload":True,
                   "execution_or_spend_rows_changed":False, "held_png_sha256":held_digest, "focus_png_sha256":focus_digest}
    print(json.dumps(receipt, sort_keys=True), flush=True)


if __name__ == "__main__":
    try:
        assert len(sys.argv) == 2
        run(Path(sys.argv[1]))
    except Exception:
        print("NATIVE_BUDGET_STAGE:" + _phase, file=sys.stderr, flush=True)
        raise SystemExit(1) from None
