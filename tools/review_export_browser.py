"""No-provider browser acceptance of ordinary Review's retained export links."""
from hashlib import sha256
from itertools import islice
import json
import re
import shutil
from threading import Lock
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


def prepare_owner_export(fixture, home, *, shots=7, split_scene=False,
                         request_id="ordinary-owner-export-browser"):
    # Preparation uses the real WSGI app and worker, not fake Review
    # responses, route overrides, working-database grafts, or receipt writes.
    required = ("ffmpeg", "ffprobe", "prlimit")
    if not all(shutil.which(name) for name in required):
        raise RuntimeError("Ordinary Review export browser check requires FFmpeg/ffprobe/prlimit; no skip.")
    planned_audio = synthesize_offline(SCRIPT, home / "review-export-planning.wav")
    manifest = fixture_manifest(shots, speech_metadata=planned_audio)
    if split_scene:
        # Return to the first scene after a different one without changing the
        # selected clip durations or the cross-cut narration/silence.
        alternate = manifest["shots"][2:5]
        events = [event for shot in alternate for event in shot["event_ids"]]
        original = manifest["scenes"][0]
        original["event_ids"] = [event for event in original["event_ids"] if event not in events]
        manifest["scenes"].append({"id": "scene_1", "event_ids": events,
            "description": "A different synthetic scene between two visits to the first."})
        for shot in alternate:
            shot["scene_id"] = "scene_1"
    plan = fixture.plan(manifest=manifest)
    status, _, admitted = fixture.admit(plan, request_id=request_id)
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


class ExportDownloadWitness:
    """Bounded observation of one existing synthetic browser download."""
    def __init__(self):
        self.lock = Lock()
        self.target = None
        self.rows = []
        self.capped = False

    def arm(self, href):
        path, _, query = href.partition("?")
        with self.lock:
            self.rows = []
            self.capped = False
            self.target = (path, query)

    def disarm(self):
        with self.lock:
            self.target = None
            self.rows = []

    def snapshot(self):
        with self.lock:
            rows = tuple(tuple(row) for row in self.rows)
            return rows + (("GET_LOG_CAPPED",) if self.capped else ())

    def observe(self, environ, start):
        if environ.get("REQUEST_METHOD") != "GET":
            return start
        key = (environ.get("PATH_INFO"), environ.get("QUERY_STRING"))
        with self.lock:
            if key != self.target:
                return start
            if len(self.rows) >= 4:
                self.capped = True
                return start
            mode = environ.get("HTTP_SEC_FETCH_MODE")
            kind = ("NAVIGATION" if mode == "navigate" else
                    "MEDIA" if environ.get("HTTP_SEC_FETCH_DEST") in {"video", "track"} else "OTHER")
            row = [kind, "AWAITING_HEADERS", "UNKNOWN"]
            self.rows.append(row)

        def observed_start(status, headers, exc_info=None):
            result = start(status, headers, exc_info)
            code = status.split(" ", 1)[0]
            status_kind = {
                "200": "OK", "206": "PARTIAL_CONTENT", "302": "REDIRECT", "303": "REDIRECT",
                "307": "REDIRECT", "308": "REDIRECT", "401": "AUTH", "403": "AUTH",
                "404": "NOT_FOUND", "409": "CONFLICT", "416": "RANGE_REJECTED",
            }.get(code, "SERVER_ERROR" if code.startswith("5") else "OTHER")
            attachment = any(k.lower() == "content-disposition" and
                             v.partition(";")[0].strip().lower() == "attachment" for k, v in headers)
            with self.lock:
                row[1:] = (status_kind, "ATTACHMENT" if attachment else "NOT_ATTACHMENT")
            return result

        return observed_start


def _download_path_state(file, size_bytes, expected_names):
    try:
        named = "NAMED_MISSING"
        if file.is_file():
            named = "NAMED_RIGHT_SIZE" if file.stat().st_size == size_bytes else "NAMED_WRONG_SIZE"
        nearby = list(islice(file.parent.iterdir(), 13))
        partial = any(p.name.endswith(".crdownload") for p in nearby)
        other = any(p.name not in expected_names and not p.name.endswith(".crdownload") for p in nearby)
        return (named, "PARTIAL_PRESENT" if partial else "NO_PARTIAL",
                "OTHER_ENTRY_PRESENT" if other else "NO_OTHER_ENTRY",
                "LIST_CAPPED" if len(nearby) > 12 else "LIST_COMPLETE")
    except OSError:
        return ("FILESYSTEM_UNAVAILABLE",)


def check_owner_export(fixture, command, api, cdp, js, home, page, *, export_download):
    measure = fixture.studio.v3_compiled_storyboard_enabled
    run, observed, proof, expected = prepare_owner_export(fixture, home, split_scene=measure)
    run_url = "/api/v3/runs/" + run
    if measure:
        status, _, timing = fixture.call(run_url + "/compiled-storyboard")
        assert status == 200, timing.get("code")
        assert [scene["id"] for scene in timing["scenes"]] == ["scene_0", "scene_1", "scene_0"]
        assert [len(scene["shots"]) for scene in timing["scenes"]] == [2, 3, 2]
        narration, silence = timing["audio"]
        assert narration["kind"] == "narration" and silence["kind"] == "silence"
        assert silence["start_frame"] + silence["duration_frames"] == 720
        assert sum(0 < shot["start_frame"] < narration["duration_frames"]
                   for scene in timing["scenes"] for shot in scene["shots"]) >= 2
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
        if measure:
            storyboard = "#review-storyboard-pane > summary"
            read = "#review-storyboard-read"
            for selector in (storyboard, read):
                _ready_review_target(js, selector)
                target = command(api + "/element", {"using": "css selector", "value": selector})
                identifier = target["element-6066-11e4-a52e-4f735466cecf"]
                command(api + "/element/" + identifier + "/value", {"text": "\ue007"})
            _wait(lambda: js("return document.querySelectorAll('#review-storyboard-scenes ol > li').length === 7"
                             " && document.querySelectorAll('#review-storyboard-audio > li').length === 2"),
                  "seven measured shots, cross-cut narration and the silence row")
            assert js("return document.activeElement === document.querySelector('#review-storyboard-read')"
                      " && Array.from(document.querySelectorAll('#review-storyboard-scenes h4'),h=>h.textContent).join('|')"
                      " === 'Scene scene_0|Scene scene_1|Scene scene_0'"
                      " && document.querySelector('#review-storyboard-status').textContent.includes('0:24.000 measured duration')"
                      " && document.querySelector('#review-storyboard-audio li:last-child').textContent.includes('Intentional silence')"
                      " && !document.querySelector('#review-storyboard-caption-details').hidden")
        assert js("return document.documentElement.scrollWidth <= innerWidth")
        for label, (revision, name) in expected.items():
            path = run_url + "/exports/" + revision.revision_id
            selector = f'#review-downloads a[href^="{path}?"]'
            href = js(f"return document.querySelector({json.dumps(selector)})?.getAttribute('href')")
            assert href == path + "?workspace_scope=default&review_scope=owner%2Fdefault"
            assert js(f"return document.querySelector({json.dumps(selector)}).textContent") == "Download " + label.lower()
            _ready_review_target(js, selector)
            file = directory / name
            export_download.arm(href)
            try:
                _click(command, api, selector)
                try:
                    _wait(lambda: file.is_file() and file.stat().st_size == revision.size_bytes,
                          name, seconds=20)
                except AssertionError:
                    filesystem = _download_path_state(file, revision.size_bytes,
                                                      {entry[1] for entry in expected.values()})
                    statuses = export_download.snapshot() or ("NO_EXACT_GET_SEEN",)
                    raise AssertionError(("ORDINARY_REVIEW_DOWNLOAD_TIMEOUT", width,
                                          "MP4" if name == "video.mp4" else "VTT",
                                          "FOREGROUND_VISIBLE_TOPMOST_BEFORE_CLICK", "NATIVE_CLICK_RETURNED",
                                          statuses, filesystem)) from None
            finally:
                export_download.disarm()
            actual = file.read_bytes()
            assert sha256(actual).hexdigest() == revision.sha256
            assert (actual[4:8] == b"ftyp" if name == "video.mp4"
                    else actual.startswith(b"WEBVTT") and b" --> " in actual)
        assert {item.name for item in directory.iterdir()} == {name for _, name in expected.values()}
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
