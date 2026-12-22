"""Actual retained media, scoped API and explicit measured edit recovery.

All data and declarations are software fixtures. Socket creation is forbidden;
the motion sources are local calibration footage, never provider-quality proof.
"""
from array import array
import base64
from contextlib import contextmanager
import copy
from dataclasses import replace
import fcntl
import hashlib
from io import BytesIO
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
import wave

from cutline.admission import Ticket
from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.costing import BudgetLedger
from cutline.v3.execution import canonical, digest_json
from cutline.v3.integration import WorkspaceWorker, api_for
from cutline.v3.media_probe import ToolRunner, probe_video, sha256_file
from cutline.v3.render import generate_motion_fixture, offline_handlers
from cutline.v3.registry import offline_profiles
from cutline.v3.timing_revisions import TimingError, TimingService
from cutline.v3.worker import Worker
from cutline.worker_supervisor import Supervisor
from tools.v3_measured_timing_fixture import corpus, decisions, floor_manifest, two_voices_manifest
from test_v3_costing import quote, reserve


ENVIRONMENT = {"CUTLINE_V3_OFFLINE": "1", "CUTLINE_ENABLE_LIVE": "0"}


@unittest.skipUnless(all(shutil.which(t) for t in ("ffmpeg", "ffprobe", "prlimit")), "Actual local media tools required")
class MeasuredTimingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.evidence_root = os.environ.get("CUTLINE_TIMING_TEST_EVIDENCE_DIR")
        cls.template = tempfile.TemporaryDirectory()
        directory = Path(cls.template.name)
        cases, cls.edits = corpus()
        cls.corpus = cases
        cls.records = {}
        with patch.dict(os.environ, {**ENVIRONMENT, "PATH": os.environ.get("PATH", os.defpath)}, clear=True), \
                patch("socket.socket", side_effect=AssertionError("Offline timing fixtures cannot use network")):
            legacy = Store(directory / "studio")
            studio = Studio(legacy, "timing-fixture")
            api = api_for(studio, None, "default", legacy)
            assets = AssetStore(api.store)
            shot = copy.deepcopy(next(c for c in cases["cases"] if c["id"] == "suspense_door_30")["candidate"]["manifest"]["shots"][0])
            motion = directory / "original-motion.mp4"
            metadata = generate_motion_fixture(shot, motion)
            source = assets.ingest(motion, asset_id="original_calibration_motion", kind="video", metadata=metadata,
                                   provenance="synthetic_offline")
            # Reusing this deliberately declared local calibration take reduces
            # test CPU. It does not assert that the corpus scenes were depicted.
            candidates = [(c["id"], c["candidate"]["manifest"]) for c in cases["cases"] if c["id"] in cls.edits["cases"]]
            candidates.append(("floor_45_natural_54", floor_manifest()))
            candidates.append(("two_voices_long_take", two_voices_manifest()))
            for name, manifest in candidates:
                plan = api.preview({"api_version": API_VERSION, "mode": "offline", "manifest": manifest,
                                    "asset_bindings": {s["id"]: source.revision_id for s in manifest["shots"]}})
                admitted = api.admit({"api_version": API_VERSION, "plan_id": plan["plan_id"],
                                     "request_id": "original-" + name, "confirmed_offline": True})
                run_id = admitted["id"]
                Worker(api.store, handlers=offline_handlers()).run_until_idle(run_id)
                run = api.store.get_run(run_id)
                if run["state"] != "hold" or "SPEECH_TIMING_HOLD" not in run["public_error"]:
                    raise AssertionError((name, run))
                cls.records[name] = {"id": run_id, "manifest": copy.deepcopy(manifest), "digest": plan["digest"]}

    @classmethod
    def tearDownClass(cls):
        cls.template.cleanup()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        environment = patch.dict(os.environ, {**ENVIRONMENT, "PATH": os.environ.get("PATH", os.defpath)}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        network = patch("socket.socket", side_effect=AssertionError("Timing tests cannot use network"))
        network.start()
        self.addCleanup(network.stop)
        target = Path(self.temporary.name) / "studio"
        shutil.copytree(Path(self.template.name) / "studio", target)
        self.legacy = Store(target, require_existing=True)
        self.studio = Studio(self.legacy, "timing-fixture")
        self.api = api_for(self.studio, None, "default", self.legacy)
        self.store, self.assets = self.api.store, self.api.assets
        self.service = TimingService(self.store, admission=self.api.admission)
        self.auth = "Basic " + base64.b64encode(b"owner:timing-fixture").decode()
        self.case = "science_prism_30"
        self.record = self.records[self.case]

    def request(self, name=None, *, request_id="explicit-revision"):
        name = name or self.case
        record = self.records[name]
        if name == "floor_45_natural_54":
            measured = self.service.inputs(record["id"])
            speech = next(a for a in measured["audio"] if a["kind"] == "narration")
            # Four explicit authored cut positions stay fixed. Only the final
            # observation is chosen to end after whole speech + retained silence.
            lengths = [270, 360, 270, 360, speech["window_frames"] + 180 - 1260]
            reason = "Keep the first four authored cuts at 9, 21, 30 and 42 seconds; retain the final moving observation through the complete original utterance and its declared six-second quiet ending."
        elif name == "two_voices_long_take":
            measured = self.service.inputs(record["id"])
            end = sum(a["window_frames"] if a["kind"] == "narration" else a["duration_frames"] for a in measured["audio"])
            lengths = [450, end - 450]
            reason = "Retain the full fifteen-second opening take containing both measured voice passages and internal quiet gap; end the second moving observation after the original explicitly declared quiet ending."
        else:
            edit = self.edits["cases"][name]
            lengths, reason = edit["video_frames"], edit["reason"]
        return decisions(record["manifest"], record["digest"], lengths, request_id=request_id, reason=reason)

    def preview(self, name=None, data=None):
        name = name or self.case
        return self.service.preview(self.records[name]["id"], data or self.request(name))

    def call(self, path, *, data=None, headers=None, auth=True, cookie=""):
        parsed = urlsplit(path)
        raw = json.dumps(data or {}).encode()
        env = {"PATH_INFO": parsed.path, "QUERY_STRING": parsed.query,
            "REQUEST_METHOD": "GET" if data is None else "POST", "HTTP_AUTHORIZATION": self.auth if auth else "",
            "HTTP_COOKIE": cookie, "HTTP_HOST": "localhost", "wsgi.url_scheme": "http",
            "HTTP_X_CUTLINE_INTENT": "studio", "HTTP_X_CUTLINE_WORKSPACE": "default",
            "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(raw)), "wsgi.input": BytesIO(raw)}
        env.update(headers or {})
        meta = []
        body = b"".join(self.studio(env, lambda status, fields: meta.extend([int(status.split()[0]), dict(fields)])))
        return meta[0], meta[1], json.loads(body) if meta[1]["Content-Type"] == "application/json" else body

    def snapshot(self, run_id):
        with self.store.tx(False) as cx:
            return {table: [dict(r) for r in cx.execute(sql, (run_id,))] for table, sql in (
                ("run", "SELECT * FROM v3_runs WHERE id=?"),
                ("nodes", "SELECT * FROM v3_nodes WHERE run_id=? ORDER BY ordinal"),
                ("attempts", "SELECT * FROM v3_attempts WHERE run_id=? ORDER BY rowid"),
                ("revision", "SELECT * FROM v3_execution_revisions WHERE id=(SELECT revision_id FROM v3_runs WHERE id=?)"))}

    def error(self, code, fn, *args, **kwargs):
        with self.assertRaises(TimingError) as raised:
            fn(*args, **kwargs)
        self.assertEqual(raised.exception.code, code)
        return raised.exception

    def test_all_ten_original_speech_holds_need_and_retain_explicit_measured_revisions(self):
        corpus_path = Path("tests/fixtures/v3_director/corpus.json")
        self.assertEqual(hashlib.sha256(corpus_path.read_bytes()).hexdigest(), self.edits["corpus_sha256"])
        for name, edit in self.edits["cases"].items():
            with self.subTest(case=name):
                record = self.records[name]
                before = self.snapshot(record["id"])
                proposal = self.preview(name)
                self.assertTrue(proposal["current_binding"])
                self.assertEqual(proposal["speech_measurements"]["audio_voice"]["sample_count"], edit["speech_samples"])
                self.assertEqual(proposal["timeline"]["duration_frames"], sum(edit["video_frames"]))
                self.assertEqual(proposal["execution"]["manifest"]["duration_policy"], record["manifest"]["duration_policy"])
                self.assertEqual(proposal["execution"]["manifest"]["shots"], record["manifest"]["shots"])
                self.assertFalse(proposal["provider_dispatch_authorized"])
                self.assertFalse(proposal["cost"]["is_paid_quote"])
                self.assertEqual(self.snapshot(record["id"]), before)
                for node in proposal["execution"]["nodes"]:
                    if node["kind"] in ("video", "audio"):
                        self.assertEqual(node["request"]["source_revision_id"], proposal["sources"][node["asset_id"]]["revision_id"])
                self.assertNotIn(str(self.legacy.root), canonical(proposal))
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_timing_plans").fetchone()[0], 10)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)

    def test_rounding_preserves_exact_samples_and_caption_offsets_across_three_cuts(self):
        proposal = self.preview()
        timeline = proposal["timeline"]
        speech = timeline["audio"][0]
        self.assertEqual((speech["sample_count"], speech["sample_rate"], speech["duration_frames"]), (274960, 16000, 516))
        self.assertEqual(proposal["speech_measurements"]["audio_voice"]["rounding_num"], 3)
        self.assertEqual(proposal["speech_measurements"]["audio_voice"]["rounding_den"], 200)
        self.assertEqual(sum(0 < e["start_frame"] < 516 for e in timeline["video"]), 3)
        self.assertEqual(timeline["audio"][-1]["duration_frames"], 180)
        self.assertEqual(timeline["caption_precision"], "utterance_window")
        self.assertTrue(all(c["end_ms"] <= math.ceil(274960 * 1000 / 16000) for c in timeline["captions"]))
        self.assertEqual(proposal["invalidation"]["derived_nodes"], ["compile:timeline", "render:video", "render:captions", "verify:export"])
        self.assertFalse(proposal["invalidation"]["prior_reviews_apply_to_new_export"])

    def test_delayed_two_utterances_over_a_long_take_keep_internal_silence_and_absolute_captions(self):
        proposal = self.preview("two_voices_long_take")
        timeline = proposal["timeline"]
        audio = timeline["audio"]
        self.assertEqual([e["kind"] for e in audio], ["silence", "narration", "silence", "narration", "silence"])
        self.assertEqual([e["duration_frames"] for e in audio if e["kind"] == "silence"], [60, 30, 330])
        self.assertEqual(audio[1]["start_frame"], 60)
        self.assertEqual(audio[3]["start_frame"], 60 + audio[1]["duration_frames"] + 30)
        self.assertLess(audio[3]["start_frame"] + audio[3]["duration_frames"], timeline["video"][0]["duration_frames"])
        for entry in (audio[1], audio[3]):
            original = self.assets.get(entry["asset_revision_id"])
            self.assertEqual(entry["sample_count"], original.metadata["sample_count"])
            cue = next(c for c in timeline["captions"] if c["asset_id"] == entry["asset_id"])
            self.assertEqual(cue["start_ms"], entry["start_frame"] * 1000 // 30)
            self.assertLessEqual(cue["end_ms"], math.ceil((entry["start_frame"] / 30 + entry["sample_count"] / entry["sample_rate"]) * 1000))
        self.assertEqual(timeline["caption_status"], "measured_utterance_windows")

    def test_exact_proposal_replay_restart_and_changed_decisions_do_not_rewrite_history(self):
        request = self.request()
        original = self.preview(data=request)
        replay = TimingService(self.store, admission=self.api.admission).preview(self.record["id"], request)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["plan_id"], original["plan_id"])
        self.assertEqual(replay["proposal_digest"], original["proposal_digest"])
        changed = copy.deepcopy(request)
        changed["reason"] = "A different editorial decision under the same identifier."
        with patch("cutline.v3.timing_revisions.probe_audio", side_effect=AssertionError("Changed replay must fail before measurement")):
            self.error("TIMING_REPLAY_CONFLICT", self.service.preview, self.record["id"], changed)
        self.assertEqual(len(self.service.history(self.record["id"])["plans"]), 1)

    def test_explicit_new_proposal_preserves_prior_proposal_and_original_source_provenance(self):
        first = self.preview()
        changed = self.request(request_id="different-edit")
        changed["video"][0]["duration_frames"] += 1
        changed["video"][1]["duration_frames"] -= 1
        second = self.preview(data=changed)
        self.assertNotEqual(first["proposal_digest"], second["proposal_digest"])
        self.assertNotEqual(first["execution"]["digest"], second["execution"]["digest"])
        self.assertEqual(first["sources"], second["sources"])
        for source in second["sources"].values():
            self.assertEqual(source["provenance"], self.assets.get(source["revision_id"]).provenance)
        self.assertEqual(len(self.service.history(self.record["id"])["plans"]), 2)

    def test_original_quote_credential_receipt_and_reserved_exposure_are_unchanged(self):
        ledger = BudgetLedger(self.legacy, "owner/default")
        value = replace(quote(run=self.record["id"], amount=1_000_000),
                        revision_id=self.store.load_revision(self.record["id"]).revision_id,
                        request_digest=self.record["digest"])
        reserve(ledger, value, attempt="original-fixture-operation")
        self.assertTrue(ledger.mark_dispatching("original-fixture-operation"))
        ledger.record_outcome("original-fixture-operation", state="accepted", receipt_ref="fixture-original-receipt")
        def financial_history():
            with self.store.tx(False) as cx:
                return {table: [dict(r) for r in cx.execute("SELECT * FROM " + table + " ORDER BY rowid")]
                        for table in ("v3_spend_reservations", "v3_spend_events")}
        before = financial_history()
        proposal = self.preview()
        endpoint = "/api/v3/timing-plans/" + proposal["plan_id"] + "/cost-projection"
        self.assertEqual(self.call(endpoint, auth=False)[0], 401)
        self.assertEqual(self.call(endpoint, headers={"HTTP_X_CUTLINE_REVIEW_SCOPE": "other/default"})[0], 409)
        self.assertEqual(self.call(endpoint, headers={"HTTP_X_CUTLINE_WORKSPACE": "other"})[0], 409)
        status, _, quoted = self.call(endpoint)
        self.assertEqual(status, 200, quoted)
        self.assertEqual(quoted["parent_run_id"], self.record["id"])
        self.assertEqual(quoted["proposal_digest"], proposal["proposal_digest"])
        self.assertEqual(quoted["reused_sources"], len(proposal["sources"]))
        self.assertEqual(quoted["incremental_provider_cents"], 0)
        self.assertEqual(quoted["new_provider_requests"], 0)
        self.assertEqual(quoted["exposure_scope"], "selected_parent_run_only")
        self.assertEqual(quoted["parent_exposure"], {"settled_cents": 0, "unresolved_cents": 100,
                                                     "historical_authorizations_cents": 100})
        self.assertFalse(quoted["is_paid_quote"])
        self.assertFalse(quoted["provider_dispatch_authorized"])
        self.assertNotIn("fixture-original-receipt", json.dumps(quoted))
        self.assertEqual(self.call(endpoint, data={"api_version": API_VERSION, "authorize": True})[0], 404)
        self.assertEqual(financial_history(), before)
        admitted = self.service.admit(proposal["plan_id"], {"request_id": "local-edit-with-retained-obligation", "confirmed_offline": True})
        self.assertFalse(admitted["provider_dispatch_authorized"])
        self.assertEqual(financial_history(), before)
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT sum(ceiling) FROM all_exposure").fetchone()[0], 100)
        self.assertEqual(proposal["cost"]["provider_calls"], 0)
        self.assertFalse(proposal["cost"]["is_paid_quote"])

    def test_edit_projection_rechecks_bytes_after_timing_validation(self):
        proposal = self.preview()
        endpoint = "/api/v3/timing-plans/" + proposal["plan_id"] + "/cost-projection"
        source = next(s for s in proposal["sources"].values() if s["kind"] == "audio")
        path = self.assets.path(self.assets.get(source["revision_id"]))
        get = TimingService.get

        def replace_after_probe(service, plan_id):
            result = get(service, plan_id)
            self.assertTrue(result["current_binding"])
            raw = path.read_bytes()
            path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
            return result

        with patch.object(TimingService, "get", replace_after_probe):
            status, _, message = self.call(endpoint)
        self.assertEqual((status, message["code"]), (409, "COST_BINDING_HELD"))
        self.assertNotIn("incremental_provider_cents", message)

    def test_edit_projection_refuses_noncurrent_inventory_and_cross_workspace_replay(self):
        proposal = self.preview()
        endpoint = "/api/v3/timing-plans/" + proposal["plan_id"] + "/cost-projection"
        other = self.studio.workspaces.create("Different workspace")
        cookie = self.studio.workspaces.cookie(other).split(";", 1)[0]
        def timing_objects():
            with self.studio.workspaces.store(other).tx(False) as cx:
                return list(cx.execute("SELECT name FROM sqlite_master WHERE name GLOB 'v3_timing_*'"))
        self.assertEqual(timing_objects(), [])
        self.assertEqual(self.call(endpoint, cookie=cookie, headers={"HTTP_X_CUTLINE_WORKSPACE": other})[0], 404)
        self.assertEqual(timing_objects(), [])
        source = next(iter(proposal["sources"].values()))
        path = self.assets.path(self.assets.get(source["revision_id"]))
        path.write_bytes(b"unavailable calibration source")
        status, _, message = self.call(endpoint)
        self.assertEqual((status, message["code"]), (409, "COST_BINDING_HELD"))
        self.assertNotIn("incremental_provider_cents", message)

    def test_uncovered_motion_bounds_and_public_measurement_forgery_are_refused(self):
        invalid = self.request()
        invalid["video"][0]["duration_frames"] += 1
        failure = self.error("TIMING_COVERAGE_MISMATCH", self.service.preview, self.record["id"], invalid)
        self.assertEqual(failure.details[0]["difference_frames"], 1)
        invalid = self.request()
        invalid["video"][0]["source_in_frame"] = 180
        self.error("TIMING_PLAN_INVALID", self.service.preview, self.record["id"], invalid)
        for field in ("scope", "measured_duration_frames", "audio", "source_revisions", "minimum_frames", "word_alignment", "provider_dispatch_authorized"):
            invalid = self.request()
            invalid[field] = True
            self.error("TIMING_FIELDS", self.service.preview, self.record["id"], invalid)
        for value in (True, -1, 0, 1.5, 1801):
            invalid = self.request()
            invalid["video"][0]["duration_frames"] = value
            self.error("TIMING_PLACEMENT", self.service.preview, self.record["id"], invalid)
        invalid = self.request()
        invalid["video"][0]["transition"] = {"overlap_frames": 15}
        self.error("TIMING_FIELDS", self.service.preview, self.record["id"], invalid)
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_timing_plans").fetchone()[0], 0)

    def test_parent_and_source_holds_never_become_another_purchase(self):
        request = self.request()
        request["parent_execution_digest"] = "0" * 64
        self.error("TIMING_PARENT_CHANGED", self.service.preview, self.record["id"], request)
        proposal = self.preview()
        self.store.cancel(self.record["id"])
        retained = self.service.get(proposal["plan_id"])
        self.assertFalse(retained["current_binding"])
        self.assertEqual(retained["hold_reason"], "TIMING_PARENT_HOLD")
        self.assertEqual(retained["proposal_digest"], proposal["proposal_digest"])
        self.error("TIMING_PARENT_HOLD", self.service.admit, proposal["plan_id"], {"request_id": "cancelled-child", "confirmed_offline": True})
        self.assertIsNone(self.store.lookup_request("cancelled-child"))

    def test_changed_original_bytes_hold_without_recalculating_a_new_proposal(self):
        proposal = self.preview()
        audio = self.assets.get(proposal["sources"]["audio_voice"]["revision_id"])
        path = self.assets.path(audio, verify=True)
        with path.open("r+b") as output:
            output.seek(-1, 2)
            old = output.read(1)
            output.seek(-1, 2)
            output.write(bytes([old[0] ^ 1]))
        retained = self.service.get(proposal["plan_id"])
        self.assertFalse(retained["current_binding"])
        self.assertEqual(retained["proposal_digest"], proposal["proposal_digest"])
        self.error("TIMING_SOURCE_UNAVAILABLE", self.service.admit, proposal["plan_id"], {"request_id": "changed-source", "confirmed_offline": True})
        self.assertIsNone(self.store.lookup_request("changed-source"))

    def test_cancellation_between_measurement_and_admission_is_checked_inside_transaction(self):
        proposal = self.preview()
        @contextmanager
        def admission(*args, **kwargs):
            with self.api.admission(*args, **kwargs) as ticket:
                self.store.cancel(self.record["id"])
                yield ticket
        service = TimingService(self.store, admission=admission)
        self.error("TIMING_PARENT_HOLD", service.admit, proposal["plan_id"], {"request_id": "cancel-race", "confirmed_offline": True})
        self.assertIsNone(self.store.lookup_request("cancel-race"))
        self.assertEqual(self.store.get_run(self.record["id"])["state"], "cancelled")

    def test_actual_api_auth_scope_intent_release_and_exact_lost_ack_recovery(self):
        path = "/api/v3/runs/" + self.record["id"]
        self.assertEqual(self.call(path + "/timing-inputs", auth=False)[0], 401)
        request = {"api_version": API_VERSION, **self.request()}
        self.assertEqual(self.call(path + "/timing-plans", data=request, headers={"HTTP_X_CUTLINE_WORKSPACE": "foreign"})[0], 409)
        self.assertEqual(self.call(path + "/timing-plans", data=request, headers={"HTTP_X_CUTLINE_INTENT": ""})[0], 403)
        self.assertEqual(self.call(path + "/timing-plans", data=request, headers={"HTTP_ORIGIN": "https://invalid.example"})[0], 403)
        lock_path = Path(self.temporary.name) / "release.lock"
        lock_path.touch()
        self.studio.release_lock = str(lock_path)
        with lock_path.open("r") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.call(path + "/timing-plans", data=request)[0], 503)
        status, _, plan = self.call(path + "/timing-plans", data=request)
        self.assertEqual(status, 201, plan)
        endpoint = "/api/v3/timing-plans/" + plan["plan_id"] + "/admit"
        admission = {"api_version": API_VERSION, "request_id": "lost-ack-timing", "confirmed_offline": True}
        with patch.object(Ticket, "confirm", side_effect=OSError("Lost local admission acknowledgement")):
            self.assertEqual(self.call(endpoint, data=admission)[0], 503)
        status, _, replay = self.call(endpoint, data=admission)
        self.assertEqual(status, 200, replay)
        self.assertTrue(replay["replayed"])
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_runs WHERE request_id='lost-ack-timing'").fetchone()[0], 1)
            self.assertEqual(cx.execute("SELECT count(*) FROM budget_records").fetchone()[0], 0)
        other = self.studio.workspaces.create("Another editorial workspace")
        cookie = self.studio.workspaces.cookie(other).split(";", 1)[0]
        self.assertEqual(self.call("/api/v3/timing-plans/" + plan["plan_id"], cookie=cookie,
                                   headers={"HTTP_X_CUTLINE_WORKSPACE": other})[0], 404)

    def test_capability_version_change_holds_the_saved_decision_instead_of_recompiling_it(self):
        proposal = self.preview()
        profile = offline_profiles()["fixture-video"]
        with patch("cutline.v3.timing_revisions.offline_profiles", return_value={"fixture-video": replace(profile, revision="future-offline-profile")}):
            current = self.service.get(proposal["plan_id"])
            self.assertFalse(current["current_binding"])
            self.assertEqual(current["hold_reason"], "TIMING_HISTORY_HOLD")
            self.error("TIMING_HISTORY_HOLD", self.service.admit, proposal["plan_id"],
                       {"request_id": "unsupported-compiler-context", "confirmed_offline": True})
        self.assertEqual(self.service.get(proposal["plan_id"])["proposal_digest"], proposal["proposal_digest"])

    def test_new_history_tables_reject_replace_primary_unique_and_rowid_collisions(self):
        self.preview()
        with self.store.tx() as cx:
            for table in ("v3_timing_schema", "v3_timing_plans"):
                original = dict(cx.execute("SELECT rowid AS physical_rowid,* FROM " + table).fetchone())
                rowid = original.pop("physical_rowid")
                variants = [dict(original)]
                if table == "v3_timing_plans":
                    variants.extend([dict(original, id="new-id"), dict(original, id="new-rowid", request_id="new-request", rowid=rowid)])
                for command in ("REPLACE", "INSERT OR REPLACE"):
                    for row in variants:
                        with self.subTest(table=table, command=command, keys=list(row)), self.assertRaises(sqlite3.IntegrityError):
                            cx.execute(command + " INTO " + table + " (" + ",".join(row) + ") VALUES (" + ",".join("?" for _ in row) + ")", tuple(row.values()))
                self.assertEqual(cx.execute("SELECT count(*) FROM " + table).fetchone()[0], 1)
        with self.store.tx() as cx:
            cx.execute("DROP TRIGGER v3_timing_plans_no_replace")
        self.error("TIMING_SCHEMA_HOLD", TimingService, self.store)

    def test_unknown_attached_schema_object_is_held_without_rewriting_saved_proposals(self):
        proposal = self.preview()
        with self.store.tx() as cx:
            cx.execute("CREATE INDEX unexpected_timing_index ON v3_timing_plans(created)")
        self.error("TIMING_SCHEMA_HOLD", TimingService, self.store)
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT document_sha256 FROM v3_timing_plans WHERE id=?", (proposal["plan_id"],)).fetchone()[0], proposal["proposal_digest"])
            self.assertIsNotNone(cx.execute("SELECT 1 FROM sqlite_master WHERE name='unexpected_timing_index'").fetchone())

    def test_real_worker_exports_below_and_above_four_shots_and_floor_exceedance(self):
        for name in ("suspense_door_30", "recurring_glass_30", "floor_45_natural_54"):
            with self.subTest(case=name):
                record = self.records[name]
                before = self.snapshot(record["id"])
                route = "/api/v3/runs/" + record["id"] + "/timing-plans"
                decisions_body = {"api_version": API_VERSION, **self.request(name)}
                caption_boundary = name == "suspense_door_30"
                if caption_boundary:
                    # Timing may rederive a sidecar; it doesn't grant direct
                    # permission to overwrite a caption cue or transcript.
                    history = self.service.history(record["id"])
                    finance = self._timing_finance_snapshot()
                    refused = {**decisions_body, "captions": [{"text": "Unsupported text edit."}]}
                    status, _, error = self.call(route, data=refused)
                    self.assertEqual((status, error["code"]), (400, "REQUEST_FIELDS"))
                    self.assertEqual(self.service.history(record["id"]), history)
                    self.assertEqual(self.snapshot(record["id"]), before)
                    self.assertEqual(self._timing_finance_snapshot(), finance)
                status, _, proposal = self.call(route, data=decisions_body)
                self.assertEqual(status, 201, proposal)
                status, _, admitted = self.call("/api/v3/timing-plans/" + proposal["plan_id"] + "/admit",
                    data={"api_version": API_VERSION, "request_id": "render-" + name, "confirmed_offline": True})
                self.assertEqual(status, 201, admitted)
                def factory(member, workspace, legacy):
                    worker = WorkspaceWorker(self.studio, member, workspace, legacy)
                    worker.v3.handlers.update(video=lambda *_: self.fail("Reused motion was generated again"),
                                              audio=lambda *_: self.fail("Original speech was synthesized again"))
                    return worker
                class StopAfterIdle:
                    stopped = False
                    checks = 0
                    def is_set(self):
                        self.checks += 1
                        return self.stopped or self.checks > 200
                    def wait(self, _seconds):
                        self.stopped = True
                supervisor = Supervisor(self.studio, engine_factory=factory)
                supervisor.serve(StopAfterIdle())
                self.assertIsNone(supervisor.fatal_reason)
                status, _, run = self.call("/api/v3/runs/" + admitted["id"])
                self.assertEqual((status, run["state"]), (200, "review"), run)
                self.assertEqual(len(run["storyboard"]), {"suspense_door_30": 2, "recurring_glass_30": 7, "floor_45_natural_54": 5}[name])
                self.assertEqual(self.snapshot(record["id"]), before)
                timeline = proposal["timeline"]
                timeline_asset = self.assets.get(self.store.artifact_for_run(admitted["id"], "_timeline"))
                saved = json.loads(self.assets.path(timeline_asset, verify=True).read_text())
                self.assertEqual(saved, timeline)
                export = self.assets.get(self.store.artifact_for_run(admitted["id"], "_render"))
                path = self.assets.path(export, verify=True)
                measured = probe_video(path)
                self.assertEqual(measured["frame_count"], timeline["duration_frames"])
                if caption_boundary:
                    self.assertEqual(proposal["cost"]["provider_calls"], 0)
                    self.assertFalse(proposal["cost"]["is_paid_quote"])
                    self.assertEqual(self._timing_finance_snapshot(), finance)
                    exports = {item["label"]: item for item in run["exports"]}
                    self.assertEqual(set(exports), {"Clean video", "Captions", "Technical evidence"})
                    self.assertEqual(exports["Clean video"]["revision_id"], export.revision_id)
                    caption = exports["Captions"]
                    status, headers, vtt = self.call(caption["url"])
                    self.assertEqual(status, 200)
                    self.assertEqual(headers["Cache-Control"], "private, no-store")
                    self.assertTrue(vtt.startswith(b"WEBVTT"))
                    caption_asset = self.assets.get(self.store.artifact_for_run(admitted["id"], "_captions"))
                    self.assertEqual(caption["revision_id"], caption_asset.revision_id)
                    self.assertEqual(headers["ETag"], '"' + caption_asset.sha256 + '"')
                    self.assertEqual(hashlib.sha256(vtt).hexdigest(), caption_asset.sha256)
                    self.assertEqual(self.call(caption["url"], auth=False)[0], 401)
                    self.assertEqual(self.call(caption["url"], headers={"HTTP_X_CUTLINE_WORKSPACE": "other"})[0], 409)
                    other_run_url = f"/api/v3/runs/{record['id']}/exports/{caption_asset.revision_id}"
                    self.assertEqual(self.call(other_run_url)[0], 404)
                    proof = exports["Technical evidence"]
                    self.assertEqual(proof["revision_id"], self.store.artifact_for_run(admitted["id"], "_verification"))
                    status, proof_headers, raw_report = self.call(proof["url"])
                    self.assertEqual(status, 200)
                    proof_asset = self.assets.get(proof["revision_id"])
                    self.assertEqual(proof_headers["ETag"], '"' + proof_asset.sha256 + '"')
                    self.assertEqual(hashlib.sha256(raw_report).hexdigest(), proof_asset.sha256)
                    report = json.loads(raw_report)
                    self.assertEqual((report["technical_status"], report["creative_status"]), ("pass", "not_reviewed"))
                    self.assertEqual(report["artifact_sha256"], export.sha256)
                    self.assertEqual(report["timeline_digest"], digest_json(saved))
                    self.assertEqual(report["source_revisions"], saved["source_revisions"])
                    self.assertEqual(report["captions"]["cue_count"], len(saved["captions"]))
                    self.assertFalse(report["captions"]["word_alignment"])
                for logical, original in proposal["sources"].items():
                    self.assertEqual(self.store.artifact_for_run(admitted["id"], logical), original["revision_id"])
                    self.assertEqual(self.assets.get(original["revision_id"]).sha256, original["sha256"])
                if name == "floor_45_natural_54":
                    self.assertGreater(timeline["duration_frames"], 1350)
                    self.assertTrue(52 * 30 <= timeline["duration_frames"] <= 56 * 30, timeline["duration_frames"])
                    self.assertLessEqual(timeline["duration_frames"], 1800)
                    self.assertEqual(proposal["execution"]["manifest"]["duration_policy"], {"minimum_frames": 1350, "target_frames": 1350, "maximum_frames": 1800})
                    self.assert_original_rate_and_moving_coverage(path, proposal)
                self.assertFalse(run["provider_dispatch_authorized"])
                self.assertFalse(run["production_qualified"])
                if self.evidence_root:
                    self.retain_evidence(name, record, proposal, run)

    def _timing_finance_snapshot(self):
        with self.store.tx(False) as cx:
            names = {row[0] for row in cx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            # If a ledger is installed unexpectedly, the changed schema also
            # makes the snapshot differ instead of treating absence as empty.
            return {name: [tuple(row) for row in cx.execute("SELECT * FROM " + name + " ORDER BY rowid")]
                    for name in ("budget_records", "v3_spend_reservations", "v3_spend_holds", "v3_spend_events")
                    if name in names}

    def retain_evidence(self, name, original, proposal, run):
        directory = Path(self.evidence_root) / name
        directory.mkdir(parents=True, exist_ok=False)
        def save(filename, value):
            (directory / filename).write_text(json.dumps(value, indent=2) + "\n")
        save("original-draft.json", original["manifest"])
        save("original-held-run.json", self.store.get_run(original["id"]))
        save("timing-proposal.json", proposal)
        save("revised-run.json", run)
        files = {}
        for logical, filename in (("_render", "export.mp4"), ("_timeline", "timeline.json"),
                                  ("_captions", "captions.vtt"), ("_verification", "verification.json")):
            asset = self.assets.get(self.store.artifact_for_run(run["id"], logical))
            shutil.copyfile(self.assets.path(asset, verify=True), directory / filename)
            files[filename] = {"sha256": asset.sha256, "revision_id": asset.revision_id, "size_bytes": asset.size_bytes}
        for logical, source in proposal["sources"].items():
            if source["kind"] != "audio":
                continue
            asset = self.assets.get(source["revision_id"])
            filename = "original-" + logical + ".wav"
            shutil.copyfile(self.assets.path(asset, verify=True), directory / filename)
            files[filename] = {"sha256": asset.sha256, "revision_id": asset.revision_id, "size_bytes": asset.size_bytes}
        save("evidence.json", {"schema_version": "cutline.measured-timing-evidence.v1", "case_id": name,
            "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
            "source_tree": subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], text=True).strip(),
            "provenance": "Local calibration motion and offline-flite-slt speech; no AI-provider output or human quality review.",
            "original_duration_frames": original["manifest"]["timeline"]["duration_frames"],
            "duration_policy": original["manifest"]["duration_policy"],
            "measured_duration_frames": proposal["timeline"]["duration_frames"], "fps": 30,
            "shots": len(proposal["timeline"]["video"]), "speech_measurements": proposal["speech_measurements"],
            "files": files, "provider_dispatch_authorized": False, "production_qualified": False,
            "source_regeneration_during_revision": False, "socket_creation_forbidden": True,
            "original_run_preserved": True, "original_rate_pcm_and_export_checked": name == "floor_45_natural_54"})

    def assert_original_rate_and_moving_coverage(self, path, proposal):
        runner = ToolRunner()
        speech = next(e for e in proposal["timeline"]["audio"] if e["kind"] == "narration")
        original = self.assets.path(self.assets.get(speech["asset_revision_id"]), verify=True)
        before = sha256_file(original)
        decoded = Path(self.temporary.name) / "decoded-original-rate.wav"
        runner.run("ffmpeg", ["-nostdin", "-v", "error", "-n", "-i", str(path), "-map", "0:a:0", "-vn",
            "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(decoded)], cwd=decoded.parent, timeout=60)
        with wave.open(str(original), "rb") as source:
            first = array("h", source.readframes(source.getnframes()))
        with wave.open(str(decoded), "rb") as source:
            second = array("h", source.readframes(source.getnframes()))
        self.assertEqual(len(first), speech["sample_count"])
        # AAC is lossy: correlate the beginning/end of the measured take instead
        # of claiming byte equality or asserting that a human heard every word.
        for start in (0, max(0, len(first) - 16000)):
            a = first[start:start + 16000:8]
            b = second[start:start + 16000:8]
            dot = sum(x*y for x, y in zip(a, b))
            norm = math.sqrt(sum(x*x for x in a) * sum(y*y for y in b))
            self.assertGreater(dot / norm, 0.8)
        self.assertEqual(sha256_file(original), before)
        frames = runner.run("ffmpeg", ["-nostdin", "-v", "error", "-i", str(path), "-map", "0:v:0", "-an",
            "-vf", "fps=5,scale=16:16,format=gray", "-f", "rawvideo", "-"], cwd=path.parent, timeout=60)
        chunks = [frames[i:i+256] for i in range(0, len(frames), 256)]
        self.assertTrue(all(a != b for a, b in zip(chunks, chunks[1:])), "The moving calibration export has a repeated sampled interval")


if __name__ == "__main__":
    unittest.main()
