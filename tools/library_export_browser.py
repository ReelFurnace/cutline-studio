"""Hosted real Chrome proof for an older exact saved V3 Library export."""
from hashlib import sha256
import json
import os
from unittest.mock import patch

from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.integration import WorkspaceWorker, api_for
from cutline.v3.library_export_media import filename_for, urls
from cutline.v3.library_export_selection import current_library_export_binding
from cutline.v3.store import V3Store
from cutline.v3.timing_revisions import TimingService
from review_export_browser import _click, _ready_review_target, _wait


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

    # Use the supported retained-source Timing path for a new real child.
    # Trimming matching final motion and silence leaves the original voices
    # and captions intact; the child still obtains its own export bundle.
    service_api = api_for(fixture.studio, None, "default", fixture.root)
    edits = TimingService(service_api.store, admission=service_api.admission)
    original = graph.load_revision(older)
    retained = edits.inputs(older)
    track = original.manifest["timeline"]
    silence = [item for item in retained["audio"] if item["kind"] == "silence"]
    assert len(silence) == 1 and len(track["audio"]) == 2 and silence[0]["duration_frames"] > 1
    trim = min(30, silence[0]["duration_frames"] - 1)
    final = track["video"][-1]["id"]
    reason = "Trim the matching end of the final motion and final silence; keep retained speech and earlier cuts."
    proposal = edits.preview(older, {
        "request_id": "library-older-export-timing-proposal",
        "parent_execution_digest": original.digest, "reason": reason,
        "video": [{"placement_id": item["id"], "source_in_frame": item["source_in_frame"],
                   "duration_frames": item["duration_frames"] - (trim if item["id"] == final else 0),
                   "reason": reason} for item in track["video"]],
        "silence": [{"placement_id": track["audio"][-1]["id"],
                     "duration_frames": silence[0]["duration_frames"] - trim, "reason": reason}],
    })
    assert proposal["parent"]["run_id"] == older
    assert proposal["execution"]["digest"] != original.digest
    assert proposal["cost"]["provider_calls"] == 0
    admitted = edits.admit(proposal["plan_id"], {"request_id": "library-older-export-timing-child",
                                                "confirmed_offline": True})
    newer = admitted["id"]
    assert newer != older and admitted["provider_dispatch_authorized"] is False
    worker = WorkspaceWorker(fixture.studio, None, "default", fixture.root)
    for _ in range(48):
        if not worker.tick():
            break
    else:
        raise AssertionError("The retained-source timing child did not reach idle.")
    fresh = current_library_export_binding(fixture.root, owner, newer)
    active_assets = {role: reader.get(fresh["artifacts"][role]["revision_id"]) for role in ("video", "captions")}
    active_urls = urls(fresh)
    assert fresh["execution_revision_id"] == proposal["execution"]["revision_id"]
    assert fresh["duration_frames"] == selected["duration_frames"] - trim
    assert active_assets["video"].sha256 != assets["video"].sha256
    assert active_assets["captions"].revision_id != assets["captions"].revision_id
    # A valid younger run does not invalidate the historical good bundle.
    assert current_library_export_binding(fixture.root, owner, older) == selected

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
    fresh_pick = f'#library-v3-rows li[data-run="{newer}"] button'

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
            assert not cx.execute("SELECT count(*) FROM budget_records").fetchone()[0]
            assert not cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0]
            return tuple(cx.iterdump())

    def download(href, asset, name):
        selector = f'a[href="{href}"]'
        file = downloads / name
        export_download.arm(href)
        try:
            press(selector)
            _wait(lambda: file.is_file() and file.stat().st_size == asset.size_bytes,
                  "exact " + asset.kind + " browser download", seconds=20)
            assert export_download.snapshot() == (("NAVIGATION", "OK", "ATTACHMENT"),)
        finally:
            export_download.disarm()
        assert sha256(file.read_bytes()).hexdigest() == asset.sha256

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
                download(locator["download-" + role], asset, expected_names[role])
            # Even a valid caption from the other export cannot be combined
            # with this video's lineage pins, and neither URL falls back.
            for chosen, wrong in ((locator, active_assets), (active_urls, assets)):
                expected = assets if chosen is locator else active_assets
                for action in ("video", "download-captions"):
                    mixed = chosen[action].replace(expected["captions"].revision_id, wrong["captions"].revision_id)
                    assert mixed != chosen[action]
                    status, _, value = fixture.call(mixed, headers={"HTTP_RANGE": "bytes=1-9"})
                    assert status == 409 and value["code"] == "LIBRARY_EXPORT_SELECTION_STALE"
            old_caption = reader.path(assets["captions"], verify=True)
            withheld = old_caption.with_suffix(".withheld")
            assert not withheld.exists()
            try:
                old_caption.rename(withheld)
                assert fixture.call(locator["video"], headers={"HTTP_RANGE": "bytes=1-9"})[0] == 409
                assert fixture.call(locator["poster"])[0] == 409
                assert fixture.call(locator["download-captions"])[0] == 409
                page("/library", 390, "document.querySelector(" + json.dumps(fresh_pick) + ")")
                press(fresh_pick)
                _wait(lambda: js("return location.pathname") == "/library/review/" + newer,
                      "fresh retimed child's explicitly selected saved export")
                _wait(lambda: js("return document.querySelector('video')?.readyState>=1"), "fresh child video decoded")
                assert js("return document.querySelector('video').getAttribute('src')") == active_urls["video"]
                assert js("return document.querySelector('track').getAttribute('src')") == active_urls["captions"]
                assert abs(js("return document.querySelector('video').duration")
                           - fresh["duration_frames"] / fresh["fps"]) < 0.15
                js("const v=document.querySelector('video'); v.textTracks[0].mode='showing'; v.currentTime=5.25")
                _wait(lambda: js("const v=document.querySelector('video');return v && !v.seeking && "
                                 "Math.abs(v.currentTime-5.25)<0.25 && v.readyState>=2 && v.textTracks[0].cues?.length>0"),
                      "fresh child's own video seek and captions")
                for role, asset in active_assets.items():
                    download(active_urls["download-" + role], asset, filename_for(newer, asset.revision_id, role))
            finally:
                if withheld.exists():
                    withheld.rename(old_caption)
            assert current_library_export_binding(fixture.root, owner, older) == selected
            assert stored_state() == durable, "viewing and downloading either Library bundle changed fixture records"
    finally:
        record[0] = None
    print("PASS: native older and real retimed child Library exports, authenticated first-frame poster, exact seek "
          "and MP4/VTT downloads, mixed/withheld bundle refusal, keyboard paging/restart and no app writes.", flush=True)
