"""Hosted real Chrome proof for an older exact saved V3 Library export."""
from hashlib import sha256
import json
import os
from unittest.mock import patch

from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.library_export_media import filename_for, urls
from cutline.v3.library_export_selection import current_library_export_binding
from cutline.v3.store import V3Store
from review_export_browser import _click, _ready_review_target, _wait, prepare_owner_export


def check_older_library_export(fixture, command, api, cdp, js, home, page, export_download, record):
    owner = TrustedScope("owner", "default")
    graph = V3Store(fixture.root, owner, initialize=False)
    with graph.tx(False) as cx:
        before = cx.execute("SELECT id FROM v3_runs WHERE state='review' ORDER BY rowid").fetchall()
    assert len(before) == 1, "the ordinary Review fixture must have one retained export"
    older = before[0]["id"]
    selected = current_library_export_binding(fixture.root, owner, older)
    reader = AssetStore(graph, read_only=True)
    assets = {role: reader.get(selected["artifacts"][role]["revision_id"]) for role in ("video", "captions")}
    expected_names = {role: filename_for(older, asset.revision_id, role) for role, asset in assets.items()}
    locator = urls(selected)

    directory = home / "library-newer-export-fixture"
    directory.mkdir(mode=0o700)
    newer, _, proof, _ = prepare_owner_export(fixture, directory, shots=2,
                                               request_id="newer-library-export-browser")
    assert newer != older and proof["artifact_sha256"] != assets["video"].sha256

    # Inventory-only rows are synthetic queued metadata, not fake exports.
    # The older and newer selectable exports above both came from real workers.
    placeholders = [f"a1000000-0000-4000-8000-{i:012d}" for i in range(30)]
    with graph.tx() as cx:
        row = cx.execute("SELECT revision_id,request_digest,created FROM v3_runs WHERE id=?", (newer,)).fetchone()
        for rid in placeholders:
            cx.execute("INSERT INTO v3_runs(id,revision_id,request_id,request_digest,state,created) "
                       "VALUES (?,?,?,?,'queued',?)",
                       (rid, row["revision_id"], "library-inventory-placeholder:" + rid,
                        row["request_digest"], row["created"] + 1))

    downloads = home / "older-library-downloads"
    downloads.mkdir(mode=0o700)
    cdp("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(downloads))
    next_page, restart = "#library-v3-next", "#library-v3-restart"
    rows = "#library-v3-rows li"
    pick = f'#library-v3-rows li[data-run="{older}"] button'

    def press(selector):
        _ready_review_target(js, selector)
        js("document.querySelector(" + json.dumps(selector) + ").focus();")
        target = command(api + "/element", {"using": "css selector", "value": selector})
        identifier = target["element-6066-11e4-a52e-4f735466cecf"]
        command(api + "/element/" + identifier + "/value", {"text": "\ue007"})

    poster_results = []

    def witness(environ, start):
        if environ["PATH_INFO"] != locator["poster"]:
            return start

        def observed(status, headers, exc_info=None):
            if len(poster_results) < 4:
                poster_results.append((environ["REQUEST_METHOD"], status.split()[0]))
            return start(status, headers, exc_info)

        return observed

    def stored_state():
        with graph.tx(False) as cx:
            return tuple(cx.iterdump())

    record[0] = witness
    try:
        with patch.dict(os.environ, {"CUTLINE_V3_LIBRARY_EXPORT_SELECTION": "1",
                                     "CUTLINE_V3_LIBRARY_V3_INVENTORY": "1",
                                     "CUTLINE_V3_LIBRARY_EXPORT_PLAYBACK": "1"}):
            page("/library", 390, f"document.querySelectorAll('{rows}').length === 30")
            if not js("return document.hasFocus()"):
                _click(command, api, ".page-heading h1")
            assert not js("return document.querySelector(" + json.dumps(pick) + ")")
            # Remove the original snapshot anchor. A real keyboard Next
            # must clear stale rows, surface Restart, and preserve focus.
            with graph.tx() as cx:
                assert cx.execute("DELETE FROM v3_runs WHERE id=?", (placeholders[-1],)).rowcount == 1
            durable = stored_state()
            press(next_page)
            _wait(lambda: js("return !document.querySelector('#library-v3-restart').hidden && "
                            "document.querySelectorAll('#library-v3-rows li').length===0 && "
                            "document.activeElement===document.querySelector('#library-v3-restart')"),
                  "stale Library continuation clears rows and focuses restart")
            press(restart)
            _wait(lambda: js("return document.querySelectorAll('#library-v3-rows li').length===30 && "
                            "document.activeElement===document.querySelector('#library-v3-rows li')"),
                  "Library restart loads fresh page and focuses first row")
            press(next_page)
            _wait(lambda: js("return document.activeElement===document.querySelector(" + json.dumps(pick) + ")"),
                  "older saved export is keyboard reachable on the second page")
            press(pick)
            _wait(lambda: js("return location.pathname") == "/library/review/" + older, "older exact Library handoff")
            _wait(lambda: js("return document.querySelector('video')?.readyState>=1"), "older saved video decoded")
            _wait(lambda: ("GET", "200") in poster_results, "authenticated first-frame poster painted")
            assert js("return document.querySelector('video').getAttribute('poster')") == locator["poster"]
            assert js("const v=document.querySelector('video'); return v.videoWidth===720 && v.videoHeight===1280")
            assert js("return document.documentElement.scrollWidth <= innerWidth")
            details = js("return document.getElementById('library-selection-export-details').textContent")
            assert expected_names["video"] in details and expected_names["captions"] in details
            assert "720 × 1280" in details and "24.00 seconds" in details and "Not assessed here" in details
            js("const v=document.querySelector('video'); v.textTracks[0].mode='showing'; v.currentTime=5.25")
            _wait(lambda: js("const v=document.querySelector('video');return v && !v.seeking && "
                             "Math.abs(v.currentTime-5.25)<0.25 && v.readyState>=2 && v.textTracks[0].cues?.length>0"),
                  "older exact saved video seek and loaded captions")
            for role, asset in assets.items():
                href = locator["download-" + role]
                selector = f'a[href="{href}"]'
                file = downloads / expected_names[role]
                export_download.arm(href)
                try:
                    press(selector)
                    _wait(lambda: file.is_file() and file.stat().st_size == asset.size_bytes,
                          "older exact " + role + " browser download", seconds=20)
                    assert export_download.snapshot() == (("NAVIGATION", "OK", "ATTACHMENT"),)
                finally:
                    export_download.disarm()
                assert sha256(file.read_bytes()).hexdigest() == asset.sha256
            assert stored_state() == durable, "viewing and downloading older Library media must not change the fixture"
    finally:
        record[0] = None
    print("PASS: native older Library export, authenticated first-frame poster, exact video seek and MP4/VTT downloads, "
          "keyboard paging/restart and zero fixture writes.", flush=True)
