"""Actual WSGI admission, shared capacity and request-to-MP4 evidence."""
import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import fcntl
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
import wave
from unittest.mock import patch
from uuid import uuid4

from cutline.admission import AuthorityUnavailable, Ticket
from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.audio import synthesize_offline
from cutline.v3.manifest import parse_and_validate_manifest
from cutline.v3.registry import offline_profiles
from cutline.v3.media_probe import ToolRunner, probe_audio, probe_video
from cutline.v3.integration import api_for, WorkspaceWorker, capacity_snapshot, worker_factory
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

    def archive_fixture(self, plan, mutate, *, bad_digest=False, duplicate_scope=False, historical_receipt=False):
        """Insert a historical synthetic revision without enabling an unknown writer."""
        from cutline.v3.execution import canonical, digest_json
        rid = str(uuid4())
        with self.root.tx() as cx:
            document = json.loads(cx.execute("SELECT document FROM v3_execution_revisions WHERE id=?",
                                             (plan["revision_id"],)).fetchone()[0])
            mutate(document)
            content = {k: v for k, v in document.items()
                       if k not in {"revision_id", "digest", "production_qualified", "provider_dispatch_authorized"}}
            digest = digest_json(content)
            document.update(revision_id="execution_" + digest, digest=digest)
            if bad_digest:
                document["digest"] = "0" * 64
            encoded = canonical(document)
            if duplicate_scope:
                scope_field = '"scope":' + canonical(document['scope'])
                self.assertIn(scope_field, encoded)
                encoded = encoded.replace(scope_field, '"scope":{"workspace_id":"earlier",' + canonical(document['scope'])[1:], 1)
            cx.execute("INSERT INTO v3_execution_revisions(id,digest,document) VALUES (?,?,?)",
                       (document["revision_id"], digest, encoded))
            cx.execute("INSERT INTO v3_runs(id,revision_id,request_id,request_digest,state) VALUES (?,?,?,?,'running')",
                       (rid, document["revision_id"], str(uuid4()), digest))
        if historical_receipt:
            # Model the original writer's graph and reservation *before* the
            # hold/archive. They share the real immutable graph identity. No
            # production guard is removed, and neither the revision nor the
            # original spending entry is rewritten when opened by today's API.
            from dataclasses import replace
            from cutline.v3.costing import BudgetLedger
            from test_v3_costing import quote, reserve
            ledger = BudgetLedger(self.root, 'owner/default')
            original_quote = replace(quote(run=rid, amount=100000), revision_id=document['revision_id'], request_digest=digest)
            reserve(ledger, original_quote, 'synthetic-uncertain')
            self.assertTrue(ledger.mark_dispatching('synthetic-uncertain'))
            ledger.record_outcome('synthetic-uncertain', state='uncertain', receipt_ref='fixture-receipt-retained')
        with self.root.tx() as cx:
            cx.execute("UPDATE v3_runs SET state='hold' WHERE id=?",(rid,))
            cx.execute("INSERT INTO v3_events(run_id,kind,detail) VALUES (?,'archived','Synthetic offline archive')", (rid,))
        return rid

    def test_archived_version_errors_are_paired_and_preserve_saved_evidence(self):
        from cutline.v3.costing import BudgetLedger
        with patch('socket.socket', side_effect=AssertionError('offline recovery must not create sockets')):
            plan = self.plan()
            healthy = self.admit(plan)[2]['id']
            legacy = self.root.create('Retained legacy identity fixture', 'Kore', 'fixture', 0)
            legacy_path = '/api/runs/' + legacy
            legacy_before = self.call(legacy_path)
            self.assertEqual(legacy_before[0], 200)
            archived = [self.archive_fixture(plan, lambda d: d.update(schema_version='cutline.execution.future-fixture'), historical_receipt=True),
                        self.archive_fixture(plan, lambda d: d.update(compiler_version='future-compiler-fixture'))]
            ledger = BudgetLedger(self.root, 'owner/default')
            receipt = ledger.inspect('synthetic-uncertain')
            self.assertEqual(receipt['run_id'],archived[0])
            self.assertEqual(receipt['state'],'uncertain')
            with self.root.tx(False) as cx:
                retained=cx.execute('SELECT b.receipt_ref,b.revision_id,r.revision_id FROM v3_spend_reservations b JOIN v3_runs r ON b.run_id=r.id WHERE b.attempt_id=?',('synthetic-uncertain',)).fetchone()
            self.assertEqual(retained[0],'fixture-receipt-retained');self.assertEqual(retained[1],retained[2])
            artifact = self.root.root / legacy / 'retained-fixture.bin'
            artifact.parent.mkdir(exist_ok=True); artifact.write_bytes(b'retained offline artifact identity')
            def snapshot():
                return {p.relative_to(self.root.root): sha256(p.read_bytes()).hexdigest()
                        for p in self.root.root.rglob('*') if p.is_file() and
                        (p.name.endswith(('.sqlite3', '.sqlite3-wal')) or p==artifact)}
            before = snapshot()
            for rid in archived:
                path='/api/v3/runs/'+rid
                get=self.call(path); self.assertEqual(snapshot(),before)
                post=self.call(path+'/resume', data={'api_version':API_VERSION}); self.assertEqual(snapshot(), before)
                self.assertEqual((get[0],post[0]),(409,409)); self.assertEqual(get[2],post[2]); self.assertEqual(get[2], {
                    'api_version':API_VERSION, 'code':'SAVED_REVISION_UNSUPPORTED',
                    'error':'This app version cannot read the saved execution revision. Use a compatible version to inspect or resume the original run.'})
            self.assertEqual(ledger.inspect('synthetic-uncertain'),receipt)
            self.assertEqual(self.call(legacy_path)[2],legacy_before[2]);self.assertEqual(self.call('/api/v3/runs/'+healthy)[0],200)
            self.assertEqual(snapshot(),before)

    def test_wrong_scope_corruption_missing_and_temporarily_unavailable_are_not_unsupported_versions(self):
        from cutline.v3.store import V3Store
        plan=self.plan(); healthy=self.admit(plan)[2]['id']
        detail='/api/v3/runs/'+healthy
        ineligible=self.call(detail+'/resume',data={'api_version':API_VERSION})
        self.assertEqual((ineligible[0],ineligible[2]),(409,{'error':'Only a held or cancelled offline execution can resume.'}))
        archived=[self.archive_fixture(plan,lambda d:d.update(schema_version='another-version',scope={'account_id':'other','workspace_id':'default'})),
                  self.archive_fixture(plan,lambda d:d.update(schema_version='corrupt-version'),bad_digest=True),
                  self.archive_fixture(plan,lambda d:d.update(schema_version='ambiguous-version'),duplicate_scope=True),
                  self.archive_fixture(plan,lambda d:d.update(schema_version=None))]
        for rid in archived:
            path='/api/v3/runs/'+rid
            for reply in (self.call(path), self.call(path+'/resume',data={'api_version':API_VERSION})):
                self.assertEqual(reply[0],409);self.assertEqual(set(reply[2]),{'error'})
        missing=self.call('/api/v3/runs/'+str(uuid4()));self.assertEqual((missing[0],missing[2]['code']),(404,'RUN_UNAVAILABLE'))
        bad_request=self.call(detail+'/resume',data={'api_version':'unsupported-request'});self.assertEqual((bad_request[0],bad_request[2]['code']),(400,'API_VERSION'))
        with patch.object(V3Store,'load_revision',side_effect=sqlite3.OperationalError('synthetic temporary outage')):
            for reply in (self.call(detail),self.call(detail+'/resume',data={'api_version':API_VERSION})):
                self.assertEqual(reply[0],503);self.assertNotIn('code',reply[2])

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

    def test_assessment_routes_cover_invalid_stages_without_creating_work(self):
        self.plan()  # Initialize infrastructure; compare every retained table and row thereafter.
        old = self.root.db.read_bytes()
        def post(manifest):
            return self.call("/api/v3/plans", data={"api_version": API_VERSION, "mode": "offline", "manifest": manifest})
        def cycle(m):
            m["shots"][0]["depends_on"] = ["shot_1"]
            m["shots"][1]["depends_on"] = ["shot_0"]
        cases = [
            ("UNEXPECTED_FIELD", lambda m: m.update(extra=1)),
            ("DUPLICATE_ID", lambda m: m["audio"][0].update(id="shot_0")),
            ("DANGLING_REFERENCE", lambda m: m["shots"][0].update(scene_id="unavailable")),
            ("DEPENDENCY_CYCLE", cycle),
            ("UNDECLARED_REPETITION", lambda m: m["shots"][1].update(prompt=m["shots"][0]["prompt"])),
            ("TIMELINE_GAP", lambda m: m["timeline"]["video"][1].update(start_frame=271)),
            ("TIMELINE_OVERLAP", lambda m: m["timeline"]["video"][1].update(start_frame=269)),
            ("VALUE_OUT_OF_RANGE", lambda m: m["timeline"]["video"][0].update(start_frame=-1)),
            ("UNKNOWN_CAPABILITY", lambda m: m["shots"][0]["generation"].update(capability_id="unknown")),
            ("UNSUPPORTED_MODE", lambda m: m["shots"][0]["generation"].update(mode="reference_to_video")),
        ]
        with (patch.object(self.studio.tenants.admission, "slot", side_effect=AssertionError("no capacity")),
              patch("cutline.v3.costing.BudgetLedger.reserve", side_effect=AssertionError("no paid reservation")),
              patch("cutline.v3.provider_adapters.OmniAdapter.submit", side_effect=AssertionError("no dispatch")),
              patch("socket.socket", side_effect=AssertionError("no network"))):
            for raw, code in ((b'{"n":NaN}', "INVALID_JSON"), (b'{"n":Infinity}', "INVALID_JSON"),
                              (b'{"n":-Infinity}', "INVALID_JSON"), (b'{"n":1,"n":2}', "INVALID_JSON"),
                              (b' ' * 262145, "REQUEST_SIZE")):
                status, _, error = self.call("/api/v3/plans", method="POST", raw=raw)
                self.assertEqual((status, error.get("code")), (400, code), error)
                self.assertEqual((error["details"][0]["code"],error["details"][0]["path"]), (code,"$"))
                self.assertTrue(error["details"][0]["action"])
                self.assertEqual(self.root.db.read_bytes(), old)
            for code, mutate in cases:
                with self.subTest(code=code):
                    m = fixture_manifest(2)
                    mutate(m)
                    status, _, error = post(m)
                    self.assertEqual((status, error["code"]), (422, "INVALID_PLAN"), error)
                    findings = [x for x in error["details"] if x["code"] == code]
                    self.assertTrue(findings, error)
                    self.assertTrue(all(x["path"] and x["action"] for x in findings))
                    self.assertEqual(self.root.db.read_bytes(), old)
        for count in (2, 4, 7):
            with self.subTest(shots=count):
                plan = self.plan(count=count)
                assessment = plan["assessment"]
                self.assertEqual(assessment["schema_version"], "cutline.plan-assessment.v2")
                self.assertEqual(assessment["provider_exposure_cents"], 0)
                self.assertEqual(assessment["planned_work"]["source_frames"], 720)
                self.assertIsNone(assessment["all_in_cost_cents"])
                self.assertFalse(assessment["provider_dispatch_authorized"])
                self.assertEqual(self.admit(plan)[0], 201)

    def test_v3_http_size_refuses_before_consuming_body_and_keeps_legacy_shape(self):
        class Unread:
            def read(self, *args):
                raise AssertionError("invalid declared length must never consume the body")
        self.plan()
        before = self.root.db.read_bytes()
        with (patch("cutline.v3.provider_adapters.OmniAdapter.submit", side_effect=AssertionError("no dispatch")),
              patch("cutline.v3.costing.BudgetLedger.reserve", side_effect=AssertionError("no reserve")),
              patch.object(self.studio.tenants.admission, "slot", side_effect=AssertionError("no capacity"))):
            for claimed in ("262145","0","-1","not-a-length"):
                headers = {"CONTENT_LENGTH": claimed, "wsgi.input": Unread()}
                status, _, error = self.call("/api/v3/plans", method="POST", headers=headers)
                self.assertEqual((status,error["code"],error["details"][0]["path"]),(400,"REQUEST_SIZE","$"))
                self.assertTrue(error["details"][0]["action"])
                if claimed == "not-a-length":
                    self.assertNotIn(claimed, error["error"])
            status, _, error = self.call("/api/v3/plans",method="POST",raw=b"{}",headers={"CONTENT_LENGTH":"3"})
            self.assertEqual((status,error["code"]),(400,"REQUEST_SIZE"))
            status, _, error = self.call("/api/runs",method="POST",
                                         headers={"CONTENT_LENGTH":"5001","wsgi.input":Unread()})
            self.assertEqual((status,error),(400,{"error":"Invalid request size."}))
            status, _, error = self.call("/api/v3/plans",method="POST",
                headers={"CONTENT_LENGTH":"262145","wsgi.input":Unread(),"HTTP_X_CUTLINE_INTENT":""})
            self.assertEqual(status,403)
        self.assertEqual(before,self.root.db.read_bytes())

    def test_bound_source_work_uses_scoped_probed_geometry_cadence_and_per_node_charge(self):
        from cutline.v3.plan_assessment import ENVELOPE
        directory = Path(self.temp.name)
        media = directory / "independent-1080p60.mp4"
        ToolRunner().run("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", "color=c=black:s=1920x1080:r=60",
            "-frames:v", "180", "-an", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1",
            "-pix_fmt", "yuv420p", str(media)], cwd=directory)
        metadata = probe_video(media)
        self.assertEqual((metadata["width"], metadata["height"], metadata["frame_count"]), (1920, 1080, 180))
        store = api_for(self.studio,None,"default",self.root).assets
        def source(facts):
            return store.ingest(media, asset_id="input", kind="video", metadata=facts, provenance="synthetic_offline")
        original = source(metadata)
        for malformed in ({"width":True},{"frame_count":None}):
            with self.assertRaises(ValueError):
                source(dict(metadata, **malformed))  # The ingest boundary already rejects these.
        invalid = [source(dict(metadata, **changes)) for changes in
                   ({"width":8193},{"frame_count":181},{"fps_num":30},{"decode_complete":False})]
        invalid.append(source({key:value for key,value in metadata.items() if key != "codec"}))
        manifest = fixture_manifest(7)
        measured = 720*1280*720 + 2*(1920*1080*180 - 720*1280*90)
        def body(asset):
            return {"api_version":API_VERSION,"mode":"offline","manifest":manifest,
                    "asset_bindings":{"shot_0":asset.revision_id, "shot_1":asset.revision_id}}
        with predecessor_modules(self) as (_, integration):
            previous = integration.api_for(self.studio,None,"default",self.root)
            historical = previous.preview(body(original))
        with patch("cutline.v3.media_probe.ToolRunner.run", side_effect=AssertionError("no re-probe in HTTP")):
            with patch("cutline.v3.api.ENVELOPE", replace(ENVELOPE, source_pixel_frames=measured)):
                status,_,p = self.call("/api/v3/plans",data=body(original))
                self.assertEqual(status,200,p)
                self.assertEqual(p["assessment"]["planned_work"]["source_pixel_frames"],measured)
                self.assertEqual(p["assessment"]["planned_work"]["declared_source_pixel_frames"],720*1280*720)
            before = self.root.db.read_bytes()
            with (patch.object(self.studio.tenants.admission,"slot", side_effect=AssertionError("no slot")),
                  patch("cutline.v3.costing.BudgetLedger.reserve", side_effect=AssertionError("no reserve")),
                  patch("cutline.v3.provider_adapters.OmniAdapter.submit", side_effect=AssertionError("no dispatch"))):
                with patch("cutline.v3.api.ENVELOPE",replace(ENVELOPE,source_pixel_frames=measured-1)):
                    for status,_,error in (self.call("/api/v3/plans",data=body(original)),self.admit(historical)):
                        self.assertEqual((status,error["details"][0]["code"]),(422,"PLAN_SOURCE_WORK_LIMIT"),error)
                for malformed in invalid:
                    status,_,error = self.call("/api/v3/plans",data=body(malformed))
                    self.assertEqual(status,422,error)
                    self.assertEqual([(x["code"],x["item_id"]) for x in error["details"]],
                                     [("SOURCE_WORK_UNVERIFIED","shot_0"),("SOURCE_WORK_UNVERIFIED","shot_1")])
                self.assertEqual(before,self.root.db.read_bytes())

    def test_changed_physical_sanity_limit_requires_new_preview_even_when_both_values_fit(self):
        from cutline.v3.media_probe import DEFAULT_LIMITS
        proposed = self.plan()
        original = self.admit(proposed, request_id="prior-physical-bound")[2]["id"]
        self.assertEqual(proposed["assessment"]["measured_video_input_limits"]["fps"],120)
        before = self.root.db.read_bytes()
        with (patch("cutline.v3.plan_assessment.DEFAULT_LIMITS", replace(DEFAULT_LIMITS, max_fps=119)),
              patch.object(self.studio.tenants.admission, "slot", side_effect=AssertionError("no capacity"))):
            status,_,body = self.admit(proposed,request_id="different-physical-bound")
            self.assertEqual((status,body["code"]),(409,"PLAN_POLICY_CHANGED"))
            status,_,body = self.admit(proposed,request_id="prior-physical-bound")
            self.assertEqual((status,body["replayed"],body["id"]),(201,True,original))
        self.assertEqual(self.root.db.read_bytes(),before)

    def test_trimmed_source_work_default_limit_and_genuine_predecessor_replay(self):
        import copy
        def trimmed(count):
            m = fixture_manifest(2)
            event, shot, placement = m["events"][0], m["shots"][0], m["timeline"]["video"][0]
            m["events"], m["shots"], m["timeline"]["video"] = [], [], []
            for i in range(count):
                e = dict(event, id=f"event_{i}", description=f"Distinct action number {i}.")
                s = dict(copy.deepcopy(shot), id=f"shot_{i}", event_ids=[e["id"]],
                         prompt=f"Distinct camera setup number {i}.", purpose=f"Introduce action {i}.")
                s["generation"]["duration_frames"] = 450
                start, end = i * 720 // count, (i+1) * 720 // count
                m["events"].append(e); m["shots"].append(s)
                m["timeline"]["video"].append(dict(placement, id=f"video_{i}", shot_id=s["id"],
                                                   start_frame=start, duration_frames=end-start))
            m["scenes"][0]["event_ids"] = [e["id"] for e in m["events"]]
            return m
        exact = self.plan(manifest=trimmed(16))
        self.assertEqual(exact["assessment"]["planned_work"]["source_pixel_frames"], 6_635_520_000)
        self.assertEqual(exact["summary"]["duration_frames"], 720)
        oversized = trimmed(17)  # Same 24-second edit, different source work.
        data = {"api_version": API_VERSION, "mode": "offline", "manifest": oversized}
        with predecessor_modules(self) as (_, integration):
            old = integration.api_for(self.studio, None, "default", self.root)
            historic = old.preview(data)
            receipt = old.admit({"api_version": API_VERSION, "plan_id": historic["plan_id"],
                                 "request_id": "original-trimmed", "confirmed_offline": True})
        before = self.root.db.read_bytes()
        with (patch.object(self.studio.tenants.admission, "slot", side_effect=AssertionError("no capacity")),
              patch("cutline.v3.costing.BudgetLedger.reserve", side_effect=AssertionError("no paid reservation")),
              patch("cutline.v3.provider_adapters.OmniAdapter.submit", side_effect=AssertionError("no dispatch")),
              patch("socket.socket", side_effect=AssertionError("no network"))):
            for status, _, error in (self.call("/api/v3/plans", data=data), self.admit(historic)):
                self.assertEqual((status, error["code"]), (422, "INVALID_PLAN"), error)
                self.assertEqual(error["details"][0]["code"], "PLAN_SOURCE_WORK_LIMIT")
            replay = self.admit(historic, request_id="original-trimmed")
            self.assertEqual((replay[2]["id"], replay[2]["replayed"]), (receipt["id"], True))
        self.assertEqual(self.root.db.read_bytes(), before)

    def test_resource_boundaries_pin_and_narration_adapter_contract(self):
        from cutline.v3.plan_assessment import ENVELOPE
        m = fixture_manifest(2, speech_metadata={"sample_count": 16000, "sample_rate": 16000})
        m["audio"][0]["text"] = "é" * 2048   # Exactly 4096 UTF-8 bytes for an unbound source.
        p = self.plan(manifest=m)
        self.assertEqual(p["assessment"]["planned_work"]["narration_utf8_bytes"], 4096)
        first = self.admit(p, request_id="original-narration")
        self.assertEqual(first[0], 201)
        before = self.root.db.read_bytes()
        with (patch.object(self.studio.tenants.admission, "slot", side_effect=AssertionError("no capacity")),
              patch("cutline.v3.costing.BudgetLedger.reserve", side_effect=AssertionError("no paid reservation")),
              patch("cutline.v3.provider_adapters.OmniAdapter.submit", side_effect=AssertionError("no dispatch")),
              patch("socket.socket", side_effect=AssertionError("no network"))):
            for text, code in (("é" * 2048 + "a", "SPEECH_TEXT"), ("One. " * 33, "UTTERANCE_LIMIT")):
                m["audio"][0]["text"] = text
                status, _, error = self.call("/api/v3/plans", data={"api_version": API_VERSION, "mode":"offline", "manifest":m})
                self.assertEqual((status, error["details"][0]["code"], error["details"][0]["item_id"]), (422, code, "voice"), error)
            with patch("cutline.v3.api.ENVELOPE", replace(ENVELOPE, narration_utf8_bytes=4095)):
                fresh = self.admit(p)
                self.assertEqual((fresh[0], fresh[2]["code"]), (409, "PLAN_POLICY_CHANGED"))
                m["audio"][0]["text"] = "é" * 2048
                status, _, error = self.call("/api/v3/plans", data={"api_version": API_VERSION, "mode":"offline", "manifest":m})
                self.assertEqual((status, error["details"][0]["code"]), (422, "PLAN_NARRATION_BYTES_LIMIT"), error)
                replay = self.admit(p, request_id="original-narration")
                self.assertEqual((replay[2]["replayed"], replay[2]["id"]), (True, first[2]["id"]))
        self.assertEqual(before, self.root.db.read_bytes())

    def test_capability_endpoint_is_additive_readonly_and_does_not_admit_motion(self):
        from cutline.v3.motion_capabilities import REVISION
        self.plan()
        before = self.root.db.read_bytes()
        with (patch("cutline.v3.costing.BudgetLedger.reserve", side_effect=AssertionError("no reservation")),
              patch("cutline.v3.provider_adapters.OmniAdapter.submit", side_effect=AssertionError("no dispatch")),
              patch("socket.socket", side_effect=AssertionError("no network"))):
            status, _, report = self.call("/api/v3/capabilities")
            self.assertEqual(status, 200)
            self.assertEqual(report["schema_version"], "cutline.capabilities.v1")
            motion = report["motion_contract"]
            self.assertEqual(motion["revision"], REVISION)
            self.assertEqual(motion["modes"]["reference_to_video"]["reference_images_max"], 6)
            self.assertFalse(motion["modes"]["reference_to_video"]["offline_adapter"])
            self.assertFalse(motion["dispatch_authorized"])
            self.assertIsNone(motion["pricing"]["maximum_microusd"])
        self.assertEqual(self.root.db.read_bytes(), before)

    def test_live_motion_refusal_reports_exact_hold_and_no_forecast_for_invalid_inputs(self):
        self.plan()
        before = self.root.db.read_bytes()
        with (patch("cutline.v3.costing.BudgetLedger.reserve", side_effect=AssertionError("no reserve")),
              patch("cutline.v3.provider_adapters.OmniAdapter.submit", side_effect=AssertionError("no dispatch")),
              patch("socket.socket", side_effect=AssertionError("no network"))):
            for change, code in (({"mode": "extend"}, "MODE_UNIMPLEMENTED"),
                                 ({"width": 1280, "height": 720}, "UNSUPPORTED_SIZE"),
                                 ({"reference_asset_ids": ["reference"]}, "UNSUPPORTED_REFERENCES"),
                                 ({}, "INVALID_PROMPT")):
                with self.subTest(change=change):
                    draft = fixture_manifest(2)
                    for shot in draft["shots"]:
                        shot["generation"]["capability_id"] = "google-omni-720p"
                    draft["shots"][0]["generation"].update(change)
                    if not change:
                        draft["shots"][0]["prompt"] = "Hidden\x00control"
                    status, _, body = self.call("/api/v3/plans", data={"api_version": API_VERSION,
                        "mode": "live", "manifest": draft})
                    self.assertEqual((status, body["code"]), (409, "LIVE_EXECUTION_DISABLED"), body)
                    details = body["details"]
                    self.assertNotIn("assessment", details)
                    self.assertFalse(details["provider_dispatch_authorized"])
                    self.assertEqual(details["motion_issues"][0]["code"], code)
                    self.assertNotIn("Hidden", json.dumps(details))
        self.assertEqual(self.root.db.read_bytes(), before)

    def test_existing_live_refusal_reports_output_component_not_a_quote(self):
        self.plan()
        manifest = fixture_manifest(2)
        for shot in manifest["shots"]:
            shot["generation"]["capability_id"] = "google-omni-720p"
        data = {"api_version":API_VERSION, "mode":"live", "manifest":manifest}
        before = self.root.db.read_bytes()
        with (patch.object(self.studio.tenants.admission, "slot", side_effect=AssertionError("no capacity")),
              patch("cutline.v3.costing.BudgetLedger.reserve", side_effect=AssertionError("no reservation")),
              patch("cutline.v3.provider_adapters.OmniAdapter.submit", side_effect=AssertionError("no dispatch")),
              patch("socket.socket", side_effect=AssertionError("no network"))):
            for cents, blocked in ((0, True), (166, True), (167, False), (1000000, False), (None, False)):
                body = dict(data, planning_ceiling_cents=cents) if cents is not None else data
                status, _, error = self.call("/api/v3/plans", data=body)
                self.assertEqual((status, error["code"]), (409, "LIVE_EXECUTION_DISABLED"), error)
                outcome = error["details"]["assessment"]
                self.assertEqual(bool(outcome["issues"]), blocked)
                if blocked:
                    self.assertEqual(outcome["issues"][0]["code"], "VIDEO_COMPONENT_OVER_CEILING")
                self.assertEqual(outcome["video_output_estimate"]["video_usd"], "1.668096")
                self.assertIn("COMPLETE_QUOTE_REQUIRED", outcome["holds"])
                self.assertIn("video_inputs", outcome["video_output_estimate"]["missing_components"])
                self.assertIsNone(outcome["provider_exposure_cents"])
                self.assertIsNone(outcome["all_in_cost_cents"])
                self.assertFalse(outcome["provider_dispatch_authorized"])
                self.assertNotIn("plan_id", error)
            for invalid in (True, -1, 1.5, 1000001, None):
                status, _, error = self.call("/api/v3/plans", data=dict(data, planning_ceiling_cents=invalid))
                self.assertEqual((status, error["code"]), (400, "COMPARISON_CEILING"))
            status, _, unknown = self.call("/api/v3/plans", data=dict(data, mode="buy"))
            self.assertEqual((status, unknown["code"]), (409, "LIVE_EXECUTION_DISABLED"))
            status, _, unknown = self.call("/api/v3/plans", data=dict(data, mode="offline", planning_ceiling_cents=100))
            self.assertEqual((status, unknown["code"]), (400, "REQUEST_FIELDS"))
        self.assertEqual(self.root.db.read_bytes(), before)

    def test_saved_preview_registry_change_blocks_only_new_work(self):
        # Both proposals are genuine immutable rows with the original registry.
        saved = self.plan()
        pending = self.plan(count=4)
        first = self.admit(saved, request_id="completed-admission")
        self.assertEqual(first[0], 201, first[2])
        with self.root.tx(False) as cx:
            before = list(cx.iterdump())
        with (patch("cutline.v3.api.REGISTRY_VERSION", "fixture-registry-next"),
              patch.object(self.studio.tenants.admission, "slot",
                           side_effect=AssertionError("no new admission may reserve capacity")),
              patch("socket.socket", side_effect=AssertionError("no provider calls"))):
            for proposal in (pending, saved):
                status, _, body = self.admit(proposal, request_id="after-rollover")
                self.assertEqual((status, body["code"]), (409, "PLAN_POLICY_CHANGED"), body)
            replay = self.admit(saved, request_id="completed-admission")
            self.assertEqual((replay[0], replay[2]["replayed"], replay[2]["id"]),
                             (201, True, first[2]["id"]))
        with self.root.tx(False) as cx:
            self.assertEqual(list(cx.iterdump()), before)
        with patch("cutline.v3.api.REGISTRY_VERSION", "fixture-registry-next"):
            refreshed = self.plan(count=4)
            admitted = self.admit(refreshed, request_id="after-rollover")
            self.assertEqual((admitted[0], admitted[2]["replayed"]), (201, False))

    def test_saved_preview_effective_profile_change_even_with_same_version(self):
        plan = self.plan()
        # Real policy values can change accidentally without a revision bump.
        # Billing increment is a planning input; this is not a paid quote.
        profiles = offline_profiles()
        changed = {key: replace(profile, billing_increment_frames=60)
                   for key, profile in profiles.items()}
        with self.root.tx(False) as cx:
            before = list(cx.iterdump())
        with (patch("cutline.v3.api.offline_profiles", return_value=changed),
              patch.object(self.studio.tenants.admission, "slot",
                           side_effect=AssertionError("stale policy cannot allocate a slot")),
              patch("socket.socket", side_effect=AssertionError("no provider calls"))):
            status, _, body = self.admit(plan)
            self.assertEqual((status, body["code"]), (409, "PLAN_POLICY_CHANGED"), body)
        with self.root.tx(False) as cx:
            self.assertEqual(list(cx.iterdump()), before)
        with patch("cutline.v3.api.offline_profiles", return_value=changed):
            refreshed = self.plan()
            self.assertNotEqual(refreshed["digest"], plan["digest"])
            self.assertEqual(self.admit(refreshed)[0], 201)

    def test_saved_short_video_is_refused_in_preview_and_fresh_admission_but_replays(self):
        manifest = fixture_manifest(7)
        first = manifest["timeline"]["video"][0]
        self.assertEqual(first["duration_frames"], 90)
        # A real 24fps clip contains 3s, exactly the first 90 edit frames.
        directory = Path(self.temp.name)
        path = directory / "source.mp4"
        ToolRunner().run("ffmpeg", ["-v", "error", "-f", "lavfi", "-i",
            "testsrc2=size=64x64:rate=24", "-frames:v", "72", "-an",
            "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", str(path)], cwd=directory)
        source = api_for(self.studio, None, "default", self.root).assets.ingest(path,
            asset_id="source", kind="video", metadata=probe_video(path), provenance="synthetic_offline")
        def data():
            return {"api_version": API_VERSION, "mode": "offline", "manifest": manifest,
                    "asset_bindings": {"shot_0": source.revision_id}}
        self.assertEqual(self.call("/api/v3/plans", data=data())[0], 200)
        # A 1-frame offset still fits the requested generator envelope, not
        # this bound source. Predecessor legitimately saved and admitted it.
        manifest["shots"][0]["generation"]["duration_frames"] += 30
        first["source_in_frame"] = 1
        with predecessor_modules(self) as (_, integration):
            old = integration.api_for(self.studio, None, "default", self.root)
            saved = old.preview(data())
            original = old.admit({"api_version": API_VERSION, "plan_id": saved["plan_id"],
                                  "request_id": "original-trim", "confirmed_offline": True})
        with self.root.tx(False) as cx:
            before = list(cx.iterdump())
        with (patch.object(self.studio.tenants.admission, "slot", side_effect=AssertionError("no slot")),
              patch("socket.socket", side_effect=AssertionError("offline only"))):
            rejected = (self.call("/api/v3/plans", data=data()), self.admit(saved, request_id="fresh-trim"))
            for status, _, body in rejected:
                self.assertEqual((status, body["code"]), (422, "INVALID_PLAN"), body)
                issue, = body["details"]
                self.assertEqual((issue["code"], issue["path"], issue["item_id"]),
                                 ("VIDEO_SHORT", "$.timeline.video[0].duration_frames", first["id"]))
                self.assertTrue(issue["action"])
            replay = self.admit(saved, request_id="original-trim")
            self.assertEqual((replay[0], replay[2]["replayed"], replay[2]["id"]),
                             (201, True, original["id"]))
        with self.root.tx(False) as cx:
            self.assertEqual(list(cx.iterdump()), before)

    def test_bound_speech_uses_recorded_samples_and_frame_rounding_not_planned_length(self):
        rate, requested = 48000, 144000
        manifest = fixture_manifest(7, speech_metadata={"sample_rate": rate, "sample_count": requested})
        assets = api_for(self.studio, None, "default", self.root).assets
        with patch("socket.socket", side_effect=AssertionError("offline only")):
            for delta, valid in ((-1601, False), (-1600, True), (0, True), (1, False)):
                with self.subTest(delta=delta):
                    path = Path(self.temp.name) / f"speech-{delta}.wav"
                    with wave.open(str(path), "wb") as wav:
                        wav.setparams((1, 2, rate, 0, "NONE", "PCM"))
                        wav.writeframes(b"\xc0\x03" * (requested + delta))
                    source = assets.ingest(path, asset_id="retained_voice", kind="audio",
                                          metadata=probe_audio(path), provenance="synthetic_offline")
                    payload = {"api_version": API_VERSION, "mode": "offline", "manifest": manifest,
                               "asset_bindings": {"voice": source.revision_id}}
                    with self.root.tx(False) as cx:
                        before = list(cx.iterdump())
                    status, _, body = self.call("/api/v3/plans", data=payload)
                    if valid:
                        self.assertEqual(status, 200, body)
                        self.assertEqual(self.admit(body)[0], 201)
                    else:
                        self.assertEqual((status, body["code"]), (422, "INVALID_PLAN"), body)
                        issue, = body["details"]
                        self.assertEqual((issue["code"], issue["path"], issue["item_id"]),
                                         ("SPEECH_TIMING_HOLD", "$.timeline.audio[0].duration_frames",
                                          manifest["timeline"]["audio"][0]["id"]))
                        with self.root.tx(False) as cx:
                            self.assertEqual(list(cx.iterdump()), before)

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

    def test_owner_offline_recovery_projection_preserves_legacy_actions_and_retained_holds(self):
        from unittest.mock import PropertyMock

        from cutline.v3.costing import BudgetLedger
        from test_v3_costing import quote, reserve

        self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline recovery only")))
        rid = self.admit(self.plan())[2]["id"]
        endpoint = "/api/v3/runs/" + rid
        body = {"api_version": API_VERSION}
        self.studio.v3_review_ui_enabled = True
        suffix = "/offline-recovery"
        pin = {"HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/default"}

        def read(url):
            status, headers, value = self.call(url + suffix, headers=pin)
            self.assertEqual(status, 200, value)
            self.assertEqual(headers["Cache-Control"], "private, no-store")
            self.assertEqual(headers["X-Cutline-Workspace"], "default")
            self.assertEqual(headers["X-Cutline-Review-Scope"], "owner/default")
            self.assertEqual(set(value), {"api_version", "scope", "run_id", "revision_id",
                                         "execution_digest", "state", "recovery"})
            self.assertEqual(value["scope"], {"account_id": "owner", "workspace_id": "default"})
            current = self.call(url, headers=pin)[2]
            self.assertNotIn("recovery", current)
            self.assertEqual((value["api_version"], value["run_id"], value["revision_id"],
                              value["execution_digest"], value["state"]),
                             (API_VERSION, current["id"], current["revision_id"],
                              current["execution_digest"], current["state"]))
            self.assertEqual(value["revision_id"], "execution_" + value["execution_digest"])
            self.assertEqual(value["recovery"]["schema_version"], "cutline.offline-run-recovery.v1")
            return value["recovery"]["local_resume"]

        self.assertEqual(self.call(endpoint + suffix, headers={"HTTP_AUTHORIZATION": ""})[0], 401)
        self.assertEqual(self.call(endpoint + suffix,
                         headers={"HTTP_X_CUTLINE_REVIEW_SCOPE": "different/default"})[0], 409)
        self.assertEqual(self.call(endpoint + suffix, data=body, headers=pin)[0], 404)
        self.assertEqual(self.call(endpoint + suffix + "/extra", headers=pin)[0], 404)
        missing_url = "/api/v3/runs/11111111-1111-1111-1111-111111111111" + suffix
        missing = self.call(missing_url, headers=pin)
        self.assertEqual((missing[0], missing[2]), (404, {
            "api_version": API_VERSION, "code": "OFFLINE_RECOVERY_UNAVAILABLE",
            "error": "Offline recovery status is unavailable."}))
        other = self.studio.workspaces.create("Different offline recovery workspace")
        foreign = self.call(endpoint + suffix, cookie="reelfurnace-workspace=" + other,
                            scope=other, headers={"HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/" + other})
        self.assertEqual((foreign[0], foreign[2]), (missing[0], missing[2]))
        queued = self.call(endpoint)[2]
        self.assertEqual(queued["actions"], {"resume": False, "cancel": True})
        self.assertEqual(read(endpoint)["reason_code"], "RUN_NOT_HELD")
        self.assertEqual(self.call(endpoint + "/cancel", data=body)[0], 200)
        ready = self.call(endpoint)[2]
        self.assertTrue(ready["actions"]["resume"])
        self.assertEqual(read(endpoint)["reason_code"], "READY_LOCAL_RESUME")
        modern_store = api_for(self.studio, None, "default", self.root).store
        self.assertNotIn("recovery", modern_store.get_run(rid))
        self.assertEqual(self.call(endpoint, headers=pin)[2], ready)
        with patch.object(self.studio.accounts, "public_signup", True):
            hosted = self.call(endpoint, scope="owner/default")
            self.assertEqual((hosted[0], hosted[2]), (200, ready))
            hidden = self.call(endpoint + suffix, scope="owner/default", headers=pin)
            self.assertEqual((hidden[0], hidden[2]), (missing[0], missing[2]))
        with patch.object(type(self.studio.live), "deployment_enabled", new_callable=PropertyMock, return_value=True):
            live_mode_read = self.call(endpoint)
            self.assertEqual((live_mode_read[0], live_mode_read[2]), (200, ready))
            hidden = self.call(endpoint + suffix, headers=pin)
            self.assertEqual((hidden[0], hidden[2]), (missing[0], missing[2]))
        with patch.object(self.studio, "v3_review_ui_enabled", False):
            for url in (endpoint + suffix, missing_url):
                hidden = self.call(url, headers=pin)
                self.assertEqual((hidden[0], hidden[2]), (missing[0], missing[2]))
        with patch.object(self.studio, "v3_offline_enabled", False):
            # The existing V3 constructor denies all these resources before
            # the private route is selected; this reveals no run identity.
            blocked = (404, {"api_version": API_VERSION, "code": "V3_DISABLED",
                             "error": "V3 local execution is not enabled in this environment."})
            for url in (endpoint, endpoint + suffix, missing_url):
                disabled = self.call(url, headers=pin)
                self.assertEqual((disabled[0], disabled[2]), blocked)
        # A real request-level reservation through the existing ledger is
        # possible without a plan_reserved event. It is not a billed request.
        finance_id = self.admit(self.plan())[2]["id"]
        finance_url = "/api/v3/runs/" + finance_id
        self.assertEqual(self.call(finance_url + "/cancel", data=body)[0], 200)
        saved = self.call(finance_url)[2]
        ledger = BudgetLedger(self.root, "owner/default")
        exact_quote = replace(quote(run=finance_id, amount=100_000), revision_id=saved["revision_id"],
                              request_digest=saved["execution_digest"])
        reserve(ledger, exact_quote, "recovery-existing-held-request")

        def records():
            with self.root.tx(False) as cx:
                return {table: cx.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                        for table in ("v3_runs", "v3_execution_revisions", "v3_nodes", "v3_assets",
                                      "v3_events", "v3_attempts", "v3_spend_reservations",
                                      "v3_spend_events", "budget_records")}

        before = records()
        self.assertFalse(any(row["run_id"] == finance_id and row["kind"] == "plan_reserved"
                             for row in before["v3_events"]))
        self.assertEqual(len(before["v3_spend_reservations"]), 1)
        self.assertEqual(before["v3_spend_reservations"][0]["state"], "prepared")
        self.assertEqual(read(endpoint)["reason_code"], "READY_LOCAL_RESUME")
        for _ in range(2):
            self.assertEqual(self.call(finance_url, headers=pin)[2], saved, "ordinary GET stays equivalent")
            action = read(finance_url)
            self.assertEqual((action["eligible"], action["reason_code"], action["may_start_paid_work"]),
                             (False, "ORIGINAL_SPEND_REVIEW_REQUIRED", False))
        self.assertEqual(records(), before)

        with self.root.tx() as cx:
            # Model a retained cohort marker without an attached ledger row.
            cx.execute("INSERT INTO v3_events(run_id,kind,detail) VALUES (?,'plan_reserved',?)",
                       (rid, "Existing synthetic cohort marker"))
        marker_before = records()
        self.assertFalse(any(row["scope"] == "owner/default" and row["run_id"] == rid
                             for row in marker_before["v3_spend_reservations"]))
        marked = self.call(endpoint)[2]
        self.assertEqual(marked["actions"], ready["actions"])
        self.assertNotIn("recovery", marked)
        action = read(endpoint)
        self.assertEqual((action["eligible"], action["reason_code"], action["may_start_paid_work"]),
                         (False, "ORIGINAL_PLAN_REVIEW_REQUIRED", False))
        self.assertEqual(records(), marker_before)

        with self.root.tx() as cx:
            # A durable legacy/synthetic quarantine record, not a provider call.
            cx.execute("UPDATE v3_runs SET state='hold' WHERE id=?", (rid,))
            cx.execute("UPDATE v3_nodes SET state='uncertain' WHERE run_id=? AND ordinal=0", (rid,))
        held = self.call(endpoint)[2]
        self.assertFalse(held["actions"]["resume"])
        self.assertNotIn("recovery", held)
        action = read(endpoint)
        self.assertEqual((action["eligible"], action["reason_code"], action["may_start_paid_work"]),
                         (False, "ORIGINAL_OPERATION_UNRESOLVED", False))
        denied = self.call(endpoint + "/resume", data=body)
        self.assertEqual(denied[0], 409)
        self.assertEqual(self.call(endpoint)[2], held)
        self.assertEqual(self.call(endpoint + "/resume", data={**body, "may_start_paid_work": True})[0], 400)
        # A fixture-only new row can model imported identity corruption
        # without editing any saved run or disabling immutable-history guards.
        invalid_id, invalid_digest = str(uuid4()), "0" * 64
        self.assertNotEqual(saved["execution_digest"], invalid_digest)
        with self.root.tx() as cx:
            cx.execute("INSERT INTO v3_runs(id,revision_id,request_id,request_digest,state) "
                       "VALUES (?,?,?,?,'hold')",
                       (invalid_id, saved["revision_id"], str(uuid4()), invalid_digest))
            cx.execute("INSERT INTO v3_nodes(run_id,node_id,ordinal,kind,state,request_digest,dependencies) "
                       "SELECT ?,node_id,ordinal,kind,'pending',request_digest,dependencies "
                       "FROM v3_nodes WHERE run_id=?",
                       (invalid_id, finance_id))
        corrupt = records()
        status, _, invalid = self.call("/api/v3/runs/" + invalid_id + suffix, headers=pin)
        self.assertEqual(status, 409, invalid)
        self.assertNotIn("recovery", invalid)
        self.assertEqual(records(), corrupt)
        self.assertEqual(self.call(endpoint, headers=pin)[2], held)
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_spend_reservations").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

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
        endpoint = "/api/v3/runs/" + rid + "/cost-projection"
        self.assertEqual(self.call(endpoint, **opts)[0], 200)
        status, _, message = self.call(endpoint, **other)
        self.assertEqual(status, 404, message)
        preview = self.plan(**opts)
        data = {"api_version": API_VERSION, "mode": "offline", "comparison_cents": 454,
                "ranked_plans": [{"plan_id": preview["plan_id"], "rank": 1}]}
        result = self.call("/api/v3/plans/compare", data=data, **other)
        self.assertEqual(result[0], 404, result[2])
        self.assertNotIn(preview["plan_id"], json.dumps(result[2]))
        self.assertNotIn(rid, json.dumps(message))
        self.assertNotIn("settled_cents", message)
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
