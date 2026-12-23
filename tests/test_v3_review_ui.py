"""Actual authenticated WSGI + durable ReviewService; DOM tests use IPC, no browser/network.

The local MP4s are test media. Synthetic ratings below are software fixtures,
never claims of human viewing, production quality or production qualification.
"""
import base64
from contextlib import suppress
import fcntl
from io import BytesIO
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import APIError, API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.execution import TrustedScope, canonical, digest_json
from cutline.v3.integration import api_for
from cutline.v3.media_probe import ToolRunner, probe_video
from cutline.v3.motion_preview import MotionPreviewAPI
from cutline.v3.render import offline_handlers
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
import test_v3_review_service as media_fixtures


@unittest.skipUnless(all(shutil.which(t) for t in ("node", "ffmpeg", "ffprobe", "prlimit")), "Node and local media tools required")
class HumanReviewUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        media_fixtures.ReviewServiceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        cls.template.cleanup()

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ, {"PATH": os.environ.get("PATH", os.defpath),
            "CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_REVIEW_UI": "1", "CUTLINE_ENABLE_LIVE": "0"}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        blocked = patch("socket.socket", side_effect=AssertionError("Review UI tests cannot use the network"))
        blocked.start()
        self.addCleanup(blocked.stop)
        source, self.run_id = self.fixtures[True]
        directory = Path(self.temp.name) / "studio"
        shutil.copytree(source, directory)
        self.store = Store(directory, require_existing=True)
        self.studio = Studio(self.store, "review-ui-fixture")
        self.auth = "Basic " + base64.b64encode(b"owner:review-ui-fixture").decode()
        self.cookie = ""
        self.api = "/api/v3/runs/" + self.run_id

    def call(self, path, *, method="GET", body=None, headers=None, authenticated=True, raw_response=False):
        parsed = urlsplit(path)
        raw = body.encode() if isinstance(body, str) else json.dumps(body or {}).encode()
        e = {"PATH_INFO": parsed.path, "QUERY_STRING": parsed.query, "REQUEST_METHOD": method,
            "HTTP_AUTHORIZATION": self.auth if authenticated else "", "HTTP_COOKIE": self.cookie,
            "HTTP_HOST": "localhost", "wsgi.url_scheme": "http", "CONTENT_TYPE": "application/json",
            "CONTENT_LENGTH": str(len(raw)), "wsgi.input": BytesIO(raw),
            "HTTP_X_CUTLINE_WORKSPACE": "default", "HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/default",
            "HTTP_X_CUTLINE_INTENT": "studio"}
        for key, value in (headers or {}).items():
            name = key.upper().replace("-", "_")
            e[name if name in ("CONTENT_TYPE", "CONTENT_LENGTH") else "HTTP_" + name] = value
        meta = []
        output = b"".join(self.studio(e, lambda status, fields: meta.extend([int(status.split()[0]), dict(fields)])))
        return {"status": meta[0], "headers": meta[1], "body": output if raw_response else output.decode(errors="replace")}

    def post(self, path, payload):
        result = self.call(path, method="POST", body={"api_version": API_VERSION, **payload})
        self.assertIn(result["status"], (200, 201), result)
        return json.loads(result["body"])

    def test_unrecognised_success_response_cannot_enable_actions(self):
        for scenario in ("future_envelope", "absent_envelope"):
            with self.subTest(scenario=scenario):
                self.assertFalse(any(r.get("method") == "POST" for r in self.dom(scenario)))

    def test_cost_read_checks_identity_and_never_mutates(self):
        requests = self.dom("costs")
        self.assertTrue(all(r["method"] == "GET" for r in requests))
        endpoint = self.api + "/cost-projection"
        self.assertEqual(self.call(endpoint, authenticated=False)["status"], 401)
        for override in ({"X-Cutline-Review-Scope": "another/default"}, {"X-Cutline-Workspace": "another"}):
            self.assertEqual(self.call(endpoint, headers=override)["status"], 409)
        detail = self.call("/reviews/" + self.run_id)
        self.assertIn("Check saved costs", detail["body"])
        self.assertNotIn("Authorize purchase", detail["body"])
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)

    def test_owner_technical_export_exact_evidence_read_and_stale_hold(self):
        endpoint = self.api + "/export-technical-status"
        run = json.loads(self.call(self.api)["body"])
        db_before = self.store.db.read_bytes()
        self.assertEqual(self.call(endpoint, authenticated=False)["status"], 401)
        for override in ({"X-Cutline-Workspace": "foreign"}, {"X-Cutline-Review-Scope": "other/default"}):
            self.assertEqual(self.call(endpoint, headers=override)["status"], 409)
        response = self.call(endpoint)
        self.assertEqual(response["status"], 200, response["body"])
        result = json.loads(response["body"])
        self.assertEqual((result["status"], result["reason"]), ("pass", "VERIFY_PASSED"))
        self.assertEqual(result["execution_digest"], run["execution_digest"])
        assets = {item["label"]: item["revision_id"] for item in run["exports"]}
        self.assertEqual(result["evidence"]["render_revision_id"], assets["Clean video"])
        self.assertEqual(result["evidence"]["verification_revision_id"], assets["Technical evidence"])
        report = json.loads(self.call(next(item["url"] for item in run["exports"]
                                           if item["label"] == "Technical evidence"))["body"])
        self.assertEqual(result["coverage"], {
            "visual": {"method": "whole_video_samples", "sample_count": report["motion_evidence"]["sample_count"]},
            "audio": "sound_present_only"})
        self.assertFalse(result["native_success_receipt"])
        self.assertFalse(result["production_qualified"])
        self.assertFalse(result["provider_dispatch_authorized"])
        self.assertEqual(self.store.db.read_bytes(), db_before)
        self.assertTrue(all(r["method"] == "GET" for r in self.dom("technical_export")))
        self.cookie = ""  # Restore original request scope after DOM test switches workspace.
        verify = self.store.root / "v3" / "assets" / (assets["Technical evidence"] + ".json")
        verify.chmod(0o600)
        with verify.open("ab") as corrupted:
            corrupted.write(b" ")
        result = json.loads(self.call(endpoint)["body"])
        self.assertEqual((result["status"], result["reason"], result["evidence"]), ("hold", "EVIDENCE_MISMATCH", None))

    def test_measured_storyboard_read_does_not_bootstrap_and_pins_exact_saved_media(self):
        endpoint = self.api + "/compiled-storyboard"
        self.assertEqual(self.call(endpoint)["status"], 404)  # feature starts off
        script_path = "/review-storyboard.js"
        self.assertEqual(self.call(script_path)["status"], 404)
        with patch.dict(os.environ, {"CUTLINE_V3_REVIEW_STORYBOARD": "1"}):
            self.studio = Studio(self.store, "review-ui-fixture")
        lock = Path(self.temp.name) / "storyboard-admission.lock"
        lock.touch(mode=0o600)
        self.studio.release_lock = str(lock)

        def durable_state():
            with self.store.tx(False) as cx:
                db = tuple(cx.iterdump())
            files = {str(path.relative_to(self.store.root)): path.read_bytes()
                     for path in self.store.root.rglob("*") if path.is_file() and path != self.store.db
                     and path.name not in {"studio.sqlite3-wal", "studio.sqlite3-shm", "studio.sqlite3-journal"}}
            return db, files

        before = durable_state()
        self.assertFalse(any("CREATE TABLE v3_review_schema" in line for line in before[0]))
        with patch.object(self.studio.tenants, "workspaces", side_effect=AssertionError("generic catalog bootstrapped")), \
                patch.object(self.studio.workspaces, "store", side_effect=AssertionError("workspace bootstrapped")), \
                patch("cutline.v3.integration.api_for", side_effect=AssertionError("generic V3 API bootstrapped")):
            self.assertEqual(self.call(endpoint, authenticated=False)["status"], 401)
            self.assertEqual(self.call(endpoint, method="POST")["status"], 405)
            self.assertEqual(self.call(endpoint, headers={"X-Cutline-Review-Scope": "other/default"})["status"], 409)
            self.assertEqual(self.call(endpoint + "?selected_asset=untrusted")["status"], 400)
            self.assertEqual(self.call(script_path, authenticated=False)["status"], 404)
            self.assertEqual(self.call(script_path, method="POST")["status"], 404)
            with lock.open("rb") as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                denied = self.call(endpoint, method="POST")
                self.assertEqual(denied["status"], 503)
                self.assertEqual(denied["headers"]["Retry-After"], "10")
                response = self.call(endpoint)
                head = self.call(endpoint, method="HEAD")
                script = self.call(script_path)
                script_head = self.call(script_path, method="HEAD")
        self.assertEqual(script["status"], 200)
        self.assertEqual(script["headers"]["Cache-Control"], "private, no-store")
        self.assertEqual(script["headers"]["Content-Type"], "text/javascript; charset=utf-8")
        self.assertIn("window.cutlineMeasuredStoryboard", script["body"])
        self.assertEqual((script_head["status"], script_head["body"]), (200, ""))
        self.assertEqual(response["status"], 200, response["body"])
        self.assertEqual(head["status"], 200)
        self.assertEqual(head["body"], "")
        self.assertEqual(response["headers"]["Cache-Control"], "private, no-store")
        self.assertEqual(response["headers"]["X-Cutline-Workspace"], "default")
        self.assertEqual(response["headers"]["X-Cutline-Review-Scope"], "owner/default")
        self.assertEqual(durable_state(), before)
        value = json.loads(response["body"])
        self.assertEqual((value["basis"], value["technical_status"], value["creative_status"]),
                         ("verified_compiled_timeline", "pass", "not_assessed_here"))
        self.assertIs(value["provider_dispatch_authorized"], False)
        self.assertIs(value["production_qualified"], False)
        self.assertIs(value["source_bytes_revalidated"], False)
        self.assertEqual(value["scope"], {"account_id": "owner", "workspace_id": "default"})
        self.assertEqual((value["run_id"], value["fps"], value["duration_frames"]), (self.run_id, 30, 720))
        self.assertEqual([(shot["start_frame"], shot["duration_frames"]) for scene in value["scenes"]
                          for shot in scene["shots"]], [(0, 270), (270, 450)])
        self.assertEqual([segment["kind"] for segment in value["audio"]], ["narration", "silence"])
        self.assertEqual(value["audio"][0]["duration_frames"], value["audio"][1]["start_frame"])
        self.assertTrue(value["captions"]["cues"])
        graph = V3Store(self.store, TrustedScope("owner", "default"), initialize=False)
        reader = AssetStore(graph, read_only=True)
        for role, logical in (("timeline", "_timeline"), ("video", "_render"),
                              ("captions", "_captions"), ("verify", "_verification")):
            asset = reader.get(graph.artifact_for_run(self.run_id, logical))
            self.assertEqual(value["artifacts"][role], {"revision_id": asset.revision_id, "sha256": asset.sha256})
        prior = reader.get(value["artifacts"]["video"]["revision_id"])
        prior_bytes = reader.path(prior).read_bytes()
        missing = reader.get(value["scenes"][0]["shots"][0]["source_revision_id"])
        reader.path(missing).unlink()
        held = self.call(endpoint)
        self.assertEqual((held["status"], json.loads(held["body"])["code"]), (409, "STORYBOARD_EVIDENCE_HOLD"))
        self.assertEqual(reader.path(prior).read_bytes(), prior_bytes)

    def test_measured_storyboard_refuses_cold_named_and_cold_graph_without_installing_them(self):
        endpoint = self.api + "/compiled-storyboard"
        with patch.dict(os.environ, {"CUTLINE_V3_REVIEW_STORYBOARD": "1"}):
            cold = Store(Path(self.temp.name) / "cold")
            self.studio = Studio(cold, "review-ui-fixture")
        named = self.studio.workspaces.create("Never initialized by a measured read")
        with cold.tx(False) as cx:
            before = tuple(cx.iterdump())
        with patch.object(self.studio.tenants, "workspaces", side_effect=AssertionError("generic catalog bootstrapped")), \
                patch.object(self.studio.workspaces, "store", side_effect=AssertionError("workspace bootstrapped")), \
                patch("cutline.v3.integration.api_for", side_effect=AssertionError("generic V3 API bootstrapped")):
            self.assertEqual(self.call(endpoint)["status"], 409)
            self.cookie = "reelfurnace-workspace=" + named
            self.assertEqual(self.call("/review-storyboard.js")["status"], 404)
            self.assertEqual(self.call(endpoint)["status"], 409)  # original tab's pins
            self.assertEqual(self.call(endpoint, headers={"X-Cutline-Workspace": named,
                "X-Cutline-Review-Scope": "owner/" + named})["status"], 404)
        with cold.tx(False) as cx:
            self.assertEqual(tuple(cx.iterdump()), before)
        self.assertFalse((cold.root / "v3").exists())
        self.assertNotIn(named, self.studio.workspaces._cached)

    def test_private_library_binding_rechecks_the_exact_whole_verified_bundle(self):
        from cutline.v3.api import APIError
        from cutline.v3.execution import digest_json
        from cutline.v3.library_export_selection import (
            SCHEMA, current_library_export_binding, verify_library_export_selection,
        )

        scope = TrustedScope("owner", "default")
        graph = V3Store(self.store, scope, initialize=False)
        reader = AssetStore(graph, read_only=True)
        expected_assets = {}
        for role, logical in (("timeline", "_timeline"), ("video", "_render"),
                              ("captions", "_captions"), ("verify", "_verification")):
            asset = reader.get(graph.artifact_for_run(self.run_id, logical))
            expected_assets[role] = {"revision_id": asset.revision_id, "sha256": asset.sha256}

        def database():
            with self.store.tx(False) as cx:
                return tuple(cx.iterdump())

        before = database()
        with patch("cutline.v3.integration.api_for", side_effect=AssertionError("generic V3 bootstrap")):
            current = current_library_export_binding(self.store, scope, self.run_id)
            self.assertEqual(current["schema_version"], SCHEMA)
            self.assertEqual(current["scope"], scope.to_dict())
            self.assertEqual(current["run_id"], self.run_id)
            self.assertEqual(current["artifacts"], expected_assets)
            self.assertEqual(current["duration_frames"], 720)
            basis = {k: v for k, v in current.items() if k != "selection_digest"}
            pin = digest_json(basis)
            self.assertEqual(current["selection_digest"], pin)
            self.assertEqual(verify_library_export_selection(self.store, scope, self.run_id, pin), current)
            for changed_role, changed_field in (("video", "revision_id"), ("captions", "sha256"),
                                                ("timeline", "sha256"), ("verify", "sha256")):
                altered = {"artifacts": {**expected_assets, changed_role: {
                    **expected_assets[changed_role], changed_field: ("f" * 64 if changed_field == "sha256"
                                                                    else "asset_" + "f" * 32)}}}
                with self.subTest(role=changed_role), self.assertRaises(APIError) as stale:
                    verify_library_export_selection(self.store, scope, self.run_id, digest_json({**basis, **altered}))
                self.assertEqual((stale.exception.status, stale.exception.code),
                                 (409, "LIBRARY_EXPORT_SELECTION_STALE"))
            for foreign in (TrustedScope("another", "default"), TrustedScope("owner", "other")):
                with self.assertRaises(APIError) as denied:
                    verify_library_export_selection(self.store, foreign, self.run_id, pin)
                self.assertEqual((denied.exception.status, denied.exception.code),
                                 (404, "LIBRARY_EXPORT_UNAVAILABLE"))
            with self.assertRaises(APIError) as invalid:
                verify_library_export_selection(self.store, scope, self.run_id, current)
            self.assertEqual((invalid.exception.status, invalid.exception.code),
                             (400, "LIBRARY_EXPORT_SELECTION_INVALID"))
        self.assertEqual(database(), before)

        # A missing retained VTT is not answered with the previous valid
        # bundle or the still-available MP4. Never rewrite either identity.
        vtt = reader.get(expected_assets["captions"]["revision_id"])
        video = reader.get(expected_assets["video"]["revision_id"])
        video_path = reader.path(video, verify=True)
        reader.path(vtt, verify=True).unlink()
        with self.assertRaises(APIError) as unavailable:
            verify_library_export_selection(self.store, scope, self.run_id, pin)
        self.assertEqual((unavailable.exception.status, unavailable.exception.code),
                         (409, "STORYBOARD_EVIDENCE_HOLD"))
        self.assertEqual(reader.path(video, verify=True), video_path)
        self.assertEqual(database(), before)

    def test_private_library_selection_route_does_not_bootstrap_or_bypass_admission(self):
        from cutline.v3.library_export_selection import current_library_export_binding

        endpoint = self.api + "/library-export-selection"
        self.assertEqual(self.call(endpoint)["status"], 404)
        expected = current_library_export_binding(self.store, TrustedScope("owner", "default"), self.run_id)
        header = {"X-Cutline-Library-Selection": expected["selection_digest"]}
        lock = Path(self.temp.name) / "selected-export-admission.lock"
        lock.touch(mode=0o600)
        self.studio.release_lock = str(lock)

        def snapshot(store):
            with store.tx(False) as cx:
                db = tuple(cx.iterdump())
            return db, {str(p.relative_to(store.root)): p.read_bytes() for p in store.root.rglob("*")
                        if p.is_file() and p != store.db
                        and not p.name.endswith((".sqlite3-wal", ".sqlite3-shm", ".sqlite3-journal"))}

        before = snapshot(self.store)
        with patch.dict(os.environ, {"CUTLINE_V3_LIBRARY_EXPORT_SELECTION": "true"}):
            self.assertEqual(self.call(endpoint, headers=header)["status"], 404)
        with patch.dict(os.environ, {"CUTLINE_V3_LIBRARY_EXPORT_SELECTION": "1"}), \
                patch.object(self.studio.tenants, "workspaces", side_effect=AssertionError("generic catalog bootstrap")), \
                patch.object(self.studio.workspaces, "store", side_effect=AssertionError("named Store bootstrap")), \
                patch("cutline.v3.integration.api_for", side_effect=AssertionError("generic V3 API bootstrap")):
            self.assertEqual(self.call(endpoint, headers=header, authenticated=False)["status"], 401)
            denied = self.call(endpoint, method="POST", headers=header)
            self.assertEqual((denied["status"], denied["headers"]["Allow"]), (405, "GET, HEAD"))
            self.assertEqual(self.call(endpoint)["status"], 400)
            stale = self.call(endpoint, headers={"X-Cutline-Library-Selection": "0" * 64})
            self.assertEqual((stale["status"], json.loads(stale["body"])["code"]),
                             (409, "LIBRARY_EXPORT_SELECTION_STALE"))
            self.assertEqual(self.call(endpoint + "?selection=" + expected["selection_digest"])["status"], 400)
            self.assertEqual(self.call(endpoint, headers={**header, "X-Cutline-Review-Scope": "other/default"})["status"], 409)
            with lock.open("rb") as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                blocked = self.call(endpoint, method="POST", headers=header)
                self.assertEqual((blocked["status"], blocked["headers"]["Retry-After"]), (503, "10"))
                response = self.call(endpoint, headers=header)
                head = self.call(endpoint, method="HEAD", headers=header)
            self.assertEqual((head["status"], head["body"]), (200, ""))
            self.assertEqual((response["status"], json.loads(response["body"])), (200, expected))
            self.assertEqual(response["headers"]["Cache-Control"], "private, no-store")
            self.assertEqual(response["headers"]["X-Cutline-Workspace"], "default")
            self.assertEqual(response["headers"]["X-Cutline-Review-Scope"], "owner/default")
        self.assertEqual(snapshot(self.store), before)

        with patch.dict(os.environ, {"CUTLINE_V3_LIBRARY_EXPORT_SELECTION": "1"}):
            cold = Store(Path(self.temp.name) / "cold-selection")
            self.studio = Studio(cold, "review-ui-fixture")
        named = self.studio.workspaces.create("Do not initialize this workspace")
        cold_before = snapshot(cold)
        with patch.dict(os.environ, {"CUTLINE_V3_LIBRARY_EXPORT_SELECTION": "1"}), \
                patch.object(self.studio.tenants, "workspaces", side_effect=AssertionError("generic catalog bootstrap")), \
                patch.object(self.studio.workspaces, "store", side_effect=AssertionError("named Store bootstrap")), \
                patch("cutline.v3.integration.api_for", side_effect=AssertionError("generic V3 API bootstrap")):
            self.assertEqual(self.call(endpoint, headers=header)["status"], 409)
            self.cookie = "reelfurnace-workspace=" + named
            self.assertEqual(self.call(endpoint, headers=header)["status"], 409)
            self.assertEqual(self.call(endpoint, headers={**header, "X-Cutline-Workspace": named,
                "X-Cutline-Review-Scope": "owner/" + named})["status"], 404)
        self.assertEqual(snapshot(cold), cold_before)
        self.assertFalse((cold.root / "v3").exists())
        self.assertNotIn(named, self.studio.workspaces._cached)

    def test_private_library_media_exact_range_download_and_stale_hold(self):
        from cutline.v3.library_export_selection import current_library_export_binding
        from cutline.v3.library_export_media import filename_for, urls

        owner = TrustedScope("owner", "default")
        selected = current_library_export_binding(self.store, owner, self.run_id)
        locator = urls(selected)
        video, captions = locator["video"], locator["captions"]
        reader = AssetStore(V3Store(self.store, owner, initialize=False), read_only=True)
        source = reader.path(reader.get(selected["artifacts"]["video"]["revision_id"]))
        vtt = reader.path(reader.get(selected["artifacts"]["captions"]["revision_id"]))
        self.assertEqual(self.call(video)["status"], 404)
        with patch.dict(os.environ, {"CUTLINE_V3_LIBRARY_EXPORT_SELECTION": "1",
                                     "CUTLINE_V3_LIBRARY_EXPORT_PLAYBACK": "1"}):
            metadata = self.call(self.api + "/library-export-selection",
                                 headers={"X-Cutline-Library-Selection": selected["selection_digest"]})
            view = json.loads(metadata["body"])
            self.assertEqual(view["media"], locator)
            details = view["export"]
            self.assertEqual((details["width"], details["height"], details["frame_count"], details["fps"],
                              details["video_format"], details["captions_format"]),
                             (720, 1280, selected["duration_frames"], 30, "MP4", "WebVTT"))
            self.assertEqual(details["video_filename"],
                             filename_for(self.run_id, selected["artifacts"]["video"]["revision_id"], "video"))
            self.assertEqual(details["captions_filename"],
                             filename_for(self.run_id, selected["artifacts"]["captions"]["revision_id"], "captions"))
            self.assertTrue(all(selected["selection_digest"] not in link for link in locator.values()))
            self.assertEqual(self.call(locator["poster"], authenticated=False)["status"], 404)
            self.assertEqual(self.call(locator["poster"], headers={"X-Cutline-Review-Scope": "other/default"})["status"], 409)
            poster = self.call(locator["poster"], raw_response=True)
            self.assertEqual((poster["status"], poster["headers"]["Content-Type"], poster["headers"]["Cache-Control"]),
                             (200, "image/png", "private, no-store"))
            self.assertEqual(poster["body"][:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(int.from_bytes(poster["body"][16:20], "big"), 135)
            self.assertEqual(int.from_bytes(poster["body"][20:24], "big"), 240)
            self.assertEqual(self.call(locator["poster"], raw_response=True)["body"], poster["body"])
            self.assertEqual(self.call(video, authenticated=False, headers={"Range": "bytes=1-5"})["status"], 404)
            self.assertEqual(self.call(video, headers={"X-Cutline-Workspace": "other", "Range": "bytes=1-5"})["status"], 409)
            self.assertEqual(self.call(video, method="POST")["status"], 405)
            part = self.call(video, headers={"Range": "bytes=8-19"}, raw_response=True)
            data = source.read_bytes()
            self.assertEqual((part["status"], part["body"]), (206, data[8:20]))
            self.assertEqual(part["headers"]["Content-Range"], f"bytes 8-19/{len(data)}")
            self.assertEqual(part["headers"]["Cache-Control"], "private, no-store")
            self.assertEqual(self.call(video, headers={"Range": "bytes=9-3"})["status"], 416)
            head = self.call(video, method="HEAD")
            self.assertEqual((head["status"], head["body"], head["headers"]["Content-Length"]),
                             (200, "", str(len(data))))
            clip = self.call(locator["download-video"], raw_response=True)
            self.assertEqual((clip["status"], clip["body"]), (200, data))
            self.assertEqual(clip["headers"]["Content-Disposition"],
                             f'attachment; filename="{details["video_filename"]}"')
            expected_vtt = vtt.read_bytes()
            for path in (captions, locator["download-captions"]):
                track = self.call(path, raw_response=True)
                self.assertEqual((track["status"], track["body"]), (200, expected_vtt))
            stale = video.replace(selected["artifacts"]["captions"]["revision_id"], "asset_" + "0" * 32)
            self.assertEqual(self.call(stale, headers={"Range": "bytes=8-19"})["status"], 409)
            # A same-length replacement of only the sidecar must also hold MP4 seeks.
            vtt.write_bytes(bytes([expected_vtt[0] ^ 1]) + expected_vtt[1:])
            self.assertEqual(self.call(video, headers={"Range": "bytes=8-19"})["status"], 409)
            self.assertEqual(self.call(locator["download-captions"])["status"], 409)
            self.assertEqual(self.call(locator["poster"])["status"], 409)

    def test_paged_library_does_not_hash_assets_and_checks_the_registered_exact_pick(self):
        inventory = "/api/v3/library-inventory"
        exact = self.api + "/library-export-selection"
        with patch.dict(os.environ, {"CUTLINE_V3_LIBRARY_EXPORT_SELECTION": "1",
                                     "CUTLINE_V3_LIBRARY_V3_INVENTORY": "1"}):
            with patch.object(AssetStore, "path", side_effect=AssertionError("Inventory read saved artifact bytes")):
                shell = self.call("/library")
                self.assertIn('id="library-v3-inventory"', shell["body"])
                self.assertNotIn('id="library-selection-open"', shell["body"])
                response = self.call(inventory)
                self.assertEqual(response["status"], 200)
                self.assertEqual(self.call(inventory, authenticated=False)["status"], 404)
                self.assertEqual(self.call(inventory, headers={"X-Cutline-Library-Cursor": "wrong"})["status"], 409)
            rows = json.loads(response["body"])["runs"]
            entry = next(row for row in rows if row["run_id"] == self.run_id)
            self.assertEqual(entry["export_status"], "check_required")
            self.assertRegex(entry["selection_pin"], r"^[a-f0-9]{64}$")
            result = self.call(exact, headers={"X-Cutline-Library-Inventory": entry["selection_pin"]})
            self.assertEqual(result["status"], 200)
            self.assertEqual(json.loads(result["body"])["inventory_pin"], entry["selection_pin"])
            self.assertEqual(self.call(exact, headers={"X-Cutline-Library-Inventory": "0" * 64})["status"], 409)

    def test_private_library_inventory_never_substitutes_an_older_verified_export(self):
        from cutline.v3.api import APIError
        from cutline.v3.library_export_selection import (
            current_library_export_binding, recent_library_export_binding,
        )

        owner = TrustedScope("owner", "default")
        current = current_library_export_binding(self.store, owner, self.run_id)
        self.assertEqual(recent_library_export_binding(self.store, owner), current)
        with self.assertRaises(APIError) as forbidden:
            recent_library_export_binding(self.store, TrustedScope("different", "default"))
        self.assertEqual((forbidden.exception.status, forbidden.exception.code),
                         (404, "LIBRARY_EXPORT_UNAVAILABLE"))

        # Use a newer persisted run pointer with no completed graph as an
        # illustration of impossible/incomplete saved evidence; don't copy
        # actual media, create another export, or fake a successful read.
        fabricated = "0" * 8 + "-" + "0" * 4 + "-" + "0" * 4 + "-" + "0" * 4 + "-" + "0" * 12
        with self.store.tx() as cx:
            changed = cx.execute(
                "INSERT INTO v3_runs (id,revision_id,request_id,request_digest,state,created) "
                "SELECT ?,revision_id,'library-incomplete-fixture',request_digest,'review',created+1 "
                "FROM v3_runs WHERE id=?", (fabricated, self.run_id)).rowcount
            self.assertEqual(changed, 1)
        with self.assertRaises(APIError) as held:
            recent_library_export_binding(self.store, owner)
        self.assertEqual((held.exception.status, held.exception.code), (409, "STORYBOARD_EVIDENCE_HOLD"))

        with self.store.tx() as cx:
            cx.execute("UPDATE v3_runs SET state='hold' WHERE id=?", (fabricated,))
        # A held row is not a candidate; this is separate from a chosen
        # completed-looking row failing exact retained verification above.
        self.assertEqual(recent_library_export_binding(self.store, owner), current)
        with self.store.tx() as cx:
            cx.execute("UPDATE v3_runs SET state='hold' WHERE id=?", (self.run_id,))
        self.assertIsNone(recent_library_export_binding(self.store, owner))

    def test_private_library_card_and_separate_review_shell_have_no_media_authority(self):
        from cutline.v3.library_export_selection import current_library_export_binding

        start = "/library"
        shell = start + "/review/" + self.run_id
        script = "/library-selection.js"
        legacy = self.call(start)
        self.assertEqual(legacy["status"], 200)
        self.assertNotIn("library-selection-open", legacy["body"])
        self.assertNotIn("<!-- library-v3-selection -->", legacy["body"])
        self.assertEqual(self.call(shell)["status"], 404)
        self.assertEqual(self.call(script)["status"], 404)
        pin = current_library_export_binding(self.store, TrustedScope("owner", "default"), self.run_id)["selection_digest"]
        with patch.dict(os.environ, {"CUTLINE_V3_LIBRARY_EXPORT_SELECTION": "1"}):
            card = self.call(start)
            self.assertEqual(card["status"], 200)
            self.assertEqual(card["headers"]["Cache-Control"], "private, no-store")
            self.assertIn(f'data-run="{self.run_id}" data-selection="{pin}" disabled', card["body"])
            self.assertNotIn("?handoff=", card["body"])
            self.assertNotIn("/exports/", card["body"])
            self.assertEqual(self.call(shell, authenticated=False)["status"], 404)
            self.assertEqual(self.call(script, authenticated=False)["status"], 404)
            with patch.object(self.studio.tenants, "workspaces", side_effect=AssertionError("generic catalog bootstrap")), \
                    patch.object(self.studio.workspaces, "store", side_effect=AssertionError("named Store bootstrap")), \
                    patch("cutline.v3.integration.api_for", side_effect=AssertionError("generic V3 API bootstrap")):
                review = self.call(shell + "?handoff=00000000-0000-0000-0000-000000000000")
                head = self.call(shell, method="HEAD")
                self.assertEqual((head["status"], head["body"]), (200, ""))
                self.assertEqual(review["status"], 200)
                self.assertEqual(review["headers"]["Cache-Control"], "private, no-store")
                self.assertIn(f'data-run="{self.run_id}"', review["body"])
                self.assertNotIn(pin, review["body"])
                self.assertNotIn("<video", review["body"])
                self.assertNotIn("/reviews/", review["body"])
                self.assertNotIn("/exports/", review["body"])
                self.assertEqual(self.call(script)["headers"]["Content-Type"], "text/javascript; charset=utf-8")
                self.assertEqual(self.call(shell, method="POST")["status"], 404)
            with self.store.tx() as cx:
                cx.execute("UPDATE v3_runs SET state='hold' WHERE id=?", (self.run_id,))
            held = self.call(start)
            self.assertNotIn("library-selection-open", held["body"])
            self.assertNotIn(pin, held["body"])

    def test_real_render_disk_hold_shows_action_without_enabling_review(self):
        graph = V3Store(self.store, TrustedScope("owner", "default"))
        prior = json.loads(self.call(self.api + "/export-technical-status")["body"])
        self.assertEqual(prior["reason"], "VERIFY_PASSED")
        edited = graph.load_revision(self.run_id).manifest
        edited["shots"][0]["purpose"] += " Framing of the resource-hold fixture."
        offer = self.post("/api/v3/plans", {"mode": "offline", "manifest": edited})
        run_id = self.post("/api/v3/runs", {"plan_id": offer["plan_id"], "request_id": "actual-render-disk-hold",
                                          "confirmed_offline": True})["id"]
        handlers = offline_handlers()
        render = handlers["render"]

        def disk_is_full(context, destination):
            # Change only the real preflight observation within the Render
            # call. All other worker, run, asset, and WSGI checks are genuine.
            with patch("cutline.v3.media_probe.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
                return render(context, destination)

        handlers["render"] = disk_is_full
        Worker(graph, handlers=handlers).run_until_idle(run_id)
        endpoint = "/api/v3/runs/" + run_id
        held = json.loads(self.call(endpoint)["body"])
        self.assertEqual((held["state"], held["exports"]), ("hold", []), held)
        self.assertNotIn("recovery", held)
        self.assertTrue(held["public_error"].startswith("MEDIA_DISK_SPACE:"))
        failed, = [node for node in held["nodes"] if node["kind"] == "render" and node["state"] == "failed"]
        self.assertEqual((failed["asset_revision_id"], failed["reason"]), (None, held["public_error"]))
        execution_tables = ("v3_workspace", "v3_execution_revisions", "v3_runs", "v3_nodes", "v3_attempts",
                            "v3_assets", "v3_events", "v3_spend_reservations", "v3_spend_events", "budget_records")
        review_tables = ("v3_review_schema", "v3_review_sessions", "v3_review_evidence", "v3_review_decisions")

        def saved_rows(tables):
            with graph.tx(False) as cx:
                return {table: [tuple(row) for row in cx.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                        for table in tables}

        # The first history GET can legitimately install the empty Review
        # schema. Check that it leaves all execution/spend data unchanged,
        # then compare logical history rather than SQLite page/WAL bytes.
        cold = saved_rows(execution_tables)
        history = self.call(endpoint + "/reviews")
        self.assertEqual(history["status"], 200, history["body"])
        self.assertEqual(json.loads(history["body"])["sessions"], [])
        self.assertEqual(saved_rows(execution_tables), cold)
        before = saved_rows(execution_tables + review_tables)
        for table in review_tables[1:]:
            self.assertEqual(before[table], [], table)
        assets = AssetStore(graph)
        previous = json.loads(self.call(self.api)["body"])
        retained = [assets.get(item["revision_id"]) for item in previous["exports"]
                    if item["label"] in {"Clean video", "Captions"}]
        self.assertEqual(len(retained), 2)
        original_bytes = [assets.path(item, verify=True).read_bytes() for item in retained]
        recovery_endpoint = endpoint + "/offline-recovery"
        reply = self.call(recovery_endpoint)
        self.assertEqual(reply["status"], 200, reply["body"])
        saved_status = json.loads(reply["body"])
        self.assertEqual((saved_status["run_id"], saved_status["scope"], saved_status["revision_id"],
                          saved_status["execution_digest"], saved_status["state"]),
                         (run_id, held["scope"], held["revision_id"], held["execution_digest"], held["state"]))
        action = saved_status["recovery"]["local_resume"]
        self.assertEqual((action["eligible"], action["reason_code"], action["may_start_paid_work"]),
                         (True, "READY_LOCAL_RESUME", False))
        with patch.object(self, "run_id", run_id):
            requests = self.dom("render_resource_hold")
            recovery = self.dom("offline_recovery_status")
        self.assertTrue(requests and all(r["method"] == "GET" for r in requests))
        self.assertTrue(recovery and all(r["method"] == "GET" for r in recovery))
        self.assertGreaterEqual(sum(r["path"] == recovery_endpoint for r in recovery), 6)
        self.assertTrue(all(r["headers"]["X-Cutline-Review-Scope"] == "owner/default" and
                            r["headers"]["X-Cutline-Workspace"] == "default" for r in recovery))
        self.cookie = ""  # The recovery harness switches both tabs away from the original account scope.
        self.assertEqual(saved_rows(execution_tables + review_tables), before)
        self.assertEqual(json.loads(self.call(endpoint)["body"]), held)
        self.assertEqual(json.loads(self.call(self.api + "/export-technical-status")["body"]), prior)
        self.assertEqual([assets.path(item, verify=True).read_bytes() for item in retained], original_bytes)

        # Reuse that genuine held Render only after the independent GET-only
        # panel evidence passed. The next scenario is the exact opt-in command
        # UI against real WSGI, not native browser/Web Locks acceptance.
        finance_tables = ("v3_spend_reservations", "v3_spend_events", "budget_records")
        completed_sources = graph.completed_assets(run_id)
        self.assertTrue(completed_sources)
        before_finance = saved_rows(finance_tables)
        with patch.object(self.studio, "v3_local_render_recovery", True), patch.object(self, "run_id", run_id):
            command_requests = self.dom("offline_recovery_command")
        self.cookie = ""
        posts = [r for r in command_requests if r["method"] == "POST"]
        command_path = endpoint + "/offline-render-recovery-commands"
        self.assertEqual([r["path"] for r in posts], [command_path])
        command = json.loads(posts[0]["body"])
        self.assertEqual(posts[0]["body"], canonical(command))
        outcome_path = command_path + "/" + command["request_id"]
        self.assertTrue(any(r["method"] == "GET" and r["path"] == outcome_path for r in command_requests))
        self.assertTrue(all(r["headers"]["X-Cutline-Review-Scope"] == "owner/default" and
                            r["headers"]["X-Cutline-Workspace"] == "default" for r in command_requests))
        with graph.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_events WHERE run_id=? AND kind='resume'",
                                        (run_id,)).fetchone()[0], 1)
        self.assertEqual(json.loads(self.call(endpoint)["body"])["state"], "queued")
        self.assertEqual(graph.completed_assets(run_id), completed_sources)
        self.assertEqual(saved_rows(finance_tables), before_finance)
        self.assertEqual(json.loads(self.call(self.api + "/export-technical-status")["body"]), prior)
        self.assertEqual([assets.path(item, verify=True).read_bytes() for item in retained], original_bytes)

    def test_real_verify_hold_names_current_failure_without_untrusted_detail(self):
        graph = V3Store(self.store, TrustedScope("owner", "default"))
        assets = AssetStore(graph)
        old_value = json.loads(self.call(self.api + "/export-technical-status")["body"])
        self.assertEqual(old_value["reason"], "VERIFY_PASSED")
        old_video = assets.get(old_value["evidence"]["render_revision_id"])
        prior = assets.path(old_video, verify=True).read_bytes()

        # Real playable MP4 derived from its existing video frames, no AAC. Real
        # Worker retains it as Render; only the genuine Verify emits the hold.
        directory = Path(self.temp.name)
        source = directory / "prior.mp4"
        source.write_bytes(prior)
        bad = directory / "candidate.mp4"
        runner = ToolRunner()
        original = probe_video(source, runner=runner)
        self.assertEqual((original["native_audio_streams"], original["frame_count"]),
                         (1, old_value["evidence"]["frame_count"]))
        # Decode the exact previous video, with one output frame per input
        # frame. Do not depend on packet-copy remuxing its concat edit list.
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-xerror", "-err_detect", "explode",
            "-threads", "1", "-filter_threads", "1", "-protocol_whitelist", "file", "-f", "mov",
            "-enable_drefs", "0", "-use_absolute_path", "0", "-i", source.name,
            "-map", "0:v:0", "-an", "-sn", "-dn", "-vf", "settb=1/30,setpts=N",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-threads:v", "1", "-bf", "0",
            "-pix_fmt", "yuv420p", "-fps_mode:v", "passthrough", "-enc_time_base:v", "1:30",
            "-video_track_timescale", "15360", "-f", "mp4", bad.name],
            cwd=directory, timeout=60, file_limit=64 * 1024 * 1024)
        measured = probe_video(bad, runner=runner)
        self.assertEqual(measured["native_audio_streams"], 0)
        for field in ("width", "height", "fps_num", "fps_den", "frame_count", "duration_num", "duration_den", "codec"):
            self.assertEqual(measured[field], original[field], field)
        edited = graph.load_revision(self.run_id).manifest
        edited["shots"][0]["purpose"] += " Revised framing for the Verify hold fixture."
        offer = self.post("/api/v3/plans", {"mode": "offline", "manifest": edited})
        run_id = self.post("/api/v3/runs", {"plan_id": offer["plan_id"], "request_id": "actual-verify-audio-hold",
                                          "confirmed_offline": True})["id"]
        api = "/api/v3/runs/" + run_id
        endpoint = api + "/export-technical-status"
        handlers = offline_handlers()

        def retain_without_audio(_context, destination):
            shutil.copyfile(bad, destination)
            return measured

        handlers["render"] = retain_without_audio
        Worker(graph, handlers=handlers).run_until_idle(run_id)
        held = graph.get_run(run_id)
        self.assertEqual(held["state"], "hold", held["public_error"])
        self.assertIn("EXPORT_AUDIO_PROFILE", held["public_error"])
        self.assertIsNone(graph.artifact_for_run(run_id, "_verification"))
        self.assertEqual(json.loads(self.call(api)["body"])["exports"], [])
        before = self.store.db.read_bytes()
        response = self.call(endpoint)
        self.assertEqual(response["status"], 200, response["body"])
        value = json.loads(response["body"])
        self.assertEqual((value["status"], value["reason"], value["verify_hold"], value["evidence"]),
                         ("hold", "RUN_HELD", "EXPORT_AUDIO_PROFILE", None))
        self.assertEqual(value["execution_revision_id"], held["revision_id"])
        self.assertNotEqual(value["execution_revision_id"], old_value["execution_revision_id"])
        self.assertNotIn(str(directory), response["body"])
        self.assertEqual(self.store.db.read_bytes(), before)
        self.assertEqual(self.call(endpoint, authenticated=False)["status"], 401)
        self.assertEqual(self.call(endpoint, headers={"X-Cutline-Review-Scope": "other/default"})["status"], 409)
        self.assertEqual(self.call("/api/v3/runs/" + str(uuid4()) + "/export-technical-status")["status"], 404)

        # Retain the same append-only failure event but break the node's
        # exact attempt token. A reason from a different claim cannot bleed in.
        with graph.tx() as cx:
            node = cx.execute("SELECT node_id,claim_token FROM v3_nodes WHERE run_id=? AND kind='verify'",
                              (run_id,)).fetchone()
            cx.execute("UPDATE v3_nodes SET claim_token=? WHERE run_id=? AND node_id=?",
                       (uuid4().hex, run_id, node["node_id"]))
        vague = json.loads(self.call(endpoint)["body"])
        self.assertEqual((vague["status"], vague["reason"], vague["evidence"]), ("hold", "RUN_HELD", None))
        self.assertNotIn("verify_hold", vague)
        with graph.tx() as cx:
            cx.execute("UPDATE v3_nodes SET claim_token=? WHERE run_id=? AND node_id=?",
                       (node["claim_token"], run_id, node["node_id"]))
        with patch.object(self, "run_id", run_id):
            self.assertTrue(all(r["method"] == "GET" for r in self.dom("technical_verify_hold")))
        self.assertEqual(json.loads(self.call(self.api + "/export-technical-status")["body"]), old_value)
        self.assertEqual(assets.path(old_video, verify=True).read_bytes(), prior)

    def test_ordinary_captions_late_endpoint_and_corrupt_owner_sidecar(self):
        graph = V3Store(self.store, TrustedScope("owner", "default"))
        assets = AssetStore(graph)
        prior_status_url = self.api + "/export-technical-status"
        original_status = json.loads(self.call(prior_status_url)["body"])
        self.assertEqual(original_status["reason"], "VERIFY_PASSED")
        original_exports = {item["label"]: item for item in json.loads(self.call(self.api)["body"])["exports"]}
        original_caption = original_exports["Captions"]
        original_video = assets.get(original_exports["Clean video"]["revision_id"])
        original_video_path = assets.path(original_video, verify=True)
        original_video_bytes = original_video_path.read_bytes()
        self.assertEqual(original_status["evidence"]["frame_count"], 720)

        # Ordinary WSGI admission of a distinct edit; genuine Worker
        # renders/claims/ingests everything, including the caption fault.
        edited = graph.load_revision(self.run_id).manifest
        edited["shots"][0]["purpose"] += " Revised framing for the late-caption fixture."
        offer = self.post("/api/v3/plans", {"mode": "offline", "manifest": edited})
        run_id = self.post("/api/v3/runs", {"plan_id": offer["plan_id"], "request_id": "actual-verify-caption-hold",
                                          "confirmed_offline": True})["id"]
        api = "/api/v3/runs/" + run_id
        handlers = offline_handlers()
        produce_captions = handlers["captions"]
        modified = []

        def captions_with_late_endpoint(context, destination):
            metadata = produce_captions(context, destination)
            good = destination.read_bytes()
            # A syntactically valid millisecond WebVTT endpoint one millisecond
            # after the actual 720-frame video. Only the last end changes.
            pattern = rb"(?m)^00:[0-9]{2}:[0-9]{2}\.[0-9]{3} --> (00:[0-9]{2}:[0-9]{2}\.[0-9]{3})$"
            endings = list(re.finditer(pattern, good))
            self.assertGreater(len(endings), 0)
            start, end = endings[-1].span(1)
            bad_end = b"00:00:24.001"
            self.assertLess(good[start:end], bad_end)
            bad = good[:start] + bad_end + good[end:]
            self.assertEqual(len(bad), len(good))
            destination.write_bytes(bad)
            modified.append(bad)
            return metadata

        handlers["captions"] = captions_with_late_endpoint
        Worker(graph, handlers=handlers).run_until_idle(run_id)
        self.assertEqual(len(modified), 1)
        held = graph.get_run(run_id)
        self.assertEqual(held["state"], "hold", held["public_error"])
        self.assertTrue(held["public_error"].startswith("CAPTION_REVISION:"))
        candidate = assets.get(graph.artifact_for_run(run_id, "_render"))
        candidate_caption = assets.get(graph.artifact_for_run(run_id, "_captions"))
        self.assertEqual(candidate.metadata["frame_count"], 720)
        self.assertEqual(assets.path(candidate_caption, verify=True).read_bytes(), modified[0])
        self.assertIsNone(graph.artifact_for_run(run_id, "_verification"))
        self.assertEqual(json.loads(self.call(api)["body"])["exports"], [])
        for asset in (candidate, candidate_caption):
            target = api + "/exports/" + asset.revision_id
            self.assertEqual(self.call(target)["status"], 404)
            self.assertEqual(self.call(target, method="HEAD")["status"], 404)
            self.assertEqual(self.call(target, headers={"Range": "bytes=0-3"})["status"], 404)
        before = self.store.db.read_bytes()
        evidence = self.call(api + "/export-technical-status")
        self.assertEqual(evidence["status"], 200)
        value = json.loads(evidence["body"])
        self.assertEqual((value["status"], value["reason"], value["verify_hold"], value["evidence"]),
                         ("hold", "RUN_HELD", "CAPTION_REVISION", None))
        self.assertEqual(value["execution_revision_id"], held["revision_id"])
        self.assertNotEqual(value["execution_revision_id"], original_status["execution_revision_id"])
        self.assertNotIn("00:00:24.001", evidence["body"])
        self.assertEqual(self.store.db.read_bytes(), before)
        with patch.object(self, "run_id", run_id):
            self.assertTrue(all(r["method"] == "GET" for r in self.dom("technical_caption_hold")))
        self.assertEqual(json.loads(self.call(prior_status_url)["body"]), original_status)
        self.assertEqual(original_video_path.read_bytes(), original_video_bytes)

        # Separately simulate an on-disk byte error in the previously valid
        # fixture. Its immutable rows and asset length stay unchanged.
        old_caption_path = assets.path(assets.get(original_caption["revision_id"]), verify=True)
        old_caption = old_caption_path.read_bytes()
        self.assertTrue(old_caption.startswith(b"WEBVTT"))
        self.assertEqual(self.call(original_caption["url"])["body"].encode(), old_caption)
        permissions = old_caption_path.stat().st_mode & 0o777
        before = self.store.db.read_bytes()
        try:
            old_caption_path.chmod(0o600)
            damaged = b"X" + old_caption[1:]
            self.assertEqual(len(damaged), len(old_caption))
            old_caption_path.write_bytes(damaged)
            old_caption_path.chmod(permissions)
            for method, headers in (("GET", {}), ("HEAD", {}), ("GET", {"Range": "bytes=0-3"})):
                reply = self.call(original_caption["url"], method=method, headers=headers)
                self.assertEqual(reply["status"], 409)
                self.assertNotIn("Content-Disposition", reply["headers"])
                self.assertNotIn("XEBVTT", reply["body"])
            result = json.loads(self.call(prior_status_url)["body"])
            self.assertEqual((result["status"], result["reason"], result["evidence"]),
                             ("hold", "EVIDENCE_MISMATCH", None))
            self.assertEqual(self.store.db.read_bytes(), before)
        finally:
            old_caption_path.chmod(0o600)
            old_caption_path.write_bytes(old_caption)
            old_caption_path.chmod(permissions)
        self.assertEqual(self.call(original_caption["url"])["body"].encode(), old_caption)
        self.assertEqual(json.loads(self.call(prior_status_url)["body"]), original_status)
        self.assertEqual(original_video_path.read_bytes(), original_video_bytes)
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)

    def test_technical_export_needs_private_owner_offline_review_startup(self):
        endpoint = self.api + "/export-technical-status"

        def denies(api):
            with self.assertRaises(APIError) as failure:
                api.get(endpoint)
            self.assertEqual((failure.exception.status, failure.exception.code),
                             (404, "EXPORT_TECHNICAL_STATUS_UNAVAILABLE"))

        owner = api_for(self.studio, None, "default", self.store)
        self.assertEqual(owner.get(endpoint)["status"], "pass")
        denies(MotionPreviewAPI(self.store, TrustedScope("owner", "default"), enabled=True))
        member = "a" * 32
        member_store = Store(Path(self.temp.name) / "member-workspace")
        denies(api_for(self.studio, member, "default", member_store))

        with patch.dict("os.environ", {"CUTLINE_V3_REVIEW_UI": "0"}):
            no_review = Studio(self.store, "review-ui-fixture")
        self.assertFalse(no_review.v3_review_ui_enabled)
        with patch.object(self, "studio", no_review):
            # Process environment now says Review on, but this Studio was
            # initialized without owner Review. A request cannot enable it.
            self.assertEqual(self.call(endpoint)["status"], 404)
        with patch.dict("os.environ", {"CUTLINE_PUBLIC_SIGNUP": "1"}):
            public = Studio(self.store, "public-review-fixture")
        self.assertTrue(public.accounts.public_signup)
        denies(api_for(public, None, "default", self.store))
        with patch.dict("os.environ", {"CUTLINE_ENABLE_LIVE": "1"}):
            live = Studio(self.store, "review-ui-fixture")
            self.assertTrue(live.live.deployment_enabled)
            denies(api_for(live, None, "default", self.store))
        # Turning the env flag off without a private offline Studio restart
        # does not convert a live-started application into an eligible one.
        denies(api_for(live, None, "default", self.store))

    def test_new_edited_run_and_opaque_revision_cannot_inherit_pass(self):
        graph = V3Store(self.store, TrustedScope("owner", "default"))
        original = graph.load_revision(self.run_id)
        edited = original.manifest
        edited["shots"][0]["purpose"] += " Revised offline framing."
        offer = self.post("/api/v3/plans", {"mode": "offline", "manifest": edited})
        new_run = self.post("/api/v3/runs", {"plan_id": offer["plan_id"], "request_id": "new-technical-graph",
                                           "confirmed_offline": True})["id"]
        run_status = f"/api/v3/runs/{new_run}/export-technical-status"
        pending = json.loads(self.call(run_status)["body"])
        self.assertNotEqual(pending["execution_digest"], original.digest)
        self.assertEqual((pending["status"], pending["reason"], pending["evidence"]), ("inconclusive", "VERIFY_PENDING", None))
        self.post(f"/api/v3/runs/{new_run}/cancel", {})
        cancelled = json.loads(self.call(run_status)["body"])
        self.assertEqual((cancelled["status"], cancelled["reason"], cancelled["evidence"]), ("hold", "RUN_CANCELLED", None))
        private = {**original.content(), "compiler_version": "offline-private-unknown-77"}
        pin = digest_json(private)
        revision, opaque, unknown = "execution_" + pin, str(uuid4()), str(uuid4())
        with graph.tx() as cx:
            cx.execute("INSERT INTO v3_execution_revisions(id,digest,document) VALUES (?,?,?)",
                       (revision, pin, canonical({**private, "revision_id": revision, "digest": pin,
                         "provider_dispatch_authorized": False, "production_qualified": False})))
            cx.execute("INSERT INTO v3_runs(id,revision_id,request_id,request_digest,state) VALUES (?,?,?,?,'review')",
                       (opaque, revision, "opaque-technical-scope", pin))
        hidden = self.call(f"/api/v3/runs/{opaque}/export-technical-status")
        missing = self.call(f"/api/v3/runs/{unknown}/export-technical-status")
        self.assertEqual((hidden["status"], hidden["body"]), (404, missing["body"]))
        self.assertEqual(missing["status"], 404)
        self.assertNotIn(pin, hidden["body"])
        other = self.studio.workspaces.create("Different export status workspace")
        self.cookie = "reelfurnace-workspace=" + other
        foreign = self.call(self.api + "/export-technical-status",
                           headers={"X-Cutline-Workspace": other, "X-Cutline-Review-Scope": "owner/" + other})
        self.assertEqual((foreign["status"], foreign["body"]), (404, missing["body"]))

    def test_hold_preview_uses_the_same_read_and_clears_on_lost_scope(self):
        import test_v3_spending_preview as preview
        from test_v3_plan_admission import example

        plan = self.post("/api/v3/plans", {"mode": "offline", "manifest": example()})
        self.run_id = self.post("/api/v3/runs", {
            "plan_id": plan["plan_id"], "request_id": "hold-demo", "confirmed_offline": True})["id"]
        service, offer = preview.synthetic_plan(self.store, self.run_id)
        self.assertTrue(service.fixture_worker(offer, handlers={"audio": preview.accepted}).tick(self.run_id))
        # The existing review history read installs its own journal on first access.
        self.assertEqual(self.call(f"/api/v3/runs/{self.run_id}/reviews")["status"], 200)
        before = preview.snapshot(self.store)
        self.assertTrue(all(r["method"] == "GET" for r in self.dom("fixture_holds")))
        self.assertEqual(before, preview.snapshot(self.store))

    def test_unsupported_plan_keeps_the_historical_totals_without_a_forecast(self):
        from dataclasses import replace
        import test_v3_spending_preview as preview
        from test_v3_plan_admission import example
        from cutline.v3.execution import TrustedScope
        from cutline.v3.plan_admission import COMPARISON_FIXTURE, PlanAdmission
        from cutline.v3.store import V3Store

        plan = self.post("/api/v3/plans", {"mode": "offline", "manifest": example()})
        self.run_id = self.post("/api/v3/runs", {
            "plan_id": plan["plan_id"], "request_id": "other-pin", "confirmed_offline": True})["id"]
        schedule = replace(COMPARISON_FIXTURE, credential_version="synthetic-other")
        service = PlanAdmission(V3Store(self.store, TrustedScope("owner", "default")), schedule,
                                read_schedule=lambda: schedule)
        offer = service.preview(self.run_id, run_cap_cents=454)
        service.reserve(offer, approved_digest=offer.fingerprint, approved_cents=454)
        endpoint = f"/api/v3/runs/{self.run_id}"
        self.assertIsNone(json.loads(self.call(endpoint + "/cost-projection")["body"])["fixture_holds"])
        self.assertEqual(self.call(endpoint + "/reviews")["status"], 200)
        before = preview.snapshot(self.store)
        self.assertTrue(all(r["method"] == "GET" for r in self.dom("unavailable_holds")))
        self.assertEqual(before, preview.snapshot(self.store))

    def test_held_run_shows_saved_reason_named_steps_and_audio(self):
        with self.store.tx() as cx:
            cx.execute("UPDATE v3_runs SET state='hold',public_error=? WHERE id=?",
                       ("Saved audio needs attention", self.run_id))
            cx.execute("UPDATE v3_nodes SET state='failed',reason=? WHERE run_id=? AND node_id='render:video'",
                       ("Missing local inputs", self.run_id))
        self.dom("held_details")

    def test_authenticated_gated_page_and_escaped_server_scope(self):
        for path in ("/reviews", "/reviews/" + self.run_id):
            self.assertEqual(self.call(path, authenticated=False)["status"], 401)
            result = self.call(path)
            self.assertEqual(result["status"], 200)
            self.assertEqual(result["headers"]["Cache-Control"], "private, no-store")
            self.assertIn('name="review-account" content="owner"', result["body"])
            self.assertNotIn("<!-- review-context -->", result["body"])
        settings = self.store.workspace()
        settings["name"] = 'Review <script>"&'
        self.store.save_workspace(settings)
        page = self.call("/reviews")["body"]
        self.assertIn("Review &lt;script&gt;&quot;&amp;", page)
        self.assertNotIn('Review <script>"&', page)
        self.assertIn('href="/reviews"', self.call("/runs")["body"])
        self.studio.v3_review_ui_enabled = False
        self.assertEqual(self.call("/reviews")["status"], 404)
        self.assertEqual(self.call("/reviews/" + self.run_id)["status"], 404)
        self.assertNotIn("Review saved videos", self.call("/runs")["body"])
        # Existing V3 API behavior does not depend on the new UI flag.
        self.assertEqual(self.call(self.api)["status"], 200)
        with patch.dict(os.environ, {"CUTLINE_V3_OFFLINE": "0", "CUTLINE_V3_REVIEW_UI": "1"}):
            disabled = Studio(self.store, "review-ui-fixture")
        self.assertFalse(disabled.v3_review_ui_enabled)
        self.studio = disabled
        self.assertEqual(self.call(self.api)["status"], 404)

    def test_scope_pins_compare_authenticated_scope_without_selecting_it(self):
        original = json.loads(self.call(self.api)["body"])
        path = original["exports"][0]["url"]
        urls = ["/reviews", "/reviews/" + self.run_id, self.api, self.api + "/cost-projection", path]
        for url in urls:
            for query in ("workspace_scope=other", "review_scope=another%2Fdefault",
                          "workspace_scope=default&workspace_scope=default", "review_scope="):
                with self.subTest(url=url, query=query):
                    result = self.call(url + "?" + query)
                    self.assertEqual(result["status"], 409, result)
                    self.assertEqual(json.loads(result["body"])["code"], "WORKSPACE_CHANGED")
                    self.assertNotIn(self.run_id, result["body"])
        for header in ({"X-Cutline-Review-Scope": "another/default"}, {"X-Cutline-Workspace": "another"}):
            result = self.call(self.api + "/review-sessions", method="POST", headers=header,
                               body={"api_version": API_VERSION, "request_id": "wrong-scope"})
            self.assertEqual(result["status"], 409, result)
            self.assertEqual(json.loads(result["body"])["code"], "WORKSPACE_CHANGED")
        self.assertEqual(json.loads(self.call(self.api + "/reviews")["body"])["sessions"], [])
        self.assertEqual(json.loads(self.call(self.api)["body"])["id"], original["id"])

    def test_actual_video_captions_and_evidence_stay_authenticated_private_and_pinned(self):
        run = json.loads(self.call(self.api)["body"])
        self.assertEqual(len(run["exports"]), 3)
        for export in run["exports"]:
            path = export["url"] + "?" + urlencode({"workspace_scope": "default", "review_scope": "owner/default"})
            self.assertEqual(self.call(path, authenticated=False)["status"], 401)
            head = self.call(path, method="HEAD")
            self.assertEqual(head["status"], 200)
            self.assertEqual(head["body"], "")
            self.assertEqual(head["headers"]["Cache-Control"], "private, no-store")
            self.assertEqual(head["headers"]["X-Cutline-Review-Scope"], "owner/default")
            result = self.call(path, headers={"Range": "bytes=0-3"})
            self.assertEqual(result["status"], 206)
            self.assertEqual(result["headers"]["Content-Length"], "4")
            self.assertEqual(result["headers"]["Cache-Control"], "private, no-store")
            self.assertNotIn(str(self.store.root), result["body"])
            if export["label"] == "Captions":
                self.assertTrue(self.call(path)["body"].startswith("WEBVTT"))
            if export["label"] == "Technical evidence":
                self.assertIsInstance(json.loads(self.call(path)["body"]), dict)
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

    def test_scope_query_is_bounded_and_session_link_is_not_free_form(self):
        for query in ("&".join("x=" + str(i) for i in range(6)), "session=outside", "session=&session="):
            self.assertEqual(self.call("/reviews/" + self.run_id + "?" + query)["status"], 400)

    def dom(self, scenario, *, caller=None, session_id="", index=False):
        # Requests travel via JSON lines over pipes to the real WSGI app. No
        # socket, browser, profile, credentials from user sessions or HTTP server.
        child = subprocess.Popen(["node", "tests/review-ui.cjs", scenario, "" if index else self.run_id, session_id],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, bufsize=1)
        requests = []
        timer = time.monotonic() + 35
        selector = selectors.DefaultSelector()
        selector.register(child.stdout, selectors.EVENT_READ)
        buffered = b""
        try:
            while child.poll() is None:
                remaining = timer - time.monotonic()
                if remaining <= 0:
                    self.fail("DOM/API test exceeded its bounded execution time")
                if b"\n" not in buffered:
                    if not selector.select(min(remaining, 1)):
                        continue
                    chunk = os.read(child.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    buffered += chunk
                    if b"\n" not in buffered:
                        continue
                line, buffered = buffered.split(b"\n", 1)
                message = json.loads(line)
                if "control" in message:
                    if message["control"] == "switch_workspace":
                        # Separate DOM invocations in this test may switch away and
                        # back; reuse the distinct real workspace, never the original.
                        if not hasattr(self, "_other_review_workspace"):
                            self._other_review_workspace = self.studio.workspaces.create("Another review workspace")
                        self.cookie = "reelfurnace-workspace=" + self._other_review_workspace
                    elif message["control"] == "expire_session":
                        # Advance only the service clock, without changing stored history.
                        future = time.time() + 7200
                        self.clock = patch("cutline.v3.api.ReviewService", side_effect=lambda store:
                            media_fixtures.ReviewService(store, clock=lambda: future))
                        self.clock.start()
                        self.addCleanup(self.clock.stop)
                    elif message["control"] == "hold_release":
                        lock_path = Path(self.temp.name) / "release.lock"
                        self.release = lock_path.open("w")
                        self.addCleanup(self.release.close)
                        fcntl.flock(self.release, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        self.studio.release_lock = str(lock_path)
                    elif message["control"] == "release_resume":
                        fcntl.flock(self.release, fcntl.LOCK_UN)
                    else:
                        self.fail("Unknown fixture control")
                    response = {"status": 200, "headers": {}, "body": "{}"}
                else:
                    requests.append(message)
                    response = (caller or self.call)(message["path"], method=message.get("method", "GET"),
                                         body=message.get("body"), headers=message.get("headers"))
                try:
                    child.stdin.write(json.dumps({"id": message["id"], **response}) + "\n")
                    child.stdin.flush()
                except BrokenPipeError:
                    break
            code = child.wait(timeout=3)
            stderr = child.stderr.read()
            self.assertEqual(code, 0, stderr)
            self.assertIn("PASS", stderr)
        finally:
            selector.close()
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)
            with suppress(BrokenPipeError):
                child.stdin.close()
            child.stdout.close(); child.stderr.close()
        return requests

    def test_dom_manual_evidence_ratings_keyboard_cancel_and_immutable_history(self):
        requests = self.dom("complete")
        mutations = [r for r in requests if r.get("method") == "POST"]
        self.assertEqual(len(mutations), 5)  # one session, three observations, one review
        history = json.loads(self.call(self.api + "/reviews")["body"])
        self.assertEqual(len(history["sessions"]), 1)
        self.assertIsNotNone(history["sessions"][0]["review_id"])
        self.assertEqual(history["sessions"][0]["recorded_creative_status"], "inconclusive")

    def test_dom_scoped_dimension_jumps_only_use_current_readonly_evidence(self):
        from cutline.v3.quality_report import DIMENSIONS
        from cutline.v3.review_service import PLAYBACK_ATTESTATION, RATING_ATTESTATION

        view = self.post(self.api + "/review-sessions", {"request_id": "fixture-evidence-jump-open"})
        endpoint = self.api + "/review-sessions/" + view["session_id"]
        for index, (start, end) in enumerate(((224, 225), (300, 330))):
            view = self.post(endpoint + "/evidence", {
                "request_id": f"fixture-evidence-jump-{index}", "kind": "temporal_segment",
                "start_frame": start, "end_frame": end, "attestation": PLAYBACK_ATTESTATION,
                "note": "<b>fixture observation</b>; programmatic test setup, not a human review."})
        reported = []
        for index, dimension in enumerate(DIMENSIONS):
            applicable = dimension in view["applicable_dimensions"]
            status = ("fail" if index == 0 else "inconclusive") if applicable else "not_applicable"
            ids = [view["evidence"][index]["id"]] if index < 2 else []
            reported.append({"dimension": dimension, "status": status, "score": 3 if status == "fail" else None,
                             "reason": "Programmatic fixture, not a human rating.", "critical": False, "evidence": ids})
        saved = self.post(endpoint + "/submit", {"request_id": "fixture-evidence-jump-submit",
                                                "dimensions": reported, "attestation": RATING_ATTESTATION})
        self.assertEqual(saved["review"]["decision"]["dimensions"][0]["status"], "fail")
        requests = self.dom("evidence_jumps", session_id=view["session_id"])
        self.assertTrue(all(r.get("method") == "GET" for r in requests))
        self.assertGreaterEqual(sum(r["path"] == endpoint for r in requests), 4)
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_sessions").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_evidence").fetchone()[0], 2)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_decisions").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 0)

    def test_dom_ambiguous_fresh_identity_never_reopens_from_stale_index(self):
        requests = self.dom("scope_index_refresh", index=True)
        self.assertTrue(all(r.get("method") == "GET" for r in requests))
        self.assertEqual(sum(r["path"] == "/api/v3/runs" for r in requests), 3)

    def test_dom_ambiguous_scope_cannot_clear_exact_pending_commit(self):
        requests = self.dom("scope_pending_save")
        writes = [r for r in requests if r.get("method") == "POST"]
        self.assertEqual(len(writes), 3)
        self.assertEqual(writes[-2]["body"], writes[-1]["body"])
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_evidence").fetchone()[0], 1)

    def test_dom_lost_ack_exact_retry_survives_reload_and_changed_fields(self):
        requests = self.dom("lost_ack")
        writes = [r for r in requests if r.get("method") == "POST"]
        self.assertEqual(len(writes), 3)
        self.assertEqual(writes[-2]["body"], writes[-1]["body"])
        session = json.loads(self.call(self.api + "/reviews")["body"])["sessions"][0]
        view = json.loads(self.call(self.api + "/review-sessions/" + session["session_id"])["body"])
        self.assertEqual(len(view["evidence"]), 1)
        self.assertEqual(view["evidence"][0]["note"], "Software test observation: original exact text.")

    def test_dom_scope_change_unloads_media_and_stale_response_cannot_restore_it(self):
        requests = self.dom("scope")
        self.assertEqual(sum(r.get("method") == "POST" for r in requests), 1)

    def test_dom_lost_submission_ack_requires_exact_manual_replay_even_when_history_exists(self):
        requests = self.dom("lost_review_ack")
        writes = [r for r in requests if r.get("method") == "POST"]
        self.assertEqual(len(writes), 3)
        self.assertEqual(writes[-2]["body"], writes[-1]["body"])
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_decisions").fetchone()[0], 1)

    def test_dom_actual_release_fence_refusal_preserves_request_and_retries_once(self):
        requests = self.dom("release")
        writes = [r for r in requests if r.get("method") == "POST"]
        self.assertEqual(len(writes), 3)
        self.assertEqual(writes[-2]["body"], writes[-1]["body"])
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_review_evidence").fetchone()[0], 1)

    def test_dom_failed_refresh_and_storage_failure_preserve_notes_without_writes(self):
        self.dom("failure")

    def test_dom_expired_session_keeps_notes_and_requires_new_attestations(self):
        self.dom("expired")


if __name__ == "__main__":
    unittest.main()
