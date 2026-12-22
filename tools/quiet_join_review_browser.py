"""Actual owner Review quiet-join action and real local export in Chrome."""
from contextlib import ExitStack
from hashlib import sha256
import json
import os
import socket
import threading
from unittest.mock import patch
from urllib.parse import urlsplit
from wsgiref.simple_server import WSGIServer, make_server

from cutline.db import Store
from cutline.server import Quiet, Studio
from cutline.v3.api import API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.quiet_join_execution import quiet_join_mix_enabled
from cutline.v3.store import V3Store
from quiet_join_seed import seed_manifest
from review_export_browser import _click, _wait
from test_v3_routes import V3Routes


class _QuietJoinFixtureServer(WSGIServer):
    """Single threaded while serving; release only this fixture's socket on teardown."""
    def __init__(self, *args, **kwargs):
        self._accepted_guard = threading.Lock()
        self._accepted = None
        self._stopping = False
        super().__init__(*args, **kwargs)

    def get_request(self):
        conn, address = super().get_request()
        with self._accepted_guard:
            if self._stopping:
                conn.close()
                raise OSError("The disposable listener is closing.")
            self._accepted = conn
        return conn, address

    def close_request(self, request):
        try:
            super().close_request(request)
        finally:
            with self._accepted_guard:
                if self._accepted is request:
                    self._accepted = None

    def stop_fixture(self):
        with self._accepted_guard:
            self._stopping = True
            active = self._accepted
        if active is not None:
            try:
                active.shutdown(socket.SHUT_RDWR)
            except OSError:
                # The same accepted connection may have completed meanwhile.
                # The bounded serve_forever shutdown below still has to pass.
                pass
        stopped = threading.Event()

        def stop():
            self.shutdown()
            stopped.set()

        thread = threading.Thread(target=stop, daemon=True)
        thread.start()
        if not stopped.wait(5):
            raise TimeoutError("Disposable quiet-join HTTP listener did not stop.")
        thread.join(timeout=1)
        if thread.is_alive():
            raise TimeoutError("Disposable quiet-join stop did not complete.")
        print("Quiet-join cleanup: local listener stopped.", flush=True)


def check_quiet_join_review(command, api, cdp, js, home):
    with ExitStack() as stack:
        root = home / "quiet-join-browser"
        root.mkdir(mode=0o700)
        stack.enter_context(patch.dict(os.environ, {"CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1",
            "CUTLINE_V3_QUIET_JOINS": "0", "CUTLINE_ENABLE_LIVE": "0"}))
        test = V3Routes()
        test.root = Store(root / "studio")
        test.studio = Studio(test.root, "quiet-join-browser")
        test.auth = test.studio.credential
        graph = V3Store(test.root, TrustedScope("owner", "default"))
        assets = AssetStore(graph)
        manifest, inputs = seed_manifest(root, assets)
        original_plan_response, _, original_plan = test.call("/api/v3/plans", data={
            "api_version": API_VERSION, "mode": "offline", "manifest": manifest,
            "asset_bindings": {name: asset.revision_id for name, asset in inputs.items()}})
        assert original_plan_response == 200, original_plan
        status, _, original = test.admit(original_plan, request_id="original-quiet-join-browser")
        assert status == 201, original
        parent = original["id"]
        worker = WorkspaceWorker(test.studio, None, "default", test.root).v3
        worker.run_until_idle(parent)
        assert graph.get_run(parent)["state"] == "review", graph.get_run(parent)
        old = graph.completed_assets(parent)
        old_render = assets.get(old["_render"])
        old_vtt = assets.get(old["_captions"])
        parent_revision = graph.load_revision(parent)
        assert not quiet_join_mix_enabled(parent_revision)
        action = f"/api/v3/runs/{parent}/quiet-join-revision"
        blocked, _, _ = test.call(action, data={"api_version": API_VERSION,
            "parent_execution_digest": parent_revision.digest, "confirmed_offline": True})
        assert blocked == 404

        os.environ["CUTLINE_V3_QUIET_JOINS"] = "1"
        studio = Studio(test.root, "quiet-join-browser")
        worker = WorkspaceWorker(studio, None, "default", test.root).v3
        mutations = []
        test.studio, test.auth = studio, studio.credential
        stale, _, denial = test.call(action, data={"api_version": API_VERSION,
            "parent_execution_digest": "f" * 64, "confirmed_offline": True})
        assert stale == 409 and denial["code"] == "QUIET_JOIN_SOURCE_CHANGED"
        unconfirmed, _, denial = test.call(action, data={"api_version": API_VERSION,
            "parent_execution_digest": parent_revision.digest, "confirmed_offline": False})
        assert unconfirmed == 409 and denial["code"] == "OFFLINE_CONSENT"
        foreign, _, denial = test.call(action, headers={"HTTP_X_CUTLINE_REVIEW_SCOPE": "foreign/default"},
            data={"api_version": API_VERSION, "parent_execution_digest": parent_revision.digest,
                  "confirmed_offline": True})
        assert foreign == 409 and denial["code"] == "WORKSPACE_CHANGED"
        assert [item["id"] for item in graph.list_runs()] == [parent]

        def serve(environ, start):
            if environ["REQUEST_METHOD"] not in {"GET", "HEAD"}:
                assert environ["REQUEST_METHOD"] == "POST" and environ["PATH_INFO"] == action
                mutations.append(environ["PATH_INFO"])
            return studio(environ, start)

        server = stack.enter_context(make_server(
            "127.0.0.1", 0, serve, server_class=_QuietJoinFixtureServer, handler_class=Quiet))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(server.stop_fixture)

        def release_tab():
            print("Quiet-join cleanup: releasing native browser media.", flush=True)
            # WebDriver command transport has its own bounded timeout. This
            # runs before listener shutdown, even if an earlier assertion fails.
            command(api + "/url", {"url": "about:blank"})

        stack.callback(release_tab)
        origin = "http://127.0.0.1:" + str(server.server_port)
        cdp("Network.setExtraHTTPHeaders", headers={"Authorization": studio.credential})
        cdp("Emulation.setDeviceMetricsOverride", width=320, height=844, deviceScaleFactor=1, mobile=True)
        command(api + "/url", {"url": origin + "/reviews/" + parent})
        _wait(lambda: js("return !document.querySelector('#review-quiet-joins').hidden"), "eligible owner quiet-join panel")
        assert not mutations and js("return document.querySelector('#quiet-join-submit').disabled")
        _click(command, api, "#review-quiet-joins summary")
        _click(command, api, "#quiet-join-confirm")
        _click(command, api, "#quiet-join-submit")
        _wait(lambda: js("return !!document.querySelector('#quiet-join-result a')"), "saved child render link")
        href = js("return document.querySelector('#quiet-join-result a').href")
        assert href.startswith(origin + "/reviews/") and mutations == [action]
        child = urlsplit(href).path.split("/")[-1]
        assert child != parent and graph.get_run(child)["state"] == "queued"
        assert quiet_join_mix_enabled(graph.load_revision(child))
        assert graph.artifact_for_run(child, "_render") is None
        assert graph.completed_assets(parent) == old
        replay_status, _, saved = test.call(action, data={"api_version": API_VERSION,
            "parent_execution_digest": parent_revision.digest, "confirmed_offline": True})
        assert replay_status == 200 and saved["replayed"] and saved["id"] == child
        assert {item["id"] for item in graph.list_runs()} == {parent, child}

        with patch.dict(worker.handlers, {kind: lambda *a, **kw: (_ for _ in ()).throw(
                AssertionError("A mix edit must reuse retained sources, never regenerate them."))
                for kind in ("video", "audio")}):
            worker.run_until_idle(child)
        assert graph.get_run(child)["state"] == "review", graph.get_run(child)
        new = graph.completed_assets(child)
        assert all(old[n] == new[n] for n in ("shot_0", "shot_1", "opening", "closing"))
        result, vtt = assets.get(new["_render"]), assets.get(new["_captions"])
        joins = result.metadata["verification"]["mix"]["quiet_join_mix"]["joins"]
        assert [row["status"] for row in joins] == ["tapered"], joins
        assert new["_render"] != old["_render"] and vtt.sha256 == old_vtt.sha256
        assert graph.completed_assets(parent) == old
        assert sha256(assets.path(old_render, verify=True).read_bytes()).hexdigest() == old_render.sha256
        for width in (320, 390):
            cdp("Emulation.setDeviceMetricsOverride", width=width, height=844, deviceScaleFactor=1, mobile=True)
            command(api + "/url", {"url": href})
            _wait(lambda: js("return document.querySelector('#review-video').getAttribute('src')?.includes("
                            + json.dumps(new["_render"]) + ")"), "real child video in Review")
            assert js("return document.documentElement.scrollWidth <= innerWidth")
            assert js("return document.querySelector('#review-quiet-joins').hidden")  # no repeated derivative panel
            _wait(lambda: js("return document.querySelector('#review-video').readyState >= 1"), "verified playback metadata")
            directory = root / f"downloads-{width}"
            directory.mkdir()
            cdp("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(directory))
            for asset, name in ((result, "video.mp4"), (vtt, "captions.vtt")):
                _click(command, api, f'#review-downloads a[href*="{asset.revision_id}"]')
                location = directory / name
                _wait(lambda: location.is_file() and location.stat().st_size == asset.size_bytes, name)
                assert sha256(location.read_bytes()).hexdigest() == asset.sha256
        assert mutations == [action], mutations
        with graph.tx(False) as cx:
            assert cx.execute("SELECT count(*) FROM budget_records").fetchone()[0] == 0
            assert cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0] == 0
    # Browser and listener cleanup must not add an action or spending row.
    assert mutations == [action], mutations
    with graph.tx(False) as cx:
        assert cx.execute("SELECT count(*) FROM budget_records").fetchone()[0] == 0
        assert cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0] == 0
    print("PASS: owner submitted one visible quiet-join Review action; real local source-preserving "
          "MP4 and unchanged-caption VTT open/download at 320/390px; only the actual action posted.", flush=True)
