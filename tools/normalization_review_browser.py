"""Real mobile Chrome acceptance for the normal offline narration controls."""
from contextlib import ExitStack
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
import os
import threading
from unittest.mock import patch
from wsgiref.simple_server import make_server

from cutline.db import Store
from cutline.server import Quiet, Studio
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.offline_normalization_review import URL
from test_v3_offline_normalization_review import configured_parent
from review_export_browser import _click, _wait


def check_normalization_review(command, api, cdp, js, home):
    with ExitStack() as stack:
        root = home / "normalization-browser"
        root.mkdir(mode=0o700)
        environment, native, parent = configured_parent(root)
        stack.enter_context(patch.dict(os.environ, environment))
        app = Store(root / "studio", allow_legacy_key=False)
        studio = Studio(app, "browser-fixture")
        worker = WorkspaceWorker(studio, None, "default", app)
        assert studio.v3_offline_normalization is not None
        mutations = []

        def serve(environ, start):
            if environ["REQUEST_METHOD"] not in {"GET", "HEAD"}:
                assert environ["REQUEST_METHOD"] == "POST" and environ["PATH_INFO"] == URL
                mutations.append(environ["PATH_INFO"])
            return studio(environ, start)

        server = stack.enter_context(make_server("127.0.0.1", 0, serve, handler_class=Quiet))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(server.shutdown)
        owner = "http://127.0.0.1:" + str(server.server_port)
        owner_headers = {"Authorization": studio.credential}
        cdp("Network.setExtraHTTPHeaders", headers=owner_headers)

        def page(width, *, ready=False):
            cdp("Emulation.setDeviceMetricsOverride", width=width, height=844, deviceScaleFactor=1, mobile=True)
            command(api + "/url", {"url": owner + "/reviews"})
            # Reused headless Chrome can navigate visibly while unfocused.
            # Its first native click takes window focus, which deliberately
            # hides and reflows private controls until scope is rechecked.
            # Foreground via the persistent, non-action heading first; keep
            # both consent and Start as separate native protected clicks.
            _click(command, api, "#review-title")
            _wait(lambda: js("const w=document.querySelector('#normalization-workbench');"
                             "return document.hasFocus() && !!w && !w.closest('[hidden]')"
                             " && w.getClientRects().length > 0"),
                  "normalization workbench and verified scope visible")
            if ready:
                _wait(lambda: js("const c=document.querySelector('#normalization-confirm');"
                                 "return document.hasFocus() && !c.disabled && !c.closest('[hidden]')"
                                 " && c.getClientRects().length > 0"
                                 " && document.querySelector('#normalization-status').textContent.includes('Original verified.')"),
                      "interactive authenticated original and explicit normalization confirmation")
            assert js("return innerWidth === " + str(width) + " && document.documentElement.scrollWidth <= innerWidth")

        page(320, ready=True)
        assert not mutations and not worker.tick()
        assert js("return document.querySelector('#normalization-start').disabled")
        assert js("return document.querySelector('#normalization-result').hidden")
        js("document.querySelector('#normalization-confirm').scrollIntoView({block:'center',behavior:'instant'});")
        _wait(lambda: js("const c=document.querySelector('#normalization-confirm');const r=c.getBoundingClientRect();"
                         "return document.hasFocus() && !c.disabled && !c.closest('[hidden]')"
                         " && document.elementFromPoint((r.left+r.right)/2,(r.top+r.bottom)/2)===c"),
              "native checkbox is the topmost target in the focused window")
        _click(command, api, "#normalization-confirm")
        assert js("return document.querySelector('#normalization-confirm').checked"
                  " && !document.querySelector('#normalization-start').disabled")
        assert js("window.dispatchEvent(new Event('focus'));return document.querySelector('#review-scoped-content').hidden"
                  " && document.querySelector('#normalization-confirm').disabled"
                  " && document.querySelector('#normalization-start').disabled")
        _wait(lambda: js("const b=document.querySelector('#normalization-start');"
                         "return !b.closest('[hidden]') && !b.disabled"
                         " && document.querySelector('#normalization-confirm').checked"),
              "exact same-scope proof retains consent before any explicit Start")
        assert not mutations
        _click(command, api, "#normalization-start")
        _wait(lambda: js("return document.querySelector('#normalization-status').textContent.includes('Queued')"),
              "authenticated on-page normalization confirmation")
        assert mutations == [URL]

        work_ticks = 0
        with patch("cutline.v3.speech_media._fixture_take",
                   side_effect=AssertionError("No new voice for the comparison")) as speech:
            for _ in range(5):
                if not worker.tick():
                    break
                work_ticks += 1
            else:
                raise AssertionError("Owner normalization did not return idle within five work ticks")
            speech.assert_not_called()
        # Chrome may already be polling. Join the same single-threaded loopback
        # server, instead of invoking Studio on a second thread and competing
        # with Chrome for the process-wide nonblocking normalization read slot.
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=15)
        try:
            connection.request("GET", URL, headers={**owner_headers, "X-Cutline-Workspace": "default",
                                                    "X-Cutline-Review-Scope": "owner/default"})
            response = connection.getresponse()
            http_status = response.status
            scope_ok = (response.getheader("X-Cutline-Workspace") == "default"
                        and response.getheader("X-Cutline-Review-Scope") == "owner/default")
            raw = response.read(16_385)
        except (HTTPException, OSError):
            raise AssertionError(f"Normalization final GET: loopback transport error; work ticks={work_ticks}, idle=yes.") from None
        finally:
            connection.close()
        try:
            if len(raw) > 16_384:
                raise ValueError()
            payload = json.loads(raw)
        except ValueError:
            raise AssertionError(f"Normalization final GET: HTTP {http_status}, invalid or oversized JSON; "
                                 f"work ticks={work_ticks}, idle=yes.") from None
        if not isinstance(payload, dict):
            raise AssertionError(f"Normalization final GET: HTTP {http_status}, invalid envelope; work ticks={work_ticks}, idle=yes.")
        allowed_codes = ("OFFLINE_NORMALIZATION_BUSY", "OFFLINE_NORMALIZATION_UNAVAILABLE",
                         "V3_DISABLED", "WORKSPACE_CHANGED")
        allowed_states = ("ready", "queued", "running", "held", "verified")
        code = payload.get("code")
        state = payload.get("status")
        if http_status != 200 or not scope_ok or state != "verified" or payload.get("source_run_id") != parent:
            raise AssertionError(f"Normalization final GET: HTTP {http_status}, "
                                 f"code={code if code in allowed_codes else 'unrecognized'}, "
                                 f"state={state if state in allowed_states else 'unrecognized'}, "
                                 f"scope verified={scope_ok}, work ticks={work_ticks}, idle=yes.")
        assert payload["original"]["vtt"]["sha256"] == payload["normalized"]["vtt"]["sha256"]
        assert payload["original"]["mp4"]["sha256"] != payload["normalized"]["mp4"]["sha256"]
        for width in (320, 390):
            page(width)
            _wait(lambda: js("return !document.querySelector('#normalization-result').hidden"), "verified comparison after reload")
            assert js("return document.querySelector('#normalization-status').textContent.includes('level was reduced')")
            assert js("return document.querySelector('#normalization-controls').hidden")
            assert js("return document.documentElement.scrollWidth <= innerWidth")
            download = root / f"downloads-{width}"
            download.mkdir(mode=0o700)
            cdp("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(download))
            for side, element in (("original", "original"), ("normalized", "result")):
                selector = f"#normalization-{element}-video"
                url = payload[side]["mp4"]["path"] + "?workspace_scope=default&review_scope=owner%2Fdefault"
                assert js(f"return document.querySelector({json.dumps(selector)}).getAttribute('src')") == url
                # This does not listen or grade the tone. Prove real media
                # decoding can open each authenticated source in normal Review.
                js(f"document.querySelector({json.dumps(selector)}).load()")
                _wait(lambda: js(f"return document.querySelector({json.dumps(selector)}).readyState >= 1"),
                      f"Chrome {side} native playback metadata")
                for kind in ("mp4", "vtt"):
                    _click(command, api, f'#normalization-{element}-links a[href^="{payload[side][kind]["path"]}?"]')
                    file = download / f"cutline-narration-{side}.{kind}"
                    _wait(lambda: file.is_file() and file.stat().st_size == payload[side][kind]["bytes"], str(file.name))
                    assert sha256(file.read_bytes()).hexdigest() == payload[side][kind]["sha256"]
        assert mutations == [URL]  # Refresh, playback and downloads are GETs only.
        assert native.get_run(parent)["state"] == "review"
        print("PASS: exact private offline normalization submitted by owner in real Video reviews; "
              "both native sources open and MP4/VTT downloads verify at 320/390 CSS px. "
              "No new speech or human listening claim.", flush=True)
