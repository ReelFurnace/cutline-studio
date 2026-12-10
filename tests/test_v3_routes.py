"""Actual WSGI admission, shared capacity and request-to-MP4 evidence."""
import base64
from concurrent.futures import ThreadPoolExecutor
import fcntl
from io import BytesIO
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from cutline.admission import AuthorityUnavailable, Ticket
from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.audio import synthesize_offline
from cutline.v3.manifest import parse_and_validate_manifest
from cutline.v3.registry import offline_profiles
from cutline.v3.integration import WorkspaceWorker, capacity_snapshot, worker_factory
from cutline.worker_supervisor import Supervisor
from tools.v3_render_fixture import SCRIPT, fixture_manifest
from historical_v3_reader import predecessor_modules


class V3Routes(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict("os.environ", {"CUTLINE_V3_OFFLINE": "1"}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.root = Store(Path(self.temp.name) / "studio")
        self.studio = Studio(self.root, "local-fixture-password")
        self.auth = "Basic " + base64.b64encode(b"owner:local-fixture-password").decode()

    def call(self, path, *, data=None, method=None, raw=None, headers=None, cookie="", scope="default"):
        method = method or ("GET" if data is None and raw is None else "POST")
        raw = raw if raw is not None else json.dumps(data or {}).encode()
        e = {"PATH_INFO": path, "REQUEST_METHOD": method, "QUERY_STRING": "",
             "HTTP_AUTHORIZATION": self.auth, "HTTP_COOKIE": cookie,
             "HTTP_HOST": "localhost", "wsgi.url_scheme": "http",
             "HTTP_X_CUTLINE_INTENT": "studio", "HTTP_X_CUTLINE_WORKSPACE": scope,
             "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(raw)), "wsgi.input": BytesIO(raw)}
        e.update(headers or {})
        meta = []
        body = b"".join(self.studio(e, lambda status, fields: meta.extend([int(status.split()[0]), dict(fields)])))
        if meta[1]["Content-Type"] == "application/json" and body:
            body = json.loads(body)
        return *meta, body

    def plan(self, *, count=2, manifest=None, **kwargs):
        result = self.call("/api/v3/plans", data={"api_version": API_VERSION, "mode": "offline",
            "manifest": manifest or fixture_manifest(count)}, **kwargs)
        self.assertEqual(result[0], 200, result[2])
        return result[2]

    def admit(self, plan, *, request_id=None, **kwargs):
        return self.call("/api/v3/runs", data={"api_version": API_VERSION, "plan_id": plan["plan_id"],
            "request_id": request_id or str(uuid4()), "confirmed_offline": True}, **kwargs)

    def test_explicit_auth_flag_scope_and_origin_guards(self):
        self.assertEqual(self.call("/api/v3/capabilities", headers={"HTTP_AUTHORIZATION": ""})[0], 401)
        with patch.dict("os.environ", {}, clear=True):
            self.studio = Studio(self.root, "local-fixture-password")
        self.assertEqual(self.call("/api/v3/capabilities")[0], 404)
        self.studio.v3_offline_enabled = True
        payload = {"api_version": API_VERSION, "mode": "offline", "manifest": fixture_manifest(2)}
        for headers, expected in (({"HTTP_X_CUTLINE_WORKSPACE": ""}, 409),
                                  ({"HTTP_X_CUTLINE_INTENT": ""}, 403),
                                  ({"HTTP_ORIGIN": "https://hostile.invalid"}, 403)):
            self.assertEqual(self.call("/api/v3/plans", data=payload, headers=headers)[0], expected)
        with self.root.tx(False) as cx:
            self.assertFalse(cx.execute("SELECT 1 FROM sqlite_master WHERE name='v3_runs'").fetchone())

    def test_large_variable_preview_uses_strict_bounded_json(self):
        plan = self.plan(count=7)
        self.assertEqual(plan["summary"]["shots"], 7)
        for raw in (b'{"api_version":"x","api_version":"y"}', b'{"a":NaN}', b'{"a":1e999}',
                    b'{"a":"\\ud800"}', b'[' * 40 + b'0' + b']' * 40, b' ' * 262145):
            self.assertEqual(self.call("/api/v3/plans", raw=raw)[0], 400)
        self.assertEqual(self.call("/api/v3/plans", raw=b'{}', headers={"CONTENT_LENGTH": "10"})[0], 400)
        live = self.call("/api/v3/plans", data={"api_version": API_VERSION, "mode": "live", "manifest": fixture_manifest(2)})
        self.assertEqual((live[0], live[2]["code"]), (409, "LIVE_EXECUTION_DISABLED"))

    def test_unaligned_narration_trim_is_a_draft_not_an_executable_plan(self):
        # Planning-only input. Real measured speech across cuts is tested in the media suite.
        manifest = fixture_manifest(7, minimum_frames=720)
        # Narration is the *first* source but *second* placement: identify by ID, not array index.
        quiet = manifest["audio"][0]
        quiet["planned_duration_frames"] = 361
        manifest["audio"].insert(0, {"id": "voice", "kind": "narration", "text": SCRIPT,
            "planned_duration_frames": 361, "measured_duration_frames": None, "depends_on": []})
        placements = manifest["timeline"]["audio"]
        placements[0].update(duration_frames=360, source_in_frame=1)
        placements.append({"id": "voice_placement", "audio_id": "voice", "start_frame": 360,
                           "duration_frames": 360, "source_in_frame": 1})
        # An in-bounds motion trim is not the unsupported speech edit.
        manifest["shots"][0]["generation"]["duration_frames"] = 120
        manifest["timeline"]["video"][0]["source_in_frame"] = 1
        draft = parse_and_validate_manifest(json.dumps(manifest), capabilities=offline_profiles())
        self.assertTrue(draft.valid, draft.issues)
        with patch("socket.socket", side_effect=AssertionError("Planning must not dispatch a provider")):
            status, _, body = self.call("/api/v3/plans", data={"api_version": API_VERSION,
                                                            "mode": "offline", "manifest": manifest})
        self.assertEqual((status, body.get("api_version"), body.get("code")), (422, API_VERSION, "INVALID_PLAN"), body)
        self.assertEqual([(i["code"], i["path"], i["item_id"]) for i in body["details"]],
            [("SPEECH_TRIM_UNVERIFIED", "$.timeline.audio[1].source_in_frame", "voice_placement")])
        self.assertTrue(body["details"][0]["action"])
        with self.root.tx(False) as cx:
            for table in ("v3_api_plans", "v3_execution_revisions", "v3_runs", "v3_nodes", "v3_events",
                          "v3_attempts", "v3_assets", "v3_spend_reservations", "budget_records", "admission_slots"):
                self.assertEqual(cx.execute("SELECT count(*) FROM " + table).fetchone()[0], 0, table)

        # The complete utterance now crosses two visual cuts. Keep the minimum,
        # motion trim and explicit silence untouched; no paid or actual media call.
        placements[1]["source_in_frame"] = 0
        manifest["audio"][0]["planned_duration_frames"] = 360
        self.assertEqual(sum(360 < item["start_frame"] < 720 for item in manifest["timeline"]["video"]), 2)
        plan = self.plan(manifest=manifest)
        self.assertEqual((plan["summary"]["narration_segments"], plan["summary"]["duration_frames"]), (1, 720))
        self.assertEqual(plan["cost"]["provider_calls"], 0)
        self.assertFalse(plan["provider_dispatch_authorized"])

    def test_old_trim_preview_rejects_new_admission_but_replays_prior_request(self):
        manifest = json.loads((Path(__file__).parent / "fixtures/v3_manifest/2_shots.json").read_text())
        manifest["audio"][0]["planned_duration_frames"] += 1
        manifest["timeline"]["audio"][0]["source_in_frame"] = 1
        # Model an ordinary rolling update. The old compiler created a proposal
        # and admitted one request under its original policy, with real authority.
        with predecessor_modules(self) as (_, integration):
            old = integration.api_for(self.studio, None, "default", self.root)
            plan = old.preview({"api_version": API_VERSION, "mode": "offline", "manifest": manifest})
            previous = old.admit({"api_version": API_VERSION, "plan_id": plan["plan_id"],
                                  "request_id": "old-submission", "confirmed_offline": True})
        before = self.root.db.read_bytes()
        with patch("socket.socket", side_effect=AssertionError("Admission must not dispatch a provider")):
            status, _, body = self.admit(plan, request_id="new-submission")
            self.assertEqual((status, body.get("code")), (422, "INVALID_PLAN"), body)
            self.assertEqual([(i["code"], i["path"], i["item_id"]) for i in body["details"]],
                [("SPEECH_TRIM_UNVERIFIED", "$.timeline.audio[0].source_in_frame", "voice_placement")])
            with patch("cutline.v3.api.time.time", return_value=plan["expires_at"] + 1):
                replay = self.admit(plan, request_id="old-submission")
                expired = self.admit(plan, request_id="expired-submission")
            self.assertEqual((replay[0], replay[2]["id"], replay[2]["replayed"]), (201, previous["id"], True))
            self.assertEqual((expired[0], expired[2]["code"]), (409, "PLAN_EXPIRED"))
        self.assertEqual(self.root.db.read_bytes(), before)

    def test_unordered_tracks_are_drafts_not_executable_previews(self):
        manifest = fixture_manifest(4, minimum_frames=720, speech_metadata={"sample_count": 480000, "sample_rate": 48000})
        original = json.dumps(manifest)
        for tracks in (("video",), ("audio",), ("video", "audio")):
            with self.subTest(tracks=tracks):
                manifest = json.loads(original)
                expected = []
                for track in tracks:
                    entries = manifest["timeline"][track]
                    entries[-2], entries[-1] = entries[-1], entries[-2]
                    expected.append((track.upper() + "_PLACEMENT_ORDER",
                                     f"$.timeline.{track}[{len(entries)-1}].start_frame", entries[-1]["id"]))
                shuffled = json.dumps(manifest)
                draft = parse_and_validate_manifest(shuffled, capabilities=offline_profiles())
                self.assertTrue(draft.valid, draft.issues)
                self.assertEqual(draft.manifest["timeline"], manifest["timeline"])
                with patch("socket.socket", side_effect=AssertionError("Preview must not dispatch")):
                    status, _, body = self.call("/api/v3/plans", data={"api_version": API_VERSION,
                                                "mode": "offline", "manifest": manifest})
                self.assertEqual((status, body.get("code")), (422, "INVALID_PLAN"), body)
                self.assertEqual([(i["code"], i["path"], i["item_id"]) for i in body["details"]], expected)
                self.assertTrue(all(i["action"] for i in body["details"]))
        with self.root.tx(False) as cx:
            for table in ("v3_api_plans", "v3_execution_revisions", "v3_runs", "v3_nodes", "v3_attempts",
                          "v3_events", "v3_assets", "v3_spend_reservations", "budget_records", "admission_slots"):
                self.assertEqual(cx.execute("SELECT count(*) FROM " + table).fetchone()[0], 0, table)
        # Same placements, exact floor, speaking across cuts: no padding, trimming or extra calls.
        plan = self.plan(manifest=json.loads(original))
        self.assertEqual(plan["summary"]["duration_frames"], 720)
        self.assertEqual(plan["cost"]["provider_calls"], 0)
        self.assertEqual(self.admit(plan)[0], 201)

    def test_shuffled_historical_plan_preserves_replay_but_refuses_fresh_admission(self):
        manifest = json.loads((Path(__file__).parent / "fixtures/v3_manifest/2_shots.json").read_text())
        for track in ("video", "audio"):
            manifest["timeline"][track].reverse()
        with predecessor_modules(self) as (_, integration):
            old = integration.api_for(self.studio, None, "default", self.root)
            plan = old.preview({"api_version": API_VERSION, "mode": "offline", "manifest": manifest})
            previous = old.admit({"api_version": API_VERSION, "plan_id": plan["plan_id"],
                                  "request_id": "shuffled-previous", "confirmed_offline": True})
        before = self.root.db.read_bytes()
        with patch("socket.socket", side_effect=AssertionError("Admission must not dispatch")):
            status, _, body = self.admit(plan, request_id="shuffled-new")
            self.assertEqual((status, body.get("code")), (422, "INVALID_PLAN"), body)
            self.assertEqual([(i["code"], i["path"], i["item_id"]) for i in body["details"]],
                [("VIDEO_PLACEMENT_ORDER", "$.timeline.video[1].start_frame", "video_0"),
                 ("AUDIO_PLACEMENT_ORDER", "$.timeline.audio[1].start_frame", "voice_placement")])
            with patch("cutline.v3.api.time.time", return_value=plan["expires_at"] + 1):
                replay = self.admit(plan, request_id="shuffled-previous")
                expired = self.admit(plan, request_id="shuffled-expired")
            self.assertEqual((replay[0], replay[2]["id"], replay[2]["replayed"]), (201, previous["id"], True))
            self.assertEqual((expired[0], expired[2]["code"]), (409, "PLAN_EXPIRED"))
        self.assertEqual(self.root.db.read_bytes(), before)

    def test_release_fence_prevents_preview_and_admission(self):
        plan = self.plan()
        lock_path = Path(self.temp.name) / "release.lock"
        lock_path.touch()
        self.studio.release_lock = str(lock_path)
        with lock_path.open("r") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.admit(plan)[0], 503)
            self.assertEqual(self.call("/api/v3/plans", data={})[0], 503)
        self.assertEqual(self.call("/api/v3/runs")[2]["runs"], [])

    def test_lost_ack_and_concurrent_replay_keep_one_run_and_capacity_slot(self):
        plan, request_id = self.plan(), "bounded-client-request"
        with patch.object(Ticket, "confirm", side_effect=OSError("lost acknowledgement")):
            self.assertEqual(self.admit(plan, request_id=request_id)[0], 503)
        self.studio = Studio(Store(self.root.root, require_existing=True), "local-fixture-password")
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda _: self.admit(plan, request_id=request_id), range(8)))
        self.assertEqual({result[0] for result in results}, {201})
        self.assertEqual(len({result[2]["id"] for result in results}), 1)
        self.studio.tenants.admission.refresh()
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_runs").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM admission_slots WHERE kind='v3' AND state='active'").fetchone()[0], 1)

    def test_cancel_resume_and_disable_preserve_capacity_semantics(self):
        rid = self.admit(self.plan())[2]["id"]
        endpoint = "/api/v3/runs/" + rid
        self.assertEqual(self.call(endpoint + "/cancel", data={"api_version": API_VERSION})[0], 200)
        self.studio.tenants.admission.refresh()
        self.assertFalse(capacity_snapshot(self.root)[rid]["active"])
        self.assertEqual(self.call(endpoint + "/resume", data={"api_version": API_VERSION})[0], 200)
        self.assertTrue(capacity_snapshot(self.root)[rid]["active"])
        with self.root.tx() as cx:
            cx.execute("UPDATE v3_runs SET state='hold' WHERE id=?", (rid,))
            cx.execute("UPDATE v3_nodes SET state='uncertain' WHERE run_id=? AND ordinal=0", (rid,))
        with patch.dict("os.environ", {}, clear=True):
            self.studio = Studio(Store(self.root.root, require_existing=True), "local-fixture-password")
        self.studio.tenants.admission.refresh()
        self.assertTrue(capacity_snapshot(self.root)[rid]["active"])
        self.assertEqual(self.call(endpoint)[0], 404)
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT state FROM admission_slots WHERE kind='v3'").fetchone()[0], "active")

    def test_legacy_and_v3_share_hosted_capacity_and_cross_account_scope(self):
        # Existing OIDC tests verify authentication; this injects verified member
        # identities to exercise the actual two queue admission routes.
        members = ("a" * 32, "b" * 32)
        self.studio.accounts.public_signup = True
        self.studio.accounts.origin = "http://localhost"
        self.studio.accounts.authenticated = lambda cookie: False
        self.studio.accounts.member = lambda cookie: cookie if cookie in members else None
        self.studio.accounts.members = lambda: members
        self.studio.tenants.members = self.studio.accounts.members
        self.auth = ""
        for member in members:
            self.studio.tenants.workspaces(member).store("default").save_workspace(
                {"name": "Test", "brief": "Explain motion", "voice": "Kore", "cap": 550})
        opts = {"cookie": members[0], "scope": members[0] + "/default", "headers": {"HTTP_ORIGIN": "http://localhost"}}
        rid = self.admit(self.plan(**opts), **opts)[2]["id"]
        self.assertEqual(self.admit(self.plan(**opts), **opts)[0], 409)
        other = {"cookie": members[1], "scope": members[1] + "/default", "headers": {"HTTP_ORIGIN": "http://localhost"}}
        self.assertEqual(self.call("/api/v3/runs/" + rid, **other)[0], 404)
        with patch("cutline.admission.MAX_HOSTED_PENDING", 1):
            self.assertEqual(self.admit(self.plan(**other), **other)[0], 409)
            # A retained legacy run consumes the same global slot after V3 is
            # cancelled; no provider request is needed to prove authority.
            self.call("/api/v3/runs/" + rid + "/cancel", data={"api_version": API_VERSION}, **opts)
            legacy = self.studio.tenants.workspaces(members[0]).store("default")
            with self.studio.tenants.admission.slot(members[0], "default", str(uuid4()), hosted=True, new_run=True) as ticket:
                legacy_id = legacy.create("Legacy fixture", "Kore", "fixture", 0)
                ticket.confirm(run_id=legacy_id, active=True)
            self.assertEqual(self.admit(self.plan(**other), **other)[0], 409)

    def test_global_dispatch_fence_propagates_before_a_v3_handler(self):
        rid = self.admit(self.plan())[2]["id"]
        worker = WorkspaceWorker(self.studio, None, "default", self.root)
        calls = []
        def guard(run_id, **kwargs):
            calls.append((run_id, kwargs))
            raise AuthorityUnavailable("Fixture global authority loss")
        worker.set_dispatch_guard(guard)
        with patch.dict(worker.v3.handlers, {"video": lambda *_: self.fail("Handler ran after global fence loss")}):
            with self.assertRaises(AuthorityUnavailable):
                worker.tick()
        self.assertEqual(calls, [(rid, {"kind": "v3", "version": 1})])
        self.assertTrue(capacity_snapshot(self.root)[rid]["active"])

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")), "Real media tools required")
    def test_authenticated_request_to_measured_mp4_and_scoped_range_download(self):
        with patch("socket.socket", side_effect=AssertionError("Offline route integration cannot use network")):
            measured = synthesize_offline(SCRIPT, Path(self.temp.name) / "planning.wav")
            plan = self.plan(manifest=fixture_manifest(7, speech_metadata=measured))
            admitted = self.admit(plan)
            self.assertEqual(admitted[0], 201, admitted[2])
            rid = admitted[2]["id"]
            class StopAfterIdle:
                stopped = False
                checks = 0
                def is_set(self):
                    self.checks += 1
                    return self.stopped or self.checks > 200
                def wait(self, seconds):
                    self.stopped = True
            supervisor = Supervisor(self.studio, engine_factory=worker_factory(self.studio))
            supervisor.serve(StopAfterIdle())
            self.assertIsNone(supervisor.fatal_reason)
            result = self.call("/api/v3/runs/" + rid)[2]
            self.assertEqual(result["state"], "review", result)
            self.assertFalse(result["production_qualified"])
            self.assertEqual(len(result["storyboard"]), 7)
            urls = {item["label"]: item["url"] for item in result["exports"]}
            video = self.call(urls["Clean video"])
            self.assertEqual(video[0], 200)
            self.assertEqual(video[2][4:8], b"ftyp")
            partial = self.call(urls["Clean video"], headers={"HTTP_RANGE": "bytes=0-63"})
            self.assertEqual(partial[0], 206)
            self.assertEqual(partial[2], video[2][:64])
            self.assertEqual(self.call(urls["Clean video"], method="HEAD")[2], b"")
            self.assertEqual(self.call(urls["Clean video"], headers={"HTTP_RANGE": "bytes=-0"})[0], 416)
            self.assertEqual(self.call(urls["Clean video"], headers={"HTTP_RANGE": "bytes=0-2", "HTTP_IF_RANGE": '"old"'})[0], 200)
            self.assertTrue(self.call(urls["Captions"])[2].startswith(b"WEBVTT"))
            evidence = json.loads(self.call(urls["Technical evidence"])[2])
            self.assertEqual(evidence["video"]["frame_count"], 720)
            self.assertEqual(evidence["creative_status"], "not_reviewed")
            other = self.studio.workspaces.create("Another workspace")
            cookie = self.studio.workspaces.cookie(other).split(";", 1)[0]
            self.assertEqual(self.call(urls["Clean video"], cookie=cookie, scope=other)[0], 404)
            self.studio.tenants.admission.refresh()
            self.assertFalse(capacity_snapshot(self.root)[rid]["active"])
            with self.root.tx(False) as cx:
                self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
