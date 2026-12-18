"""Private hosted native acceptance of the built, read-only Plan Inspector."""
import base64
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence"
MODE = EVIDENCE / "browser-mode.json"
REFRESH = "#plan-inspector-root .inspector-actions button"
STATUS = "#plan-inspector-root .inspector-read-status"
ALERT = "#plan-inspector-root [role=alert]"
STORY = "!![...document.querySelectorAll('#plan-inspector-root h2')].find(e=>e.textContent==='Shot coverage')"


def wait(check, label, seconds=10):
    stop = time.monotonic() + seconds
    while time.monotonic() < stop:
        value = check()
        if value:
            return value
        time.sleep(.05)
    raise AssertionError(label)


def run(output):
    assert os.geteuid() != 0 and {name for _, name in socket.if_nameindex()} == {"lo"}
    assert not EVIDENCE.exists(), "Expected a clean checkout; no stale browser fixture files"
    chrome, chromedriver = shutil.which("google-chrome"), shutil.which("chromedriver")
    assert chrome and chromedriver, "Preinstalled Chrome and ChromeDriver required"
    output.mkdir(mode=0o700)
    previous_umask = os.umask(0o077)
    try:
        observed = check_browser(output, chrome, chromedriver)
        summary = json.loads((EVIDENCE / "fixture-summary.json").read_text())
        assert summary == {"fixture_only": True, "provider_attempts": 0, "new_runs": 0, "budget_records": 0}
        rows = [json.loads(row) for row in (EVIDENCE / "requests.jsonl").read_text().splitlines()]
        assert rows and all(row["method"] in ("GET", "HEAD") for row in rows)
        (output / "inspector-native.json").write_text(json.dumps(
            {"evidence": observed, "fixture": summary, "methods": sorted({row["method"] for row in rows}),
             "manual_screen_reader": "not_assessed", "scope_change": "real pinned 409; not an account switch"},
            indent=2) + "\n")
        print("PASS: Current built Inspector, Chrome keyboard/320 and 390 reflow, pinned 409, zero app writes")
    finally:
        os.umask(previous_umask)


def check_browser(output, chrome, chromedriver):
    def terminate(process, signum=signal.SIGTERM):
        if process.poll() is None:
            process.send_signal(signum)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    with ExitStack() as cleanup:
        home = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix="inspector-native-")))
        fixture = subprocess.Popen([sys.executable, str(ROOT / "tools/inspector_browser_fixture.py")],
                                   cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cleanup.callback(terminate, fixture, signal.SIGINT)

        def ready_fixture():
            assert fixture.poll() is None, "Inspector fixture exited"
            try:
                return json.loads((EVIDENCE / "fixture.json").read_text())
            except (FileNotFoundError, json.JSONDecodeError):
                return None

        data = wait(ready_fixture, "Fixture did not start")
        url, job = data["url"], data["job"]
        parts = urlsplit(url)
        assert (parts.scheme == "http" and parts.hostname == "127.0.0.1" and parts.port
                and not parts.username and not parts.password and not parts.query and not parts.fragment
                and re.fullmatch(r"director_job_[a-f0-9]{32}", job)
                and parts.path == "/plan-inspector/" + job and data["fixture_only"] is True
                and data["worker_started"] is False)
        origin = f"http://127.0.0.1:{parts.port}"
        credentials = base64.b64encode(f'{data["username"]}:{data["password"]}'.encode()).decode()
        del data
        with socket.socket() as port:
            port.bind(("127.0.0.1", 0))
            driver_port = port.getsockname()[1]
        driver_log = home / "chromedriver-startup.log"
        stream = cleanup.enter_context(driver_log.open("xb"))
        driver = subprocess.Popen([chromedriver, f"--port={driver_port}"],
                                  stdout=stream, stderr=subprocess.STDOUT)
        cleanup.callback(terminate, driver)
        web = build_opener(ProxyHandler({}))

        def command(path, payload=None, method=None, *, timeout=8):
            body = None if payload is None else json.dumps(payload).encode()
            req = Request(f"http://127.0.0.1:{driver_port}" + path, data=body, method=method,
                          headers={"Content-Type": "application/json"})
            with web.open(req, timeout=timeout) as reply:
                return json.load(reply)["value"]

        def ready_driver():
            assert driver.poll() is None, "ChromeDriver exited"
            try:
                return command("/status").get("ready")
            except OSError:
                return False

        wait(ready_driver, "ChromeDriver did not start")
        start = time.monotonic()
        try:
            # Match the current hosted Saved Reader/WebDriver startup budget.
            # Ordinary commands retain the shorter timeout; never retry startup.
            session = command("/session", {"capabilities": {"alwaysMatch": {"browserName": "chrome",
                "goog:loggingPrefs": {"performance": "ALL"},
                "goog:chromeOptions": {"binary": chrome, "args": ["--headless=new", "--disable-background-networking",
                    "--disable-sync", "--no-first-run", "--remote-debugging-pipe",
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                    "--user-data-dir=" + str(home / "browser")]}}}}, timeout=15)
            api = "/session/" + session["sessionId"]
        except (OSError, ValueError, KeyError, TypeError) as failure:
            # No raw browser/driver log, API error body, URLs or paths are emitted.
            with driver_log.open("rb") as observed_log:
                observed_log.seek(0, os.SEEK_END)
                observed_log.seek(max(0, observed_log.tell() - 16_384))
                tail = observed_log.read(16_384).lower()
            signature = next((label for token, label in (
                (b"devtoolsactiveport", "devtools_handshake"),
                (b"version of chromedriver", "driver_version"),
                (b"no usable sandbox", "sandbox"),
                (b"not reachable", "browser_unreachable"),
                (b"chrome failed to start", "browser_launch"),
            ) if token in tail), "no_known_driver_signature")
            if isinstance(failure, HTTPError):
                transport = "driver_http_error"
            elif isinstance(failure, TimeoutError) or (
                    isinstance(failure, URLError) and isinstance(failure.reason, TimeoutError)):
                transport = "session_timeout"
            elif isinstance(failure, OSError):
                transport = "driver_transport_error"
            else:
                transport = "invalid_session_response"
            raise AssertionError(f"Chrome startup failed ({transport}, {signature}, "
                                 f"driver_alive={driver.poll() is None}, elapsed={time.monotonic()-start:.2f}s)") from None
        cleanup.callback(lambda: command(api, method="DELETE"))

        def cdp(name, **params):
            return command(api + "/goog/cdp/execute", {"cmd": name, "params": params})

        def js(source):
            return command(api + "/execute/sync", {"script": source, "args": []})

        def key(value):
            command(api + "/actions", {"actions": [{"type": "key", "id": "physical-keys",
                "actions": [{"type": "keyDown", "value": value}, {"type": "keyUp", "value": value}]}]})

        def review_reads():
            rows = [json.loads(row) for row in (EVIDENCE / "requests.jsonl").read_text().splitlines()]
            return [line["status"].split()[0] for line in rows
                    if line["path"] == "/api/v3/director/jobs/" + job + "/review"]

        def script(selector, suffix):
            return "return document.querySelector(" + json.dumps(selector) + ")" + suffix

        def refresh_focus():
            return js(script(REFRESH, "===document.activeElement"))

        def status(value):
            return js(script(STATUS, "?.textContent===" + json.dumps(value)))

        cdp("Network.enable")
        cdp("Network.setExtraHTTPHeaders", headers={"Authorization": "Basic " + credentials})
        del credentials
        width_reports = []
        for width in (320, 390):
            MODE.unlink(missing_ok=True)
            cdp("Emulation.setDeviceMetricsOverride", width=width, height=844, deviceScaleFactor=1, mobile=True)
            command(api + "/url", {"url": origin + parts.path})
            cdp("Page.bringToFront")
            wait(lambda: js("return document.visibilityState==='visible' && document.hasFocus()"),
                 "Native browser page did not become visible and focused")
            wait(lambda: js("return " + STORY), "Saved authenticated plan not visible")
            assert js("return innerWidth") == width
            assert js("return document.documentElement.scrollWidth <= innerWidth"), "Inspector horizontal overflow"
            assert js("return document.querySelector('#plan-inspector-root').textContent.includes("
                      "'https://example.test/' + 'legitimate-path-'.repeat(100))")
            assert not js("return [...document.querySelectorAll('#plan-inspector-root a')].some("
                          "link => new URL(link.href).origin !== location.origin)")
            for _ in range(32):
                if refresh_focus():
                    break
                key("\ue004")  # Tab from normal page focus, no JS focus injection.
            assert refresh_focus() and js(script(REFRESH, ".matches(':focus-visible')"))
            reads = len(review_reads())
            MODE.write_text(json.dumps({"delay": True}))
            key("\ue007")  # Enter.
            wait(lambda: status("Checking saved evidence…"), "Busy status did not appear")
            assert refresh_focus() and js(script(REFRESH, ".getAttribute('aria-disabled') === 'true'"))
            assert not js("return " + STORY)
            key("\ue007")
            wait(lambda: status("Saved evidence loaded.") and js("return " + STORY), "Saved review did not return")
            assert refresh_focus() and review_reads()[reads:] == ["200"], "Refresh must be one read"
            screenshot = command(api + "/screenshot")
            (output / f"inspector-{width}.png").write_bytes(base64.b64decode(screenshot, validate=True))
            reads = len(review_reads())
            MODE.write_text(json.dumps({"delay": True, "scope_changed": True}))
            key("\ue007")
            wait(lambda: status("Checking saved evidence…"), "Scope recheck busy state did not appear")
            assert not js("return " + STORY), "Prior scoped evidence stayed visible while checking"
            wait(lambda: js(script(ALERT, "===document.activeElement")), "Terminal alert did not receive focus")
            assert "scope" in js(script(ALERT, ".textContent")).lower() or (
                "workspace changed" in js(script(ALERT, ".textContent")).lower())
            assert js(script(REFRESH, ".disabled")) and not js("return " + STORY)
            assert review_reads()[reads:] == ["409"], "Expected exactly one real scoped refusal"
            key("\ue004")
            # Observe traversal without assuming the first forward Tab is a recovery anchor.
            next_focus = js("const a=document.activeElement;"
                            "return [a.tagName,a.closest('.inspector-actions')!==null];")
            width_reports.append({"width": width, "keyboard_refresh": True, "one_get": True, "scope_409": True,
                                  "stale_story_hidden": True, "alert_focused": True,
                                  "next_tab_tag": next_focus[0], "next_tab_inside_actions": next_focus[1]})
        watched = []
        for item in command(api + "/se/log", {"type": "performance"}):
            event = json.loads(item["message"])["message"]
            if event["method"] != "Network.requestWillBeSent":
                continue
            request = event["params"]["request"]
            target = urlsplit(request["url"])
            if target.scheme not in ("http", "https"):
                continue
            assert f"{target.scheme}://{target.netloc}" == origin, "A page read targeted another origin"
            assert request["method"] in ("GET", "HEAD"), "Browser attempted a non-read request"
            watched.append(target.path)
        assert "/api/v3/director/jobs/" + job + "/review" in watched, "Missing Chrome network observation"
        return {"browser": session["capabilities"]["browserVersion"], "widths": width_reports,
                "same_origin_read_requests": len(watched), "mutation_attempts": 0}


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve())
