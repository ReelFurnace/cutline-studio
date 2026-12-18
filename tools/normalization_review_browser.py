"""Real mobile Chrome acceptance for the normal offline narration controls."""
from contextlib import ExitStack
from hashlib import sha256
import json
import os
import threading
from unittest.mock import patch
from wsgiref.simple_server import make_server

from cutline.db import Store
from cutline.server import Quiet, Studio
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.offline_normalization_review import URL
from test_v3_offline_normalization_review import configured_parent, owner_request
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
        cdp("Network.setExtraHTTPHeaders", headers={"Authorization": studio.credential})

        def page(width, *, ready=False):
            cdp("Emulation.setDeviceMetricsOverride", width=width, height=844, deviceScaleFactor=1, mobile=True)
            command(api + "/url", {"url": owner + "/reviews"})
            # A visible child flag is not readiness: focus can temporarily
            # hide its entire authenticated parent while checking scope.
            _wait(lambda: js("const w=document.querySelector('#normalization-workbench');"
                             "return !!w && !w.closest('[hidden]') && w.getClientRects().length > 0"),
                  "normalization workbench and verified scope visible")
            if ready:
                _wait(lambda: js("const c=document.querySelector('#normalization-confirm');"
                                 "return !c.disabled && !c.closest('[hidden]') && c.getClientRects().length > 0"
                                 " && document.querySelector('#normalization-status').textContent.includes('Original verified.')"),
                      "interactive authenticated original and explicit normalization confirmation")
            assert js("return innerWidth === " + str(width) + " && document.documentElement.scrollWidth <= innerWidth")

        page(320, ready=True)
        assert not mutations and not worker.tick()
        assert js("return document.querySelector('#normalization-start').disabled")
        assert js("return document.querySelector('#normalization-result').hidden")
        # Diagnostic only: the browser still uses native WebDriver activation.
        js("""
            const c = document.querySelector('#normalization-confirm');
            const w = document.querySelector('#review-scoped-content');
            const b = document.querySelector('#normalization-start');
            const basic = x => x ? [x.tagName, x.id || '', x.type || ''] : [];
            const events = window.__normalizationClickTrace = [];
            const log = (kind, details = {}) => {
                const r = c.getBoundingClientRect(), x=(r.left+r.right)/2,y=(r.top+r.bottom)/2;
                events.push({kind, details, time: performance.now().toFixed(2),
                    checked:c.checked, disabled:c.disabled, startDisabled:b.disabled, hidden:w.hidden,
                    active:basic(document.activeElement), hit: basic(document.elementFromPoint(x,y)),
                    center:[x,y], scrollY, width:innerWidth, height:innerHeight,
                    visible:document.visibilityState, focused:document.hasFocus()});
                if (events.length > 100) events.shift();
            };
            const old = window.fetch;
            window.fetch = async (...args) => {
                if (args[0] !== '/api/v3/capabilities') return old(...args);
                log('scope-request');
                try {
                    const reply = await old(...args);
                    log('scope-status', {status:reply.status});
                    return reply;
                } catch (e) { log('scope-transport-stopped', {name:e.name}); throw e; }
            };
            for (const name of ['pointerdown','pointerup','mousedown','mouseup','touchstart','touchend','focus','blur',
                                 'visibilitychange','click','input','change','scroll','resize']) {
                window.addEventListener(name, e => {
                    const rect = visualViewport;
                    const coords = e.changedTouches?.[0] || e;
                    log(name, {target:basic(e.target), x:coords.clientX, y:coords.clientY,
                        prevented:e.defaultPrevented, trusted:e.isTrusted,
                        viewport:rect && [rect.offsetLeft,rect.offsetTop,rect.scale]});
                }, {capture:true});
            }
            new MutationObserver(m => log('scope-or-control-attribute', {attrs:m.map(x=>x.attributeName)}))
                .observe(w, {subtree:true, attributes:true, attributeFilter:['hidden','disabled']});
            window.__normalizationSnapshot=log;
            log('before native WebDriver click');
        """)
        try:
            _click(command, api, "#normalization-confirm")
            assert js("window.__normalizationSnapshot('after native WebDriver click');"
                      "return document.querySelector('#normalization-confirm').checked"
                      " && !document.querySelector('#normalization-start').disabled")
        except Exception:
            # No names, notes, authorization or media URLs enter the trace.
            print("NORMALIZATION_CLICK_TRACE", js("return window.__normalizationClickTrace"), flush=True)
            raise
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

        with patch("cutline.v3.speech_media._fixture_take",
                   side_effect=AssertionError("No new voice for the comparison")) as speech:
            for _ in range(5):
                if not worker.tick():
                    break
            else:
                raise AssertionError("Owner normalization did not return idle")
            speech.assert_not_called()
        payload = json.loads(owner_request(studio, URL)[2])
        assert payload["status"] == "verified" and payload["source_run_id"] == parent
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
