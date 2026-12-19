"""No-provider browser acceptance of ordinary Review's retained export links."""
import base64
from hashlib import sha256
import json
from math import ceil, floor
import re
import shutil
import time

from cutline.v3.api import API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.audio import synthesize_offline
from cutline.v3.execution import TrustedScope
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.quality_report import DIMENSIONS
from cutline.v3.review_service import PLAYBACK_ATTESTATION, RATING_ATTESTATION
from cutline.v3.store import V3Store
from tools.v3_render_fixture import SCRIPT, fixture_manifest


def _wait(check, label, *, seconds=12):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(.1)
    raise AssertionError(f"Ordinary Review did not complete: {label}")


def _click(command, api, selector):
    element = command(api + "/element", {"using": "css selector", "value": selector})
    identifier = element["element-6066-11e4-a52e-4f735466cecf"]
    command(api + "/element/" + identifier + "/click", {})


def _foreground_review(command, api, js):
    # A reused headless window can navigate while visible but not foreground.
    # The first native pointer activation then focuses it, triggering the
    # intended scope curtain before that activation reaches private controls.
    if not js("return document.hasFocus()"):
        _click(command, api, "#review-title")
    _wait(lambda: js("return document.hasFocus()"), "native Review window foregrounded")


def _ready_review_target(js, selector):
    target = json.dumps(selector)
    _wait(lambda: js(f"const e=document.querySelector({target});"
                     "return document.hasFocus() && !!e && !e.disabled && !e.closest('[hidden]')"
                     " && e.getClientRects().length > 0;"), "current scoped Review target visible: " + selector)
    js(f"document.querySelector({target}).scrollIntoView({{block:'center',behavior:'instant'}});")
    _wait(lambda: js(f"const e=document.querySelector({target});const r=e?.getBoundingClientRect();"
                     "return document.hasFocus() && !!r && !e.disabled && !e.closest('[hidden]')"
                     " && e.contains(document.elementFromPoint((r.left+r.right)/2,(r.top+r.bottom)/2));"),
          "scoped Review target is topmost: " + selector)


def _review_reader_state(js):
    # Hosted fixture diagnostics only; no credential, text, or media content.
    return js("return {path:location.pathname, focused:document.hasFocus(),"
              " curtain:document.querySelector('#review-scoped-content')?.hidden ?? true,"
              " indexHidden:document.querySelector('#review-index')?.hidden ?? true,"
              " detailHidden:document.querySelector('#review-detail')?.hidden ?? true,"
              " status:document.querySelector('#review-status')?.textContent || null,"
              " error:document.querySelector('#review-error')?.textContent || null,"
              " listed:document.querySelectorAll('#review-runs a').length,"
              " downloads:document.querySelectorAll('#review-downloads a').length};")


def prepare_owner_export(fixture, home, *, shots=7):
    # Preparation uses the real WSGI app and worker, not fake Review
    # responses, route overrides, working-database grafts, or receipt writes.
    required = ("ffmpeg", "ffprobe", "prlimit")
    if not all(shutil.which(name) for name in required):
        raise RuntimeError("Ordinary Review export browser check requires FFmpeg/ffprobe/prlimit; no skip.")
    planned_audio = synthesize_offline(SCRIPT, home / "review-export-planning.wav")
    plan = fixture.plan(manifest=fixture_manifest(shots, speech_metadata=planned_audio))
    status, _, admitted = fixture.admit(plan, request_id="ordinary-owner-export-browser")
    assert status == 201, (status, admitted.get("code", "NO_API_CODE"))
    run = admitted["id"]
    assert re.fullmatch(r"[a-f0-9-]{36}", run)
    run_url = "/api/v3/runs/" + run
    assert fixture.call(run_url)[2]["exports"] == []
    worker = WorkspaceWorker(fixture.studio, None, "default", fixture.root)
    for _ in range(48):
        if not worker.tick():
            break
    else:
        raise AssertionError("Ordinary offline worker did not reach idle in 48 ticks.")

    status, _, observed = fixture.call(run_url)
    assert status == 200 and observed["state"] == "review"
    assert observed["production_qualified"] is False
    graph = V3Store(fixture.root, TrustedScope("owner", "default"))
    assets = AssetStore(graph)
    entries = {entry["label"]: entry for entry in observed["exports"]}
    assert len(observed["exports"]) == 3 and set(entries) == {"Clean video", "Captions", "Technical evidence"}
    report = assets.get(graph.artifact_for_run(run, "_verification"))
    proof = json.loads(assets.path(report, verify=True).read_bytes())
    assert proof["video"]["frame_count"] == 720 and proof["creative_status"] == "not_reviewed"
    expected = {}
    for logical, label, name in (
        ("_render", "Clean video", "video.mp4"), ("_captions", "Captions", "captions.vtt")
    ):
        revision = assets.get(graph.artifact_for_run(run, logical))
        assert entries[label]["revision_id"] == revision.revision_id
        assert entries[label]["url"] == run_url + "/exports/" + revision.revision_id
        expected[label] = (revision, name)

    return run, observed, proof, expected


def check_retained_caption_paint(command, api, cdp, js, home, width):
    """Observe native on-cue compositor pixels; not OCR or perceptual approval."""
    sidecar = home / f"ordinary-review-downloads-{width}" / "captions.vtt"
    # This exact file was already validated against the committed SHA-256.
    timestamp = r"(\d+:\d{2}:\d{2}\.\d{3})"
    cues = []
    for block in sidecar.read_text(encoding="utf-8").strip().split("\n\n"):
        rows = block.splitlines()
        for i, row in enumerate(rows):
            match = re.fullmatch(timestamp + " --> " + timestamp, row)
            if match and rows[i + 1:]:
                cues.append((*match.groups(), "\n".join(rows[i + 1:])))
                break
    assert cues, "the retained caption file has no selectable exact cue"
    start_stamp, end_stamp, cue_text = max(cues, key=lambda cue: (cue[2].count("\n"), len(cue[2])))

    def seconds(stamp):
        h, m, s = stamp.split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)

    start, end = seconds(start_stamp), seconds(end_stamp)
    at = (start + end) / 2
    assert start < at < end
    player = "document.querySelector('#review-video')"
    js("const v=" + player + ";v.scrollIntoView({block:'center',behavior:'instant'});")
    _wait(lambda: js("const v=" + player + ";return v.readyState>=1 && v.textTracks.length===1 "
                     "&& !!v.querySelector('track[src]') && v.paused && document.hasFocus()"),
          "the retained Review player is ready for an on-cue sample", seconds=4)
    original = js("const v=" + player + ";"
                  "return {controls:v.controls,stock:v.hasAttribute('controls'),mode:v.textTracks[0].mode};")
    assert original["controls"] is True and original["stock"] is True
    assert original["mode"] in {"disabled", "hidden", "showing"}
    try:
        _check_paused_caption_paint(command, api, cdp, js, width, player, at, start, end,
                                    start_stamp, end_stamp, cue_text)
    finally:
        js("const v=" + player + ";v.controls=true;v.textTracks[0].mode=" + json.dumps(original["mode"]) + ";")
        assert js("const v=" + player + ";"
                  "return {controls:v.controls,stock:v.hasAttribute('controls'),mode:v.textTracks[0].mode};") == original


def _check_paused_caption_paint(command, api, cdp, js, width, player, at, start, end,
                                start_stamp, end_stamp, cue_text):
    js(f"const v={player};v.textTracks[0].mode='hidden';v.currentTime={at};")
    cue_match = (
        f"const v={player};return v.paused && !v.seeking && v.readyState>=2 && "
        f"Math.abs(v.currentTime-{at})<0.01 && Array.from(v.textTracks[0].activeCues||[]).some(c=>"
        f"Math.abs(c.startTime-{start})<0.002 && Math.abs(c.endTime-{end})<0.002"
        f" && c.text==={json.dumps(cue_text)})"
    )
    _wait(lambda: js(cue_match), "retained exact on-cue frame is paused", seconds=4)
    rect = ("const v=" + player + ",r=v.getBoundingClientRect();"
            "return {x:r.x,y:r.y,w:r.width,h:r.height,sx:scrollX,sy:scrollY,vw:innerWidth,vh:innerHeight};")
    original_rect = js(rect)
    bounds = dict(original_rect)
    for coord, extent in (("x", "w"), ("y", "h")):
        low = ceil(bounds[coord])
        bounds[extent] = floor(bounds[coord] + bounds[extent]) - low
        bounds[coord] = low
    assert bounds["vw"] == width and 0 <= bounds["x"] < bounds["x"]+bounds["w"] <= width
    assert 0 <= bounds["y"] < bounds["y"]+bounds["h"] <= bounds["vh"]
    assert bounds["w"] >= 100 and bounds["h"] >= 100
    # Sample the lower player through its full integral bottom edge. The
    # earlier four-pixel inset cut off the observed paint; UA controls are
    # off for all three captures, so no controls-only inset is needed.
    pad_x, pad_top = 4, bounds["h"] // 3
    box = {"x": bounds["x"] + bounds["sx"] + pad_x,
           "y": bounds["y"] + bounds["sy"] + pad_top,
           "width": bounds["w"] - 2*pad_x,
           "height": bounds["h"] - pad_top, "scale": 1}
    actual_bottom = original_rect["y"] + original_rect["h"] + original_rect["sy"]
    captured_bottom = box["y"] + box["height"]
    assert 0 <= actual_bottom - captured_bottom < 1
    assert js("const v=" + player + ",r=v.getBoundingClientRect();"
              "return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===v;")

    def settled_paint(mode):
        acknowledged = command(api + "/execute/async", {
            "script": "const [mode,done]=arguments;"
                      "const v=document.querySelector('#review-video');"
                      "v.textTracks[0].mode=mode;"
                      "requestAnimationFrame(()=>requestAnimationFrame(()=>done(v.textTracks[0].mode)));",
            "args": [mode]})
        assert acknowledged == mode and js(cue_match)
        assert js("const v=" + player + ";return !v.controls && !v.hasAttribute('controls');")
        assert js(rect) == original_rect
        data = cdp("Page.captureScreenshot", format="png", fromSurface=True,
                   captureBeyondViewport=False, clip=box)["data"]
        raw = base64.b64decode(data, validate=True)
        assert 24 <= len(raw) <= 1_000_000 and raw[:8] == b"\x89PNG\r\n\x1a\n"
        assert raw[12:16] == b"IHDR" and (
            int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")
        ) == (box["width"], box["height"])
        assert js(rect) == original_rect and js(cue_match)
        return data, raw

    js("const v=" + player + ";v.controls=false;")
    try:
        hidden_before, _ = settled_paint("hidden")
        shown, shown_bytes = settled_paint("showing")
        hidden_after, _ = settled_paint("hidden")
    finally:
        js("const v=" + player + ";v.controls=true;")
    assert js(rect) == original_rect and js(cue_match)
    # Decode only the three captured images in the browser. No screenshot,
    # pixels, cue text, raw response URL or identifier are printed.
    delta = command(api + "/execute/async", {
        "script": """const [images,done]=arguments;
            Promise.all(images.map(async text=>{
                const raw=Uint8Array.from(atob(text),c=>c.charCodeAt(0));
                const img=await createImageBitmap(new Blob([raw],{type:'image/png'}));
                const c=document.createElement('canvas');c.width=img.width;c.height=img.height;
                const ctx=c.getContext('2d');ctx.drawImage(img,0,0);img.close();
                return [c.width,c.height,ctx.getImageData(0,0,c.width,c.height).data];
            })).then(([a,b,c])=>{
                if(a[0]!==b[0]||b[0]!==c[0]||a[1]!==b[1]||b[1]!==c[1]) return done(null);
                let stable=true,count=0,left=a[0],top=a[1],right=-1,bottom=-1;
                for(let i=0;i<a[2].length;i+=4){
                    let changed=false;
                    for(let ch=0;ch<3;ch++){
                        if(a[2][i+ch]!==c[2][i+ch])stable=false;
                        if(Math.abs(a[2][i+ch]-b[2][i+ch])>=20)changed=true;
                    }
                    if(changed){count++;const x=(i/4)%a[0],y=Math.floor(i/4/a[0]);
                        left=Math.min(left,x);right=Math.max(right,x);
                        top=Math.min(top,y);bottom=Math.max(bottom,y);}
                }
                done({stable,count,left,top,right,bottom,w:a[0],h:a[1]});
            },()=>done(null));""",
        "args": [[hidden_before, shown, hidden_after]]})
    # Strict A/B/A rejects an unstable control or video frame. Changed
    # pixels entirely inside the crop are evidence of on-cue native paint,
    # not that a viewer can read every character or assess its accuracy.
    assert delta and delta["stable"] and delta["count"] >= 25, (width, delta)
    assert (delta["w"], delta["h"]) == (box["width"], box["height"])
    assert 0 < delta["left"] <= delta["right"] < delta["w"]-1 and (
        0 < delta["top"] <= delta["bottom"] < delta["h"]-1), (width, delta)
    assert abs(delta["left"] + delta["right"] - (delta["w"] - 1)) <= delta["w"] / 3, (width, delta)
    print(f"PASS: retained native caption paint at {width}px; cue {start_stamp} to {end_stamp}; "
          f"paused={at:.3f}s; retained lines={cue_text.count(chr(10)) + 1}; "
          f"video={bounds['w']}x{bounds['h']}; crop={delta['w']}x{delta['h']}; "
          f"delta bounds={delta['left']},{delta['top']},{delta['right']},{delta['bottom']}; "
          f"lower player edge={actual_bottom:.3f}, crop edge={captured_bottom:g} CSS px; "
          f"unchanged rows above lower edge={delta['h'] - 1 - delta['bottom']}; "
          f"shown screenshot SHA-256={sha256(shown_bytes).hexdigest()}. "
          "No legibility, accuracy or human perceptual result.", flush=True)


def check_owner_export(fixture, command, api, cdp, js, home, page):
    run, observed, proof, expected = prepare_owner_export(fixture, home)
    run_url = "/api/v3/runs/" + run
    for width in (320, 390):
        directory = home / f"ordinary-review-downloads-{width}"
        directory.mkdir(mode=0o700)
        cdp("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(directory))
        run_link = f'#review-runs a[href^="/reviews/{run}?"]'
        review_path = "/reviews/" + run
        page("/reviews", width, f"document.querySelector({json.dumps(run_link)})")
        try:
            _foreground_review(command, api, js)
            _ready_review_target(js, run_link)
            _click(command, api, run_link)
            _wait(lambda: js("return location.pathname") == review_path, "native Review list link followed")
            _foreground_review(command, api, js)
            _wait(lambda: js("return !document.querySelector('#review-downloads').closest('[hidden]')"
                             " && document.querySelectorAll('#review-downloads a').length === 3"),
                  "three visible verified ordinary Review links")
        except AssertionError as error:
            raise AssertionError((str(error), width, _review_reader_state(js))) from error
        assert js("return innerWidth === " + str(width) +
                  " && document.documentElement.scrollWidth <= innerWidth")
        assert js("return document.getElementById('private-native-evidence').hidden")
        summary = "#review-story-steps summary"
        _ready_review_target(js, summary)
        target = command(api + "/element", {"using": "css selector", "value": summary})
        identifier = target["element-6066-11e4-a52e-4f735466cecf"]
        command(api + "/element/" + identifier + "/value", {"text": "\ue007" if width == 320 else "\ue00d"})
        _wait(lambda: js("return document.querySelector('#review-story-steps').open"),
              "keyboard opened saved story and steps")
        assert js("return document.activeElement === document.querySelector('#review-story-steps summary')")
        assert js("return document.querySelector('#review-steps').tagName === 'OL'"
                  " && document.querySelector('#review-steps').getAttribute('aria-labelledby') === 'review-steps-title'")
        labels = js("return Array.from(document.querySelectorAll('#review-steps li'), li => li.innerText)")
        # This real ordinary fixture is fixed at seven visual steps, one voice
        # and one silence in compiler order, then its four local export steps.
        # Verify persisted order separately so an equivalent DOM sort cannot pass.
        assert [(node["kind"], node["state"]) for node in observed["nodes"]] == [
            ("video", "done")] * 7 + [(kind, "done") for kind in
                ("audio", "silence", "timeline", "render", "captions", "verify")]
        assert labels == [f"Shot step {number}: Complete" for number in range(1, 8)] + [
            "Narration: Complete", "Silence: Complete", "Timeline: Complete",
            "Render: Complete", "Captions: Complete", "Technical check: Complete"]
        assert not any(node["node_id"] in labels[i] for i, node in enumerate(observed["nodes"]))
        assert js("return document.documentElement.scrollWidth <= innerWidth")
        for label, (revision, name) in expected.items():
            path = run_url + "/exports/" + revision.revision_id
            selector = f'#review-downloads a[href^="{path}?"]'
            href = js(f"return document.querySelector({json.dumps(selector)})?.getAttribute('href')")
            assert href == path + "?workspace_scope=default&review_scope=owner%2Fdefault"
            assert js(f"return document.querySelector({json.dumps(selector)}).textContent") == "Download " + label.lower()
            _ready_review_target(js, selector)
            _click(command, api, selector)
            file = directory / name
            _wait(lambda: file.is_file() and file.stat().st_size == revision.size_bytes,
                  name, seconds=20)
            actual = file.read_bytes()
            assert sha256(actual).hexdigest() == revision.sha256
            assert (actual[4:8] == b"ftyp" if name == "video.mp4"
                    else actual.startswith(b"WEBVTT") and b" --> " in actual)
        assert {item.name for item in directory.iterdir()} == {name for _, name in expected.values()}
        check_retained_caption_paint(command, api, cdp, js, home, width)
        _ready_review_target(js, "#review-technical summary")
        _click(command, api, "#review-technical summary")
        _wait(lambda: js("return document.querySelector('#review-technical').open"
                         " && !document.querySelector('#review-technical-read').disabled"),
              "owner technical section expanded")
        _ready_review_target(js, "#review-technical-read")
        _click(command, api, "#review-technical-read")
        _wait(lambda: js("return document.querySelector('#review-technical-status').textContent"
                         ".includes('checks passed for this exact saved export')"),
              "current owner technical coverage")
        summary = js("return document.querySelector('#review-technical-evidence').innerText")
        assert f"{proof['motion_evidence']['sample_count']} samples across the video" in summary
        assert "final words were not checked" in summary and "Continuous black or frozen footage checks" in summary
        assert js("return document.documentElement.scrollWidth <= innerWidth")

    assert fixture.call(run_url + "/reviews")[2]["sessions"] == []
    check_evidence_playback(fixture, command, api, cdp, js, home, page, run_url, run, observed["timeline"])
    with fixture.root.tx(False) as cx:
        assert cx.execute("SELECT count(*) FROM budget_records").fetchone()[0] == 0
        assert cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0] == 0
    print("PASS: ordinary owner Review saved MP4 and nonempty VTT via real Chrome at 320/390 CSS pixels; "
          "saved file sizes and SHA-256s match the committed output; coverage limits are visible. "
          "No creative rating or spend.",
          flush=True)


def check_evidence_playback(fixture, command, api, cdp, js, home, page, run_url, run, timeline):
    # Direct fixture setup via the genuine scoped WSGI service. The headless
    # browser is separately limited to GET/HEAD for the entire harness.
    scope = {"HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/default"}

    def save(path, **fields):
        status, _, view = fixture.call(path, headers=scope, data={"api_version": API_VERSION, **fields})
        assert status in (200, 201), (status, view.get("code"))
        return view

    session = save(run_url + "/review-sessions", request_id="browser-interval-session")
    endpoint = run_url + "/review-sessions/" + session["session_id"]
    for i, (start, end) in enumerate(((224, 225), (300, 330))):
        session = save(endpoint + "/evidence", request_id=f"browser-interval-{i}",
                       kind="temporal_segment", start_frame=start, end_frame=end,
                       attestation=PLAYBACK_ATTESTATION,
                       note="<b>Fixture finding</b>: programmatically seeded, not a human review.")
    judgments = []
    for index, dimension in enumerate(DIMENSIONS):
        applies = dimension in session["applicable_dimensions"]
        verdict = ("fail" if index == 0 else "inconclusive") if applies else "not_applicable"
        judgments.append({"dimension": dimension, "status": verdict, "score": 3 if verdict == "fail" else None,
                          "critical": False, "reason": "Test fixture finding, not a human rating.",
                          "evidence": [session["evidence"][index]["id"]] if index < 2 else []})
    exact = save(endpoint + "/submit", request_id="browser-interval-review",
                 dimensions=judgments, attestation=RATING_ATTESTATION)
    assert exact["quality_accepted"] is False and exact["current_creative_status"] == "fail"
    result = "#review-result-dimensions"
    selector = result + " .status-fail .observation-jump"
    location = f"/reviews/{run}?session={session['session_id']}&workspace_scope=default&review_scope=owner%2Fdefault"
    for width in (320, 390, 1280):
        page(location, width, f"document.querySelector({json.dumps(selector)})?.disabled === false")
        _foreground_review(command, api, js)
        _ready_review_target(js, selector)
        button = command(api + "/element", {"using": "css selector", "value": selector})
        key = button["element-6066-11e4-a52e-4f735466cecf"]
        assert js(f"return document.querySelector({json.dumps(selector)}).textContent") == (
            "Jump to 00:07.467 to 00:07.500 (frames 224 to 225, end excluded)")
        assert js(f"return document.querySelector({json.dumps(selector)}).getAttribute('aria-controls')") == "review-video"
        assert js(f"return document.querySelector({json.dumps(result + ' .status-fail b')}) === null")
        assert "No linked playback evidence" in js(f"return document.querySelector({json.dumps(result)}).innerText")
        # WebDriver sends a real keyboard activation, not a direct call to the
        # click handler; the native player receives focus and stays paused.
        activation = "\ue007" if width != 390 else "\ue00d"  # Enter or Space
        command(api + "/element/" + key + "/value", {"text": activation})
        _wait(lambda: js("return document.querySelector('#review-evidence-playback-status').textContent"
                         ".includes('Playback positioned at 00:07.467')"), "checked evidence jump")
        _wait(lambda: js("const v=document.querySelector('#review-video');"
                         "return v.paused && !v.seeking && document.activeElement===v"
                         " && Math.abs(v.currentTime-224/30) < 1/30"), "native paused seek")
        assert js("return document.documentElement.scrollWidth <= innerWidth")

    # A genuine scoped recheck after focus restores keyboard access but does
    # not start playback or move the native player's exact position.
    js("window.dispatchEvent(new Event('focus'));")
    _wait(lambda: js(f"return !document.querySelector('#review-detail').hidden"
                     f" && document.querySelector({json.dumps(selector)}).disabled===false"
                     f" && document.querySelector('#review-video').paused"), "same-scope Review restored")
    assert js("return Math.abs(document.querySelector('#review-video').currentTime-224/30) < 1/30")

    # Use the already-hashed, separate retained caption sidecar to choose one
    # real crossing; do not infer that the fixture jump above is a cut.
    text = (home / "ordinary-review-downloads-320" / "captions.vtt").read_text()
    times = re.findall(r"(\d+:\d{2}:\d{2}\.\d{3}) --> (\d+:\d{2}:\d{2}\.\d{3})", text)

    def seconds(stamp):
        hours, minutes, rest = stamp.split(":")
        return int(hours) * 3600 + int(minutes) * 60 + float(rest)

    candidates = [(min(cut-a, b-cut), cut, a, b) for a, b in ((seconds(a), seconds(b)) for a, b in times)
                  for cut in (entry["start_frame"] / 30 for entry in timeline["video"][1:]) if a < cut < b]
    assert candidates, "actual saved captions must include a cue crossing a video cut"
    _, cut, start, end = max(candidates)
    js("const v=document.querySelector('#review-video');v.textTracks[0].mode='hidden';v.currentTime=0;"
       "const button=document.createElement('button');button.id='test-play-saved-video';"
       "button.textContent='Play test video';button.onclick=()=>{button.remove();void v.play()};"
       "document.querySelector('.review-playback').append(button);")
    _wait(lambda: js("const v=document.querySelector('#review-video');"
                     "return !v.seeking && v.currentTime===0 && !!v.textTracks[0].cues?.length"), "authentic loaded VTT")
    # Record native active-cue observations during a continuous 1x play.
    js(f"const v=document.querySelector('#review-video');window.fixtureCueSides=[false,false];"
       f"v.addEventListener('timeupdate',()=>{{const cue=[...v.textTracks[0].activeCues].some(c=>"
       f"Math.abs(c.startTime-{start})<0.002 && Math.abs(c.endTime-{end})<0.002);"
       f"if(cue)window.fixtureCueSides[v.currentTime<{cut}?0:1]=true;}});")
    _click(command, api, "#test-play-saved-video")
    _wait(lambda: js("return document.querySelector('#review-video').ended"), "one continuous full native play", seconds=36)
    assert js("const v=document.querySelector('#review-video');return v.playbackRate===1 && v.played.length===1"
              " && v.played.start(0)<0.1 && v.played.end(0)>v.duration-0.1"
              " && window.fixtureCueSides.every(Boolean) && !document.querySelector('#review-evidence-attest').checked")

    # Exercise loss of the real active workspace without rewriting the run.
    another = fixture.studio.workspaces.create("Browser evidence detached workspace")
    cdp("Network.setCookie", name="reelfurnace-workspace", value=another, domain="127.0.0.1", path="/")
    try:
        js(f"document.querySelector({json.dumps(selector)}).click()")
        _wait(lambda: js("const v=document.querySelector('#review-video');"
                         "return document.querySelector('#review-detail').hidden && !v.hasAttribute('src') && !v.querySelector('track')"
                         " && document.querySelector('#review-result-dimensions .observation-jump').disabled"),
              "different real workspace cannot seek buffered media")
    finally:
        cdp("Network.deleteCookies", name="reelfurnace-workspace", domain="127.0.0.1", path="/")
    restored = fixture.call(endpoint, headers=scope)
    assert restored[0] == 200 and restored[2]["review"] == exact["review"]
    assert restored[2]["evidence"] == exact["evidence"]
    with fixture.root.tx(False) as cx:
        assert cx.execute("SELECT count(*) FROM v3_review_sessions").fetchone()[0] == 1
        assert cx.execute("SELECT count(*) FROM v3_review_evidence").fetchone()[0] == 2
        assert cx.execute("SELECT count(*) FROM v3_review_decisions").fetchone()[0] == 1
    print("PASS: real Chrome scoped dimension links and native full playback through an active cross-cut VTT cue; "
          "read-only, synthetic media, no human or production judgment.", flush=True)
