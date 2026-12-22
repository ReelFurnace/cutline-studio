"""Private imported-plan authoring via native Chrome and genuine WSGI only."""
import base64
import json
import os
import re
from pathlib import Path
from threading import Thread
import time
from unittest.mock import patch
from wsgiref.simple_server import make_server

from cutline.db import Store
from cutline.server import Quiet, Studio
from cutline.v3.execution import TrustedScope
from cutline.v3.store import V3Store


def check_director_brief(command, api, cdp, js, home, evidence_dir=None):
    packet = json.loads((Path(__file__).resolve().parents[1] /
                         "tests/fixtures/v3_director/corpus.json").read_text())
    cases = {case["id"]: case for case in packet["cases"]}
    root = Store(home / "director-brief-data")
    with patch.dict(os.environ, {"CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_DIRECTOR_JOURNAL": "1", "CUTLINE_V3_REVIEW_UI": "1",
                                 "CUTLINE_ENABLE_LIVE": "0", "CUTLINE_PUBLIC_ACCOUNTS": "0"}):
        studio = Studio(root, "offline-director-browser-fixture")
    assert studio.v3_director_journal_enabled and studio.worker is None and studio.supervisor is None
    writes = []
    api_requests = []
    accepted_posts = {"/api/v3/director/contexts", "/api/v3/director/jobs", "/api/v3/director/duration-proposal"}

    def application(environ, respond):
        method, path = environ["REQUEST_METHOD"], environ["PATH_INFO"]
        if path.startswith("/api/"):
            api_requests.append((method, path, environ.get("HTTP_X_CUTLINE_WORKSPACE"),
                                 environ.get("HTTP_X_CUTLINE_REVIEW_SCOPE")))
        if method not in {"GET", "HEAD"}:
            writes.append((method, path))
            if method != "POST" or path not in accepted_posts:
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

    def tab_to(name, *, initial_picker=False):
        enter = "window.__cutline179RequestAudit.beginInitialTab();" if initial_picker else ""
        for _ in range(75):
            if js(enter + "return document.activeElement.id === " + json.dumps("director-" + name)):
                return
            enter = ""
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

    def set_fields(values):
        js("""for (const [name,value] of Object.entries(VALUES)) {
            const field=document.getElementById("director-"+name);
            field.value=value;
            field.dispatchEvent(new Event("change",{bubbles:true}));
        }""".replace("VALUES", json.dumps(values)))

    def check_intent_pickers(values, width):
        # Capture trusted lifecycle events before the stock listeners run.
        # Observe the actual native fetch without altering args or responses.
        lines = (Path(__file__).resolve().parents[1] / "web/director.js").read_text().splitlines()
        focus_line = lines.index('  window.addEventListener("focus", () => attempt(refresh));') + 1
        visibility_line = lines.index('    if (document.visibilityState === "visible") attempt(refresh);') + 1
        source_lines = {"focus": focus_line, "visibility": visibility_line}
        for tag, source in {
            "startup": "  controls(); refresh();",
            "manual": '  $("refresh").addEventListener("click", () => { error(""); attempt(refresh); });',
            "after-save": '      await refresh(); if (!halted) $("state-title").focus();',
        }.items():
            assert lines.count(source) == 1, tag
            source_lines[tag] = lines.index(source) + 1
        js("""const original = window.fetch, seen = [], diagnostic = [];
            const sourceLine = LIFECYCLE_LINES;
            let eventProof = null, observedLifecycle = null, phase = 'before-first-tab';
            let initialTab = false;
            const targetKind = target => target === window ? 'window' :
                target === document ? 'document' : 'other';
            function recordLifecycle(kind, event) {
                observedLifecycle = {kind, target:targetKind(event.target), trusted:event.isTrusted,
                    visible:document.visibilityState === 'visible', clock:performance.now()};
            }
            function onFocus(event) {
                recordLifecycle('focus', event);
                // Retain the actual event only for the gated first Tab traversal.
                // At fetch it must still be synchronously dispatched to the stock
                // window listener; do not accept a replayed or later element event.
                if (event.isTrusted && initialTab && phase === 'initial-tab')
                    eventProof = {kind:'focus', clock:performance.now(), event};
            }
            function onVisibility(event) {
                recordLifecycle('visibility', event);
                // Visibility remains diagnostic only; it is not a qualifying read.
            }
            function onKey(event) {
                if (!event.isTrusted) return;
                const id = event.target?.id;
                if (event.key === 'Tab') phase = initialTab ? 'initial-tab' : 'later-tab';
                else if (event.key === 'Escape') phase = 'escape';
                else if (event.key === 'Enter' && id === 'director-import-save') phase = 'required-submit-key';
                else if (id === 'director-narration-chooser') phase = 'narration-key';
                else if (id === 'director-factual-chooser') phase = 'factual-key';
            }
            function onPointer(event) {
                if (event.isTrusted && event.pointerType === 'touch')
                    phase = event.type === 'pointerdown' ? 'touch-down' : 'touch-up';
            }
            function onInvalid(event) {
                if (event.isTrusted && event.target?.id === 'director-factual')
                    phase = 'required-invalid';
            }
            window.addEventListener('focus', onFocus, true);
            document.addEventListener('visibilitychange', onVisibility, true);
            document.addEventListener('keydown', onKey, true);
            document.addEventListener('pointerdown', onPointer, true);
            document.addEventListener('pointerup', onPointer, true);
            document.addEventListener('invalid', onInvalid, true);
            window.__cutline179RequestAudit = {seen, diagnostic,
                beginInitialTab: () => { initialTab = true; },
                endInitialTab: () => { initialTab = false; eventProof = null; },
                stop: () => {
                window.fetch = original;
                window.removeEventListener('focus', onFocus, true);
                document.removeEventListener('visibilitychange', onVisibility, true);
                document.removeEventListener('keydown', onKey, true);
                document.removeEventListener('pointerdown', onPointer, true);
                document.removeEventListener('pointerup', onPointer, true);
                document.removeEventListener('invalid', onInvalid, true);
            }};
            window.fetch = function(input, options) {
                const director = location.origin + '/director.js:';
                const frames = String(new Error().stack || '').split('\\n').map(frame => frame.trim());
                const proof = eventProof;
                const synchronousFocus = proof?.event.currentTarget === window &&
                    (proof.event.eventPhase === Event.AT_TARGET || proof.event.eventPhase === Event.BUBBLING_PHASE) &&
                    (window.event == null || window.event === proof.event);
                const stock = WIDTH === 390 && initialTab && phase === 'initial-tab' &&
                    synchronousFocus && performance.now() - proof.clock < 500 &&
                    frames.some(frame => frame.startsWith('at refresh (' + director) ||
                                         frame.startsWith('at async refresh (' + director)) &&
                    frames.some(frame => frame.includes(director + sourceLine[proof.kind] + ':'));
                const bound = stock && input === '/api/v3/director/jobs' &&
                    options?.method === 'GET' && options.credentials === 'same-origin' &&
                    options.cache === 'no-store' && options.redirect === 'error' &&
                    !Object.hasOwn(options, 'body') &&
                    options.headers?.['X-Cutline-Workspace'] === 'default' &&
                    options.headers?.['X-Cutline-Review-Scope'] === 'owner/default';
                if (diagnostic.length < 8) {
                    // Exact recognized external-script URL and numeric source line,
                    // independent of its function-name prefix or surrounding parentheses.
                    const calls = Object.entries(sourceLine).filter(([,line]) =>
                        frames.some(frame => frame.includes(director + line + ':'))).map(([tag]) => tag);
                    const event = observedLifecycle;
                    const delta = event ? performance.now() - event.clock : null;
                    diagnostic.push({phase, calls, get:options?.method === 'GET',
                        history:input === '/api/v3/director/jobs',
                        signature:options?.credentials === 'same-origin' && options.cache === 'no-store' &&
                            options.redirect === 'error' && !Object.hasOwn(options, 'body'),
                        workspace:options?.headers?.['X-Cutline-Workspace'] === 'default',
                        scope:options?.headers?.['X-Cutline-Review-Scope'] === 'owner/default',
                        refreshNamed:frames.some(frame => frame.startsWith('at refresh (' + director) ||
                            frame.startsWith('at async refresh (' + director)),
                        lifecycle:event && {kind:event.kind, target:event.target, trusted:event.trusted,
                            visible:event.visible, lag:delta < 25 ? 'under-25ms' : delta < 500 ? 'under-500ms' : 'stale'},
                        focusDispatch:Boolean(synchronousFocus), bound:Boolean(bound)});
                }
                if (bound) eventProof = null; // One accepted read per observed event.
                seen.push(bound ? proof.kind : null);
                return Reflect.apply(original, this, arguments);
            };""".replace("LIFECYCLE_LINES", json.dumps(source_lines)).replace("WIDTH", str(width)))
        try:
            exercise_intent_pickers(values, width)
        finally:
            js("""window.__cutline179RequestAudit.stop();
                delete window.__cutline179RequestAudit;""")

    def exercise_intent_pickers(values, width):
        # Both real DOM controls enhance in place; their form values and native
        # validity still belong to the original selects. The duration control
        # and the existing submit/retry path must not change.
        assert js("return [...document.querySelectorAll('main .choice-trigger')].map(x=>x.id)") == [
            "director-narration-chooser", "director-factual-chooser"]
        for field, label in (("narration", "Narration"), ("factual", "Factual intent")):
            prefix = "document.getElementById(" + json.dumps("director-" + field + "-chooser") + ")"
            assert js("return " + prefix + ".getAttribute('aria-label')") == label
            assert js("return " + prefix + ".type") == "button"
        assert js("return document.getElementById('director-factual').required")
        assert js("return document.getElementById('director-factual-chooser').getAttribute('aria-required') === 'true'")
        start = len(api_requests)

        def call_counts(*, end_initial_tab=False):
            leave = "window.__cutline179RequestAudit.endInitialTab();" if end_initial_tab else ""
            return len(api_requests), js(leave + "return window.__cutline179RequestAudit.seen.length")

        def opened(field):
            return f"document.getElementById('director-{field}-chooser-list').matches(':popover-open')"

        def focused(field):
            return f"document.activeElement.id === 'director-{field}-chooser'"

        def choose(field, value, index_key):
            assert js("return " + focused(field))
            key("\ue007")
            wait(opened(field))
            key(index_key)
            key("\ue007")
            wait(f"document.getElementById('director-{field}').value === " + json.dumps(value))
            assert js("return " + focused(field)) and not js("return " + opened(field))

        try:
            tab_to("narration-chooser", initial_picker=True)
        finally:
            before_open = call_counts(end_initial_tab=True)
        key("\ue007")
        wait(opened("narration"))
        rect = js("const r=document.getElementById('director-narration-chooser-list').getBoundingClientRect();"
                  "return [r.left,r.right,r.top,r.bottom,innerWidth,innerHeight]")
        assert 0 <= rect[0] < rect[1] <= rect[4] and 0 <= rect[2] < rect[3] <= rect[5], rect
        key("\ue00c")
        wait("!(" + opened("narration") + ")")
        assert call_counts() == before_open, "Opening and dismissing the picker made an API call"
        assert js("return " + focused("narration"))
        assert js("return document.getElementById('director-narration').value") == values["narration"]
        opposite = "none" if values["narration"] == "english" else "english"
        choose("narration", opposite, "\ue010" if opposite == "none" else "\ue011")
        choose("narration", values["narration"], "\ue010" if values["narration"] == "none" else "\ue011")

        key("\ue004")
        choose("factual", "", "\ue011")
        tab_to("import-save")
        before_invalid = call_counts()
        key("\ue007")
        wait(focused("factual"))
        assert call_counts() == before_invalid, "Invalid picker submission made an API call"
        assert js("return document.getElementById('director-factual').validity.valueMissing")
        assert js("return document.getElementById('director-factual-chooser').getAttribute('aria-invalid') === 'true'")
        choose("factual", values["factual"], "\ue010" if values["factual"] == "nonfiction" else "\ue015")
        assert js("return !document.getElementById('director-factual-chooser').hasAttribute('aria-invalid')")
        if width == 390:
            tab_to("narration-chooser")
            key("\ue007")
            wait(opened("narration"))
            index = 1 if opposite == "none" else 0
            x, y = js("const r=document.getElementById('director-narration-chooser-option-" + str(index) +
                      "').getBoundingClientRect();return [Math.round((r.left+r.right)/2),Math.round((r.top+r.bottom)/2)]")
            command(api + "/actions", {"actions": [{"type": "pointer", "id": "director-intent-touch",
                "parameters": {"pointerType": "touch"}, "actions": [
                    {"type": "pointerMove", "origin": "viewport", "duration": 0, "x": x, "y": y},
                    {"type": "pointerDown", "button": 0}, {"type": "pointerUp", "button": 0}]}]})
            wait("document.getElementById('director-narration').value === " + json.dumps(opposite))
            assert js("return " + focused("narration")) and not js("return " + opened("narration"))
            choose("narration", values["narration"], "\ue010" if values["narration"] == "none" else "\ue011")
        audit = js("const {seen,diagnostic}=window.__cutline179RequestAudit;return {seen,diagnostic}")
        seen, diagnostic = audit["seen"], audit["diagnostic"]
        actual = api_requests[start:]
        if width == 320:
            assert not actual and not seen, (len(actual), len(seen), seen[:8], diagnostic)
        else:
            stock_read = ("GET", "/api/v3/director/jobs", "default", "owner/default")
            actual_signature = [row == stock_read for row in actual[:8]]
            assert len(actual) <= len(seen) <= 2 and all(item == "focus" for item in seen), (
                len(actual), actual_signature, len(seen), seen[:8], diagnostic)
            assert all(row == stock_read for row in actual), (len(actual), actual_signature, len(seen), seen[:8], diagnostic)
            if seen:
                print(f"Director 390px: attributed {len(seen)} stock refresh attempt(s) during first native Tab traversal", flush=True)

    def check_intent_restore(values, page):
        # Simulate a browser without the Popover feature only on this reload.
        # The actual native selects, scoped form restore and no-submit behavior
        # still run without the enhancement; remove before the next load.
        token = cdp("Page.addScriptToEvaluateOnNewDocument",
                    source="Reflect.deleteProperty(HTMLElement.prototype,'showPopover')")["identifier"]
        try:
            command(api + "/url", {"url": page})
            wait("document.querySelector('#director-import-save')?.disabled === false")
            assert js("return !('showPopover' in HTMLElement.prototype) && !document.querySelector('main .choice-trigger')")
            for field in ("narration", "factual"):
                assert js(f"return document.getElementById('director-{field}').value") == values[field]
                assert js(f"return document.getElementById('director-{field}').tabIndex") >= 0
        finally:
            cdp("Page.removeScriptToEvaluateOnNewDocument", identifier=token)
        command(api + "/url", {"url": page})
        wait("document.querySelector('#director-import-save')?.disabled === false && "
             "document.getElementById('director-factual-chooser') !== null")
        for field in ("narration", "factual"):
            assert js(f"return document.getElementById('director-{field}').value") == values[field]
            assert js(f"return document.querySelector('#director-{field}-chooser .choice-label').textContent === "
                      f"document.getElementById('director-{field}').selectedOptions[0].label")

    def capture(name, section):
        if evidence_dir is None:
            return
        # Only fixture-own DOM targets; save a bounded browser-generated PNG,
        # not HTML, console traces, credentials, or a full session archive.
        js("document.getElementById(" + json.dumps("director-" + section) + ").scrollIntoView({block:'start',behavior:'instant'})")
        data = base64.b64decode(command(api + "/screenshot"), validate=True)
        if not 24 <= len(data) <= 2_000_000 or data[:8] != b"\x89PNG\r\n\x1a\n":
            raise AssertionError("Expected a bounded synthetic browser screenshot")
        with (evidence_dir / (name + ".png")).open("xb") as target:
            target.write(data)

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
                page = f"http://127.0.0.1:{server.server_port}/director"
                if width == 390:
                    # Reuse this scenario's normal incoming navigation for
                    # fallback. The 320px journey already saved both values
                    # through the actual chooser; one extra load re-enables it.
                    earlier = field_values(cases["silent_window_30"], "5.07")
                    prior_writes = list(writes)
                    check_intent_restore(earlier, page)
                    assert writes == prior_writes
                else:
                    command(api + "/url", {"url": page})
                cdp("Page.bringToFront")
                wait("document.visibilityState === 'visible' && document.hasFocus() && "
                     "document.querySelector('#director-import-save')?.disabled === false && "
                     "document.getElementById('director-factual-chooser') !== null")
                assert js("return innerWidth") == width
                assert js("return document.documentElement.scrollWidth <= innerWidth")
                values = field_values(cases[case_id], "0.001" if index == 0 else "5.07")
                set_fields(values)
                if width in (320, 390):
                    prior_writes = list(writes)
                    check_intent_pickers(values, width)
                    assert writes == prior_writes
                    print(f"PASS: Director intent picker at {width}px; native keys, zero picker API requests", flush=True)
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
                    capture("01-invalid-budget-mobile-320", "error")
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
                name = ("02-valid-2-shots-mobile-320", "03-valid-4-shots-mobile-390", "04-valid-7-shots-desktop-1440")[index]
                if index != 1:  # The same mobile four-shot PNG is captured from the full journey below.
                    capture(name, "state-title")
                if index == 2:
                    capture("05-7-shot-scene-breakdown-desktop-1440", "scenes")

            # The existing documented 15-second fixture fits one native
            # source shot; hold all pacing in that single visual placement.
            cdp("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
            command(api + "/url", {"url": f"http://127.0.0.1:{server.server_port}/director"})
            wait("document.querySelector('#director-import-save')?.disabled === false")
            values = field_values(cases["silent_window_15"], "")
            draft = json.loads(values["response"])
            manifest = draft["manifest"]
            first_shot = manifest["shots"][0]
            first_shot["event_ids"] = [event["id"] for event in manifest["events"]]
            first_shot["purpose"] = "Reveal the light and observe the change in one continuous take"
            first_shot["generation"]["duration_frames"] = 450
            manifest["shots"] = [first_shot]
            first_placement = manifest["timeline"]["video"][0]
            first_placement["duration_frames"] = 450
            manifest["timeline"]["video"] = [first_placement]
            values["response"] = json.dumps(draft)
            set_fields(values)
            tab_to("import-save")
            key("\ue007")
            wait("document.getElementById('director-state').textContent.includes('valid_draft') && "
                 "document.getElementById('director-state').textContent.includes('450 frames) · 1 shot')")
            assert js("return document.getElementById('director-shots').children.length") == 1
            assert js("return document.getElementById('director-audio').textContent.includes('Intentional silence')")
            capture("06-one-uninterrupted-15-second-shot-mobile-390", "state-title")

            command(api + "/url", {"url": f"http://127.0.0.1:{server.server_port}/director"})
            wait("document.querySelector('#director-import-save')?.disabled === false")
            values = field_values(cases["science_prism_30"], "5.07")
            draft = json.loads(values["response"])
            video = draft["manifest"]["timeline"]["video"]
            # Trigger the real compiler's hold rather than injecting a DOM warning.
            video[0], video[1] = video[1], video[0]
            values["response"] = json.dumps(draft)
            set_fields(values)
            tab_to("import-save")
            key("\ue007")
            wait("document.getElementById('director-issues').textContent.includes('VIDEO_PLACEMENT_ORDER')")
            # Checking the local-only confirmation must not unblock actual
            # preparation or admission of this structurally held draft.
            tab_to("local-confirm")
            assert js("return document.activeElement.id === 'director-local-confirm' && "
                      "!document.activeElement.disabled && !document.activeElement.checked")
            key("\ue00d")  # Native Space toggles this checkbox; no submit.
            wait("document.getElementById('director-local-confirm').checked && "
                 "document.activeElement.id === 'director-local-confirm'")
            assert js("return document.getElementById('director-prepare').disabled")
            assert js("return document.getElementById('director-admit').disabled")
            assert writes == [("POST", "/api/v3/director/contexts"), ("POST", "/api/v3/director/jobs")] * 5, writes
            capture("07-held-placement-order-mobile-390", "issues")
            check_create_handoff(command, api, cdp, js, wait, key, studio, server.server_port, writes,
                                 field_values(cases["science_prism_30"], "5.07"), set_fields, capture)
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


def check_create_handoff(command, api, cdp, js, wait, key, studio, port, writes,
                         journey_fields, set_fields, capture):
    """Exercise real-tab handoff boundaries and one uninterrupted keyboard import."""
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

    def stage(suffix, *, typed_brief=None):
        nonlocal current_input
        current_input = typed_brief if typed_brief is not None else brief_base + " " + suffix
        cdp("Emulation.setDeviceMetricsOverride", width=390,height=844,deviceScaleFactor=1,mobile=True)
        command(api+"/url", {"url": origin + "/create"})
        wait("document.querySelector('#create-brief-handoff-start')?.disabled === false")
        assert js("return document.getElementById('queue').disabled")
        if typed_brief is None:
            js("document.getElementById('topic').value=" + json.dumps(current_input))
        else:
            tab_to_id("topic")
            element = command(api + "/element", {"using": "css selector", "value": "#topic"})
            field = api + "/element/" + element["element-6066-11e4-a52e-4f735466cecf"]
            command(field + "/clear", {})
            tab_to_id("topic")
            command(field + "/value", {"text": current_input})
            wait("document.getElementById('topic').value === " + json.dumps(current_input))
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

    # Run an uninterrupted happy path in the same browser and same actual WSGI
    # workspace. Load the structured synthetic response separately; never put
    # the carried brief into the Director form from the harness.
    fields = dict(journey_fields)
    original_brief = fields.pop("brief")
    stage("", typed_brief=original_brief)
    assert writes == previous, writes
    apply()
    ready_brief = "document.getElementById('director-brief').value === " + json.dumps(original_brief)
    wait(ready_brief)
    assert js("return document.activeElement.id === 'director-brief' && "
              "document.getElementById('director-create-handoff').hidden")
    assert writes == previous, writes
    set_fields(fields)  # Equivalent to supplying a saved response and its synthetic form data.
    assert js("return " + ready_brief)
    tab_to_id("director-import-save")
    assert writes == previous, writes
    key("\ue007")  # First and only explicit import action in this journey.
    selected = "document.getElementById('director-state').textContent"
    saved_view = (selected + ".includes('valid_draft') && " + selected + ".includes('900 frames) · 4 shots') && "
                  + selected + ".includes('$5.07 USD · not spending approval') && "
                  + selected + ".includes('Unavailable for this offline draft') && "
                  "document.getElementById('director-brief-view').textContent === " + json.dumps(original_brief))
    wait(saved_view + " && document.activeElement.id === 'director-state-title'")
    job_path = js("return location.pathname")
    assert re.fullmatch(r"/director/director_job_[a-f0-9]{32}", job_path), job_path
    one_import = previous + [("POST", "/api/v3/director/contexts"), ("POST", "/api/v3/director/jobs")]
    assert writes == one_import, writes
    assert js("return document.getElementById('director-shots').children.length === 4")
    assert js("return document.getElementById('director-audio').textContent.includes('crosses 3 visual cuts')")
    assert js("return document.getElementById('director-admit').disabled")
    amounts = js("""return Object.fromEntries([...document.querySelectorAll('#director-state dt')]
      .map(term => [term.textContent, term.nextElementSibling.textContent]))""")
    assert amounts["Planning budget ceiling"] == "$5.07 USD · not spending approval"
    assert amounts["Paid generation estimate"] == "Unavailable for this offline draft; no spending authorization"
    assert amounts["Authorized paid exposure"] == "No paid spending authorized"
    assert "$0.00" not in (amounts["Paid generation estimate"] + amounts["Authorized paid exposure"])
    capture("03-valid-4-shots-mobile-390", "state-title")
    # Genuine reload happens only after the continuous journey succeeds; it
    # reads the same saved job and is not an import, render or purchase.
    command(api + "/refresh", {})
    wait(saved_view + " && !document.getElementById('director-import-fields').disabled")
    assert js("return location.pathname") == job_path
    assert writes == one_import, writes
    print("PASS: typed brief → explicit carry and apply → explicit supplied-response import → same persisted four-shot Review; "
          "no write before import, exactly two scoped import POSTs, GET-only reload.", flush=True)

    # One real local input rejection in this same Chrome/WSGI fixture. No
    # renderer, media source setup, provider, or extra browser startup.
    command(api + "/url", {"url": origin + "/director"})
    wait("document.querySelector('#director-import-save')?.disabled === false")
    input_fields = dict(journey_fields, modes=json.dumps(["reference_to_video"]))
    set_fields(input_fields)
    assert writes == one_import, writes
    tab_to_id("director-import-save")
    key("\ue007")
    wait("document.getElementById('director-state').textContent.includes('invalid_request') && "
         "document.getElementById('director-issues').textContent.includes('UNSUPPORTED_REQUIREMENT') && "
         "document.getElementById('director-edit-constraint-focus').disabled === false")
    held_path = js("return location.pathname")
    assert re.fullmatch(r"/director/director_job_[a-f0-9]{32}", held_path) and held_path != job_path
    two_imports = one_import + [("POST", "/api/v3/director/contexts"), ("POST", "/api/v3/director/jobs")]
    assert writes == two_imports, writes
    tab_to_id("director-edit-constraint-focus")
    key("\ue007")
    assert js("return document.activeElement.id === 'director-modes' && "
              "document.getElementById('director-source-options').open")
    actual = js("""return Object.fromEntries(["brief","modes","target","maximum","quote-cap","response"]
      .map(name=>[name,document.getElementById("director-"+name).value]))""")
    assert actual == {name: input_fields[name] for name in actual}
    assert js("return location.pathname") == held_path
    assert js("return document.getElementById('director-prepare').disabled && "
              "document.getElementById('director-admit').disabled")
    assert writes == two_imports, writes
    print("PASS: native offline cost rows are distinct; keyboard Edit constraints focused the supported field "
          "after a real scoped rejection without any additional write, run, or price assertion.", flush=True)

    # The same ordinary, enrolled Director page can check a preference-free
    # draft. A body-bearing HTTP read is not a context, job or domain write.
    command(api + "/url", {"url": origin + "/director"})
    wait("!document.getElementById('director-duration-proposal-panel').hidden")
    set_fields(journey_fields)
    tab_to_id("director-no-preferred-length")
    key("\ue00d")
    wait("document.getElementById('director-no-preferred-length').checked && "
         "document.getElementById('director-import-save').disabled")
    assert writes == two_imports

    # Correct a genuine invalid input using the keyboard on the already
    # enrolled preference-free page. No proposal HTTP request may be sent.
    tab_to_id("director-quote-cap")
    budget = command(api + "/element", {"using": "css selector", "value": "#director-quote-cap"})
    budget_path = api + "/element/" + budget["element-6066-11e4-a52e-4f735466cecf"]
    command(budget_path + "/clear", {})
    command(budget_path + "/value", {"text": "0.00"})
    tab_to_id("director-duration-proposal-check")
    key("\ue007")
    proposal_status = "document.getElementById('director-duration-proposal-status').textContent"
    wait(proposal_status + ".includes('Enter a planning budget ceiling') && "
         + proposal_status + ".includes('Nothing was sent') && document.activeElement.id === 'director-quote-cap'")
    assert writes == two_imports, writes
    retained = js("""return Object.fromEntries(["brief","target","maximum","quote-cap","sources","modes","response"]
      .map(name=>[name,document.getElementById("director-"+name).value]))""")
    assert retained == {name: ("0.00" if name == "quote-cap" else journey_fields[name]) for name in retained}
    assert js("return document.getElementById('director-import-save').disabled && "
              "JSON.parse(sessionStorage.getItem('cutline.director-ui.v1:owner/default')).pending === null")
    command(budget_path + "/clear", {})
    command(budget_path + "/value", {"text": journey_fields["quote-cap"]})
    wait(proposal_status + " === ''")
    tab_to_id("director-duration-proposal-check")
    key("\ue007")
    wait(proposal_status + ".includes('No preferred length set') && " + proposal_status +
         ".includes('planned timeline') && " + proposal_status + ".includes('No length was adopted')")
    assert writes == two_imports + [("POST", "/api/v3/director/duration-proposal")], writes
    assert js("return location.pathname === '/director' && document.getElementById('director-import-save').disabled")
    assert js("return document.getElementById('director-target').value") == journey_fields["target"]
    assert js("return JSON.parse(sessionStorage.getItem('cutline.director-ui.v1:owner/default')).pending === null")
    command(api + "/refresh", {})
    wait("!document.getElementById('director-import-fields').disabled && "
         "document.getElementById('director-no-preferred-length').checked && "
         "document.getElementById('director-import-save').disabled")
    assert js("return document.getElementById('director-duration-proposal-status').textContent === ''")
    assert js("return document.getElementById('director-target').value") == journey_fields["target"]
    tab_to_id("director-no-preferred-length")
    key("\ue00d")
    wait("!document.getElementById('director-no-preferred-length').checked && "
         "!document.getElementById('director-import-save').disabled")
    assert writes == two_imports + [("POST", "/api/v3/director/duration-proposal")], writes
    print("PASS: keyboard no-preference proposal performed one scoped HTTP read, no Director import, and did not adopt a duration.", flush=True)
    print("PASS: keyboard no-preference budget correction retained draft and focus, sent no invalid proposal, "
          "then continued through the same single validated read without import or adoption.", flush=True)
