"""No-provider browser acceptance of ordinary Review's retained export links."""
from hashlib import sha256
import json
import re
import shutil
import time

from cutline.v3.assets import AssetStore
from cutline.v3.audio import synthesize_offline
from cutline.v3.execution import TrustedScope
from cutline.v3.integration import WorkspaceWorker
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


def check_owner_export(fixture, command, api, cdp, js, home, page):
    # Preparation uses the real WSGI app and worker, not fake Review
    # responses, route overrides, working-database grafts, or receipt writes.
    required = ("ffmpeg", "ffprobe", "prlimit")
    if not all(shutil.which(name) for name in required):
        raise RuntimeError("Ordinary Review export browser check requires FFmpeg/ffprobe/prlimit; no skip.")
    planned_audio = synthesize_offline(SCRIPT, home / "review-export-planning.wav")
    plan = fixture.plan(manifest=fixture_manifest(7, speech_metadata=planned_audio))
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

    for width in (320, 390):
        directory = home / f"ordinary-review-downloads-{width}"
        directory.mkdir(mode=0o700)
        cdp("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(directory))
        page("/reviews", width,
             f"document.querySelector('#review-runs a[href^=\"/reviews/{run}?\"]')")
        _click(command, api, f'#review-runs a[href^="/reviews/{run}?"]')
        _wait(lambda: js("return document.querySelectorAll('#review-downloads a').length === 3"),
              "verified ordinary Review links")
        assert js("return location.pathname") == "/reviews/" + run
        assert js("return innerWidth === " + str(width) +
                  " && document.documentElement.scrollWidth <= innerWidth")
        assert js("return document.getElementById('private-native-evidence').hidden")
        for label, (revision, name) in expected.items():
            path = entries[label]["url"]
            selector = f'#review-downloads a[href^="{path}?"]'
            href = js(f"return document.querySelector({json.dumps(selector)})?.getAttribute('href')")
            assert href == path + "?workspace_scope=default&review_scope=owner%2Fdefault"
            assert js(f"return document.querySelector({json.dumps(selector)}).textContent") == "Download " + label.lower()
            _click(command, api, selector)
            file = directory / name
            _wait(lambda: file.is_file() and file.stat().st_size == revision.size_bytes,
                  name, seconds=20)
            actual = file.read_bytes()
            assert sha256(actual).hexdigest() == revision.sha256
            assert (actual[4:8] == b"ftyp" if name == "video.mp4"
                    else actual.startswith(b"WEBVTT") and b" --> " in actual)
        assert {item.name for item in directory.iterdir()} == {name for _, name in expected.values()}
        _click(command, api, "#review-technical summary")
        _wait(lambda: js("return document.querySelector('#review-technical').open"
                         " && !document.querySelector('#review-technical-read').disabled"),
              "owner technical section expanded")
        _click(command, api, "#review-technical-read")
        _wait(lambda: js("return document.querySelector('#review-technical-status').textContent"
                         ".includes('checks passed for this exact saved export')"),
              "current owner technical coverage")
        summary = js("return document.querySelector('#review-technical-evidence').innerText")
        assert f"{proof['motion_evidence']['sample_count']} samples across the video" in summary
        assert "final words were not checked" in summary and "Continuous black or frozen footage checks" in summary
        assert js("return document.documentElement.scrollWidth <= innerWidth")

    assert fixture.call(run_url + "/reviews")[2]["sessions"] == []
    with fixture.root.tx(False) as cx:
        assert cx.execute("SELECT count(*) FROM budget_records").fetchone()[0] == 0
        assert cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0] == 0
    print("PASS: ordinary owner Review saved MP4 and nonempty VTT via real Chrome at 320/390 CSS pixels; "
          "saved file sizes and SHA-256s match the committed output; coverage limits are visible. "
          "No creative rating or spend.",
          flush=True)
