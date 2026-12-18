"""Authenticated normal Review, genuine local media worker, no network/spend."""
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.execution import digest_json
from cutline.v3.integration import WorkspaceWorker
from cutline.v3.offline_normalization_review import URL
from cutline.v3.private_gain_execution import reopen_private_normalization_execution
from cutline.v3.private_gain_execution_revision import compile_private_normalization_revision
from cutline.v3.private_gain_revision import compile_private_gain_execution
from cutline.v3.private_gain_vault import enroll_private_gain_vault, existing_private_gain_assets
from cutline.v3.store import V3Store
from test_v3_private_gain_admission import _SCOPE, _parent
from test_v3_private_normalization_execution import _calibration_source


def configured_parent(home):
    # Keep the numerical fixture from #312. This proves the UI and exact
    # media route, not real-speech listening quality.
    source = Store(home / "separately-enrolled-vault", allow_legacy_key=False)
    native = V3Store(source, _SCOPE, private_narrated_worker=True)
    with patch("cutline.v3.speech_media._fixture_take", side_effect=_calibration_source(11_000)):
        parent, verify, proof = _parent(home, native)
    enroll_private_gain_vault(source)
    env = {"CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1", "CUTLINE_ENABLE_LIVE": "0",
           "CUTLINE_V3_OFFLINE_NORMALIZATION_REVIEW": "1",
           "CUTLINE_V3_NORMALIZATION_VAULT": str(source.root), "CUTLINE_V3_NORMALIZATION_PARENT_RUN": parent,
           "CUTLINE_V3_NORMALIZATION_PARENT_VERIFY_ATTEMPT": verify,
           "CUTLINE_V3_NORMALIZATION_PARENT_SHA256": digest_json(proof)}
    return env, native, parent


def owner_request(studio, path, *, auth=True, method="GET", data=None, overrides=()):
    raw = json.dumps(data).encode() if data is not None else b""
    headers = {"PATH_INFO": path, "REQUEST_METHOD": method, "QUERY_STRING": "", "wsgi.input": BytesIO(raw),
               "CONTENT_LENGTH": str(len(raw)), "CONTENT_TYPE": "application/json",
               "HTTP_HOST": "localhost", "wsgi.url_scheme": "http", "HTTP_ORIGIN": "http://localhost",
               "HTTP_AUTHORIZATION": studio.credential if auth and studio.credential else "",
               "HTTP_X_CUTLINE_WORKSPACE": "default", "HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/default",
               "HTTP_X_CUTLINE_INTENT": "studio"}
    headers.update(overrides)
    meta = []
    reply = studio(headers, lambda status, fields: meta.extend((int(status.split()[0]), dict(fields))))
    try:
        return (*meta, b"".join(reply))
    finally:
        if hasattr(reply, "close"):
            reply.close()


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")),
                     "requires the hosted native toolchain")
class OfflineNormalizationReviewHostedTests(unittest.TestCase):
    def test_review_admits_one_verified_comparison_preserves_original_across_reload(self):
        with TemporaryDirectory() as name, patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True), patch(
                "socket.socket", side_effect=AssertionError("No network in offline studio review")) as network:
            root = Path(name)
            env, native, parent = configured_parent(root)
            original_assets = AssetStore(native)
            original_pins = native.completed_assets(parent)
            before = {key: original_assets.get(original_pins[key]) for key in ("_render", "_captions", "voice")}
            app = Store(root / "app", allow_legacy_key=False)
            with patch.dict(os.environ, env):
                with patch.dict(os.environ, {"CUTLINE_V3_OFFLINE_NORMALIZATION_REVIEW": "0"}):
                    off = Studio(app, "browser-test")
                    self.assertEqual(owner_request(off, URL)[0], 404)
                studio = Studio(app, "browser-test")
                self.assertIsNotNone(studio.v3_offline_normalization)
                self.assertEqual(owner_request(studio, URL, auth=False)[0], 401)
                self.assertEqual(owner_request(studio, URL, overrides={
                    "HTTP_X_CUTLINE_REVIEW_SCOPE": "another/default"})[0], 409)
                self.assertIn(b'id="normalization-workbench"', owner_request(studio, "/reviews")[2])
                valid = {"api_version": API_VERSION, "source_sha256": env["CUTLINE_V3_NORMALIZATION_PARENT_SHA256"],
                         "confirmed_offline": True}
                for bad, status in (({**valid, "confirmed_offline": False}, 400),
                                    ({**valid, "source_sha256": "0" * 64}, 409),
                                    ({**valid, "gain": 2}, 400)):
                    self.assertEqual(owner_request(studio, URL, method="POST", data=bad)[0], status)
                self.assertEqual(owner_request(studio, URL, method="POST", data=valid, overrides={
                    "HTTP_ORIGIN": "https://unrelated.invalid"})[0], 403)

                def review():
                    status, _, body = owner_request(studio, URL)
                    self.assertEqual(status, 200, body)
                    return json.loads(body)

                initial = review()
                self.assertEqual(initial["status"], "ready")
                self.assertIsNone(initial["normalized"])
                self.assertEqual(initial["source_run_id"], parent)
                self.assertEqual(initial["original"]["mp4"]["sha256"], before["_render"].sha256)
                worker = WorkspaceWorker(studio, None, "default", app)
                self.assertFalse(worker.tick())
                with patch("cutline.v3.speech_media._fixture_take",
                           side_effect=AssertionError("No new voice")) as speech:
                    for _ in range(2):
                        self.assertEqual(owner_request(studio, URL, method="POST", data=valid)[0], 202)
                    self.assertEqual(review()["status"], "queued")
                    self.assertTrue(worker.tick())
                    self.assertIsNone(review()["normalized"])  # Render alone cannot publish.
                    for _ in range(4):
                        if review()["status"] == "verified":
                            break
                        self.assertTrue(worker.tick())
                    self.assertFalse(worker.tick())
                    speech.assert_not_called()

                # A Studio restart requires no browser draft to find the job.
                studio = Studio(Store(app.root, allow_legacy_key=False, require_existing=True), "browser-test")
                result = review()
                self.assertEqual((result["status"], result["level_change"]), ("verified", "reduced"))
                self.assertEqual(result["normalized"]["vtt"]["sha256"], before["_captions"].sha256)
                self.assertEqual(result["original"], initial["original"])
                self.assertNotEqual(result["normalized"]["mp4"]["sha256"], before["_render"].sha256)
                for side in ("original", "normalized"):
                    for kind in ("mp4", "vtt"):
                        link = result[side][kind]["path"]
                        status, headers, payload = owner_request(studio, link)
                        self.assertEqual(status, 200)
                        self.assertEqual(len(payload), result[side][kind]["bytes"])
                        self.assertEqual(sha256(payload).hexdigest(), result[side][kind]["sha256"])
                        self.assertEqual(headers["Cache-Control"], "private, no-store")
                        self.assertEqual(owner_request(studio, link, method="HEAD")[2], b"")
                        status, _, partial = owner_request(studio, link, overrides={"HTTP_RANGE": "bytes=0-7"})
                        self.assertEqual((status, partial), (206, payload[:8]))
                self.assertEqual(owner_request(studio, result["normalized"]["mp4"]["path"].replace(
                    result["result_sha256"], "0" * 64))[0], 404)
                source = studio.v3_offline_normalization
                store = V3Store(source.legacy, _SCOPE, initialize=False, private_normalization=True)
                runs = store.list_runs()
                self.assertEqual(len(runs), 1)
                proof = reopen_private_normalization_execution(store, runs[0]["id"])
                self.assertEqual(result["result_sha256"], digest_json(proof))
                for medium, previous in before.items():
                    self.assertEqual(original_assets.get(original_pins[medium]), previous)
                    original_assets.path(previous, verify=True)
                assets = AssetStore(store)
                asset = assets.get(proof["render"]["asset_revision_id"])
                media = assets.path(asset)
                media.chmod(0o600)
                with media.open("ab") as file:
                    file.write(b"x")
                self.assertEqual(owner_request(studio, result["normalized"]["mp4"]["path"])[0], 404)
                held = review()
                self.assertEqual((held["status"], held["normalized"], held["original"]),
                                 ("held", None, initial["original"]))
                # Neither the app's shared queue nor the isolated vault's paid
                # ledger was used by this offline action.
                for legacy in (app, source.legacy):
                    with legacy.tx(False) as cx:
                        self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
                with source.legacy.tx(False) as cx:
                    self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)
                self.assertEqual(json.loads(owner_request(studio, "/api/v3/runs")[2])["runs"], [])
            network.assert_not_called()

    def test_existing_job_cannot_be_rebound_by_reusing_the_server_request_ids(self):
        with TemporaryDirectory() as name, patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True), patch(
                "socket.socket", side_effect=AssertionError("No network in offline studio review")) as network:
            root = Path(name)
            env, _, _ = configured_parent(root)
            with patch.dict(os.environ, env):
                app = Store(root / "app", allow_legacy_key=False)
                studio = Studio(app, "browser-test")
                source = studio.v3_offline_normalization
                parked = V3Store(source.legacy, _SCOPE, initialize=False, private_gain_admission=True)
                execution = V3Store(source.legacy, _SCOPE, initialize=False, private_normalization=True)
                binding = compile_private_gain_execution(parent_run_id=source.parent,
                    parent_verify_attempt_id=source.parent_verify, parent_receipt_sha256=source.parent_sha,
                    asset_store=existing_private_gain_assets(parked))
                pinned = parked.create(binding, request_id=source.parked_request)
                other = parked.create(binding, request_id="other-valid-predecessor")
                self.assertNotEqual(other, pinned)
                # An independently admitted valid child can have the same
                # deterministic request key but an incorrect predecessor UUID.
                child = execution.create(compile_private_normalization_revision(other, execution_store=execution),
                                         request_id=source.normalization_request)
                status, _, raw = owner_request(studio, URL)
                self.assertEqual(status, 200, raw)
                evidence = json.loads(raw)
                self.assertEqual((evidence["status"], evidence["normalized"]), ("held", None))
                self.assertEqual(owner_request(studio, evidence["original"]["mp4"]["path"])[0], 200)
                self.assertEqual(owner_request(studio, URL, method="POST", data={
                    "api_version": API_VERSION, "source_sha256": source.parent_sha, "confirmed_offline": True})[0], 409)
                self.assertFalse(WorkspaceWorker(studio, None, "default", app).tick())
                self.assertEqual(execution.get_run(child)["attempt_count"], 0)
            network.assert_not_called()
