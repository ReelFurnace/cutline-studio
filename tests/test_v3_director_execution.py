"""Source-bound local admission, actual WSGI guards and atomic lineage.

All requests, source material and media are isolated software fixtures. Network
creation is denied; no source truth, generated scene quality or live authority is
asserted. Only ordinary disposable application transactions are exercised.
"""
import base64
from contextlib import contextmanager
import copy
import fcntl
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from cutline.admission import Ticket, ConfirmedNonAdmission
from cutline.db import Conflict
from cutline.db import Store
from cutline.server import Studio
from cutline.v3 import director_journal as journal_module
from cutline.v3.api import API_VERSION
from cutline.v3.director_execution import DirectorExecution, LineageError, _expected_schema, _schema_objects
from cutline.v3.director_journal import DirectorJournal, OfflineImportedResponses
from cutline.v3.execution import ExecutionRevision, TrustedScope, canonical, digest_json
from cutline.v3.integration import api_for
from cutline.v3.media_probe import ToolRunner, probe_video, sha256_file
from cutline.v3.render import offline_handlers
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from tools.v3_measured_timing_fixture import corpus, decisions
import test_v3_director_journal as fixtures


ENVIRONMENT = {"PATH": os.environ.get("PATH", os.defpath), "CUTLINE_V3_OFFLINE": "1",
               "CUTLINE_V3_DIRECTOR_JOURNAL": "1", "CUTLINE_V3_REVIEW_UI": "1", "CUTLINE_ENABLE_LIVE": "0"}


class BridgeFixture:
    context = fixtures.DirectorJournalTests.context
    payload = fixtures.DirectorJournalTests.payload
    job = fixtures.DirectorJournalTests.job
    counts = fixtures.DirectorJournalTests.counts

    def setup_bridge(self):
        self.api = api_for(self.studio, None, "default", self.legacy)
        self.bridge = DirectorExecution(self.api.store, admission=self.api.admission)

    def call(self, path, *, method="GET", body=None, headers=None, authenticated=True):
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
        body = b"".join(self.studio(e, lambda status, fields: meta.extend([int(status.split()[0]), dict(fields)])))
        return {"status": meta[0], "headers": meta[1], "body": body.decode(errors="replace")}

    def post(self, path, data):
        result = self.call(path, method="POST", body={"api_version": API_VERSION, **data})
        self.assertIn(result["status"], (200, 201), result)
        return json.loads(result["body"])

    def assertion(self, code, fn, *args, **kwargs):
        with self.assertRaises(LineageError) as caught:
            fn(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn(str(self.legacy.root), caught.exception.message)

    def ready(self, **kwargs):
        job_id = self.job(**kwargs)
        self.assertEqual(self.service.execute(job_id)["state"], "valid_draft")
        return job_id

    @staticmethod
    def confirmation(request="preview-decision"):
        return {"request_id": request, "confirmed_offline": True}

    def prepare(self, job_id=None, request="preview-decision"):
        return self.bridge.prepare(job_id or self.ready(), self.confirmation(request))

    def admit(self, plan=None, request="preview-admission"):
        return self.bridge.admit((plan or self.prepare())["plan_id"], self.confirmation(request))

    def lineage_counts(self):
        with self.store.tx(False) as cx:
            return {table: cx.execute("SELECT count(*) FROM " + table).fetchone()[0] for table in
                    ("v3_plan_lineage_plans", "v3_plan_lineage_admissions", "v3_plan_lineage_edits", "v3_runs", "budget_records")}


class DirectorExecutionTests(BridgeFixture, unittest.TestCase):
    def setUp(self):
        fixtures.DirectorJournalTests.setUp(self)
        self.setup_bridge()

    def test_routed_aggregate_policy_prevents_new_director_decisions_but_replays(self):
        from dataclasses import replace
        from cutline.v3.plan_assessment import ENVELOPE
        job = self.ready()
        prepare = f"/api/v3/director/jobs/{job}/execution-plans"
        first = self.post(prepare, self.confirmation("first-decision"))
        pending = self.post(prepare, self.confirmation("second-decision"))
        def path(plan):
            return "/api/v3/director/execution-plans/" + plan["plan_id"] + "/admit"
        original = self.post(path(first), self.confirmation("already-admitted"))
        previous = self.lineage_counts()
        before = self.legacy.db.read_bytes()
        with (patch("cutline.v3.director_execution.ENVELOPE", replace(ENVELOPE, source_pixel_frames=1)),
              patch.object(self.studio.tenants.admission, "slot", side_effect=AssertionError("no capacity")),
              patch("cutline.v3.costing.BudgetLedger.reserve", side_effect=AssertionError("no reserve")),
              patch("cutline.v3.provider_adapters.OmniAdapter.submit", side_effect=AssertionError("no dispatch")),
              patch("socket.socket", side_effect=AssertionError("no network"))):
            for route in (prepare, path(pending)):
                result = self.call(route, method="POST", body={"api_version":API_VERSION, **self.confirmation("not-admitted")})
                self.assertEqual(result["status"], 422, result)
                body = json.loads(result["body"])
                self.assertEqual((body["code"], body["details"][0]["code"]), ("INVALID_PLAN","PLAN_SOURCE_WORK_LIMIT"))
                self.assertTrue(body["details"][0]["action"])
            review = self.bridge.review(job)
            self.assertFalse(review["can_prepare"])
            self.assertEqual(review["preview_findings"][0]["code"], "PLAN_SOURCE_WORK_LIMIT")
            result = self.post(path(first), self.confirmation("already-admitted"))
            self.assertEqual((result["id"], result["replayed"]), (original["id"], True))
        # A relaxed but changed policy still requires a new decision, not an
        # implicit reinterpretation of a saved review.
        with patch("cutline.v3.director_execution.ENVELOPE", replace(ENVELOPE, narration_utf8_bytes=100000)):
            result = self.call(path(pending), method="POST", body={"api_version":API_VERSION, **self.confirmation("no-rebind")})
            self.assertEqual((result["status"], json.loads(result["body"])["code"]), (409, "LINEAGE_POLICY_CHANGED"))
        self.assertEqual(self.lineage_counts(), previous)
        self.assertEqual(self.legacy.db.read_bytes(), before)

    def test_exact_saved_context_claims_compiler_and_execution_select_the_run(self):
        job_id = self.ready()
        review = self.bridge.review(job_id)
        self.assertEqual(review["review"]["brief"], self.brief)
        self.assertEqual(review["review"]["sources"], self.sources)
        self.assertEqual(review["review"]["manifest"], self.case["candidate"]["manifest"])
        plan = self.prepare(job_id)
        binding = plan["binding"]
        self.assertEqual(binding["claims_sha256"], digest_json(self.case["candidate"]["claims"]))
        self.assertEqual(binding["factual_intent"], "nonfiction")
        self.assertEqual(binding["review"]["response_provenance"], "caller_supplied")
        result = self.admit(plan)
        saved = self.store.load_revision(result["id"])
        self.assertEqual(saved.to_dict(), binding["execution"])
        origin = self.bridge.lineage(result["id"])
        self.assertEqual(origin["source_reviewed"], False)
        self.assertFalse(origin["factual_approval"])
        self.assertFalse(origin["artifact_quality_checked"])
        self.assertEqual(origin["binding"]["source_context_sha256"], binding["source_context_sha256"])
        self.assertEqual(origin["origin"]["root_run_id"], result["id"])
        self.assertEqual(self.lineage_counts()["budget_records"], 0)

    def test_prepare_and_admit_exact_retries_survive_reopen_and_lost_acknowledgement(self):
        job_id = self.ready()
        plan = self.prepare(job_id)
        original = Ticket.confirm
        calls = []
        def lost(ticket, **kwargs):
            original(ticket, **kwargs); calls.append(kwargs)
            raise RuntimeError("Fixture acknowledgement lost after confirmed commit")
        with patch.object(Ticket, "confirm", lost), self.assertRaises(RuntimeError):
            self.admit(plan)
        self.assertEqual(len(calls), 1)
        before = self.lineage_counts()
        self.bridge = DirectorExecution(V3Store(Store(self.legacy.root, require_existing=True), self.store.scope), admission=self.api.admission)
        self.assertEqual(self.prepare(job_id)["plan_id"], plan["plan_id"])
        replay = self.admit(plan)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["id"], calls[0]["run_id"])
        self.assertEqual(before, self.lineage_counts())
        self.assertEqual(before["v3_runs"], 1)
        self.assertEqual(before["v3_plan_lineage_admissions"], 1)

    def test_expiry_and_policy_hold_block_new_admission_but_not_historical_identity(self):
        job_id = self.ready()
        self.bridge.clock = lambda: 1000
        plan = self.prepare(job_id)
        self.bridge.clock = lambda: 1900
        self.assertFalse(self.bridge.plan(plan["plan_id"])["current_binding"])
        self.assertion("LINEAGE_PLAN_EXPIRED", self.admit, plan)
        second = self.prepare(job_id, request="another-decision")
        accepted = self.admit(second)
        changed = copy.deepcopy(journal_module._pins()); changed["policy"] = "future-offline-policy"
        with patch.object(journal_module, "_pins", return_value=changed):
            self.assertFalse(self.bridge.plan(second["plan_id"])["current_binding"])
            self.assertEqual(self.admit(second)["id"], accepted["id"])
            self.assertion("LINEAGE_RESULT_NOT_READY", self.prepare, job_id, "new-after-change")
        self.assertEqual(self.lineage_counts()["v3_runs"], 1)

    def test_rejected_uncertain_and_unsupported_results_cannot_get_a_preview(self):
        cases = [("bad-json", ["not JSON"]), ("unknown-response", [self.raw])]
        for request, responses in cases:
            job_id = self.job(request=request, responses=responses)
            if request == "unknown-response":
                with patch.object(OfflineImportedResponses, "__call__", side_effect=RuntimeError("Fixture lost response")):
                    self.service.execute(job_id)
            else:
                self.service.execute(job_id)
            self.assertFalse(self.bridge.review(job_id)["can_prepare"])
            self.assertion("LINEAGE_RESULT_NOT_READY", self.prepare, job_id, request)
        self.brief["required_video_modes"] = ["reference_to_video"]
        unsupported = self.job(request="unsupported-mode")
        self.service.execute(unsupported)
        self.assertion("LINEAGE_RESULT_NOT_READY", self.prepare, unsupported, "unsupported-decision")
        self.assertEqual(self.lineage_counts()["v3_runs"], 0)

    def test_sibling_context_and_job_never_change_original_selected_binding(self):
        original = self.ready()
        plan = self.prepare(original)
        self.sources = [{**self.sources[0], "text": "Different supplied source revision"}]
        context = self.context("other-source", parent_revision_id=plan["binding"]["source_context_revision_id"])
        sibling = self.ready(context=context, request="other-job")
        self.assertNotEqual(original, sibling)
        self.assertEqual(self.bridge.plan(plan["plan_id"])["binding"], plan["binding"])
        self.assertion("LINEAGE_REQUEST_CONFLICT", self.prepare, sibling)
        admitted = self.admit(plan)
        self.assertEqual(self.bridge.lineage(admitted["id"])["job_id"], original)

    def test_public_confirmation_cannot_supply_manifest_source_scope_or_paid_grants(self):
        job_id = self.ready()
        for key, value in (("manifest", {}), ("scope", {"account_id": "other"}), ("source_reviewed", True),
                           ("source_context_revision_id", "replacement"), ("cost", 0), ("provider_dispatch_authorized", True)):
            with self.subTest(key=key):
                self.assertion("LINEAGE_FIELDS", self.bridge.prepare, job_id, {**self.confirmation(), key: value})
        for value in (False, 1, "true", None):
            self.assertion("LINEAGE_OFFLINE_CONFIRMATION", self.bridge.prepare, job_id, {**self.confirmation(), "confirmed_offline": value})
        self.assertEqual(self.lineage_counts()["v3_runs"], 0)

    def test_one_saved_decision_has_one_admission_and_identifiers_never_rebind(self):
        job_id = self.ready()
        plan = self.prepare(job_id)
        first = self.admit(plan)
        self.assertion("LINEAGE_ALREADY_ADMITTED", self.admit, plan, "second-admission")
        another = self.prepare(job_id, "another-plan")
        self.assertion("LINEAGE_REQUEST_CONFLICT", self.admit, another)
        self.assertEqual(self.admit(plan)["id"], first["id"])
        self.assertEqual(self.lineage_counts()["v3_runs"], 1)

    def test_generic_request_cannot_acquire_lineage_even_with_identical_revision(self):
        plan = self.prepare()
        revision = ExecutionRevision.from_dict(plan["binding"]["execution"])
        generic = self.store.create(revision, request_id="preview-admission")
        self.assertion("LINEAGE_REQUEST_CONFLICT", self.admit, plan)
        self.assertion("LINEAGE_UNAVAILABLE", self.bridge.lineage, generic)
        self.assertEqual(self.lineage_counts()["v3_plan_lineage_admissions"], 0)

    def test_concurrent_generic_create_before_final_transaction_cannot_be_adopted(self):
        plan = self.prepare()
        revision = ExecutionRevision.from_dict(plan["binding"]["execution"])
        actual = self.bridge.admission
        @contextmanager
        def competing(request_id, digest, **kw):
            self.store.create(revision, request_id=request_id)
            with actual(request_id, digest, **kw) as ticket:
                yield ticket
        self.bridge.admission = competing
        self.assertion("LINEAGE_REQUEST_CONFLICT", self.admit, plan)
        self.assertEqual(self.lineage_counts()["v3_runs"], 1)
        self.assertEqual(self.lineage_counts()["v3_plan_lineage_admissions"], 0)

    def test_link_and_graph_rollback_together_and_deferred_foreign_key_is_enforced(self):
        plan = self.prepare()
        with patch.object(V3Store, "_event", side_effect=RuntimeError("Fixture interrupted before final commit")), self.assertRaises(RuntimeError):
            self.admit(plan)
        self.assertEqual(self.lineage_counts()["v3_runs"], 0)
        self.assertEqual(self.lineage_counts()["v3_plan_lineage_admissions"], 0)
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.tx() as cx:
                cx.execute("INSERT INTO v3_plan_lineage_admissions VALUES (?,?,?,?,1)",
                           ("no-corresponding-run", plan["plan_id"], "{}", digest_json({})))
        self.assertEqual(self.lineage_counts()["v3_plan_lineage_admissions"], 0)
        with self.assertRaises(ConfirmedNonAdmission) as outcome:
            self.admit(plan)
        self.assertEqual(outcome.exception.outcome, {"request_id": "preview-admission",
            "scope": {"account_id": "owner", "workspace_id": "default"}, "status": "rejected", "safe_to_start_new": True})
        # Shared admission refresh conclusively rejects the uncommitted slot.
        # An explicit new request, never a hidden retry, can use this decision.
        self.assertFalse(self.admit(plan, request="explicit-after-rollback")["replayed"])

    def test_schema_guard_covers_replace_keys_hidden_rowids_and_partial_objects(self):
        first = self.prepare()
        self.admit(first)
        with self.store.tx(False) as cx:
            self.assertEqual(_schema_objects(cx), _expected_schema())
            snapshots = {table: dict(cx.execute("SELECT rowid AS fixture_row,* FROM " + table).fetchone()) for table in
                         ("v3_plan_lineage_schema", "v3_plan_lineage_plans", "v3_plan_lineage_admissions")}
        for table, record in snapshots.items():
            for verb in ("REPLACE", "INSERT OR REPLACE"):
                for alias in (None, "rowid", "_rowid_", "oid"):
                    row = dict(record); rowid = row.pop("fixture_row")
                    if alias:
                        if "id" in row: row["id"] = "different-id"
                        if "request_id" in row: row["request_id"] = "different-request"
                        if "plan_id" in row: row["plan_id"] = "different-plan"
                        row[alias] = rowid
                    with self.subTest(table=table, verb=verb, alias=alias), self.assertRaises(sqlite3.IntegrityError):
                        with self.store.tx() as cx:
                            cx.execute(f"{verb} INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})", tuple(row.values()))
        with self.store.tx() as cx:
            cx.execute("CREATE VIEW v3_plan_lineage_future AS SELECT 1 AS fixture")
        self.assertion("LINEAGE_SCHEMA_HOLD", self.bridge.plan, first["plan_id"])
        with self.store.tx(False) as cx:
            self.assertIsNotNone(cx.execute("SELECT name FROM sqlite_master WHERE name='v3_plan_lineage_future'").fetchone())

    def test_missing_guard_and_foreign_attached_object_are_held_without_repair(self):
        with self.store.tx() as cx:
            cx.execute("DROP TRIGGER v3_plan_lineage_plans_no_replace")
        self.assertion("LINEAGE_SCHEMA_HOLD", DirectorExecution, self.store)
        with self.store.tx(False) as cx:
            self.assertIsNone(cx.execute("SELECT name FROM sqlite_master WHERE name='v3_plan_lineage_plans_no_replace'").fetchone())

    def test_unknown_attached_index_and_fresh_orphan_family_are_refused(self):
        with self.store.tx() as cx:
            cx.execute("CREATE INDEX future_local_index ON v3_plan_lineage_plans(job_id)")
        self.assertion("LINEAGE_SCHEMA_HOLD", DirectorExecution, self.store)
        separate = V3Store(Store(Path(self.temp.name) / "unrelated-workspace"), self.store.scope)
        with separate.tx() as cx:
            cx.execute("CREATE VIEW v3_plan_lineage_future AS SELECT 1 AS fixture")
        self.assertion("LINEAGE_SCHEMA_HOLD", DirectorExecution, separate)
        with separate.tx(False) as cx:
            self.assertIsNone(cx.execute("SELECT name FROM sqlite_master WHERE name='v3_plan_lineage_schema'").fetchone())
            self.assertIsNotNone(cx.execute("SELECT name FROM sqlite_master WHERE name='v3_plan_lineage_future'").fetchone())

    def test_case_variant_orphan_objects_hold_fresh_and_populated_families(self):
        fingerprint = "b3b4447bc5ea3b2d4622cb10024fc965ff1f8952e64c4e0410da3e1a78c3ad4c"
        self.assertEqual(len(_expected_schema()), 22)
        self.assertEqual(hashlib.sha256(json.dumps(_expected_schema(), sort_keys=True, separators=(",", ":")).encode()).hexdigest(), fingerprint)
        for populated in (False, True):
            for kind in ("TABLE", "VIEW", "INDEX"):
                for prefix in ("V3_PLAN_LINEAGE_", "V3_Plan_Lineage_"):
                    with self.subTest(populated=populated, kind=kind, prefix=prefix):
                        directory = Path(self.temp.name) / f"case-{int(populated)}-{kind}-{prefix}"
                        separate = V3Store(Store(directory), self.store.scope)
                        if populated:
                            DirectorExecution(separate)
                        name = prefix + "FUTURE"
                        with separate.tx() as cx:
                            if kind == "TABLE":
                                cx.execute(f"CREATE TABLE {name} (evidence TEXT)")
                            elif kind == "VIEW":
                                cx.execute(f"CREATE VIEW {name} AS SELECT 1 AS evidence")
                            else:
                                cx.execute("CREATE TABLE fixture_index_owner (evidence TEXT)")
                                cx.execute(f"CREATE INDEX {name} ON fixture_index_owner(evidence)")
                            before = _schema_objects(cx)
                        self.assertIn(name, before)
                        self.assertion("LINEAGE_SCHEMA_HOLD", DirectorExecution, separate)
                        with separate.tx(False) as cx:
                            self.assertEqual(_schema_objects(cx), before)
                            if not populated:
                                self.assertIsNone(cx.execute("SELECT name FROM sqlite_master WHERE name='v3_plan_lineage_schema'").fetchone())

    def test_only_authoritative_rejected_slot_exposes_safe_new_request_outcome(self):
        plan = self.prepare()
        path = f"/api/v3/director/execution-plans/{plan['plan_id']}/admit"
        body = {"api_version": API_VERSION, **self.confirmation("uncommitted")}
        with patch.object(V3Store, "_event", side_effect=Conflict("Fixture precommit conflict")):
            result = self.call(path, method="POST", body=body)
        self.assertEqual(result["status"], 409)
        payload = json.loads(result["body"])
        self.assertEqual(payload["code"], "ADMISSION_NOT_COMMITTED")
        self.assertTrue(payload["details"][0]["safe_to_start_new"])
        self.assertEqual(payload["details"][0]["request_id"], "uncommitted")
        self.assertEqual(self.lineage_counts()["v3_runs"], 0)
        self.assertEqual(self.lineage_counts()["v3_plan_lineage_admissions"], 0)
        accepted = self.post(path, self.confirmation("explicit-new-request"))
        conflicting = self.call(path, method="POST", body={"api_version": API_VERSION, **self.confirmation("another-request")})
        self.assertEqual(json.loads(conflicting["body"])["code"], "LINEAGE_ALREADY_ADMITTED")
        self.assertNotIn("safe_to_start_new", conflicting["body"])
        self.assertEqual(self.admit(plan, "explicit-new-request")["id"], accepted["id"])

    def test_routed_auth_scope_intent_release_and_flags_preserve_no_admission(self):
        job_id = self.ready()
        path = f"/api/v3/director/jobs/{job_id}/execution-plans"
        body = {"api_version": API_VERSION, **self.confirmation()}
        before = self.lineage_counts()
        for authenticated, headers, expected in ((False, {}, 401), (True, {"X-Cutline-Review-Scope": "other/default"}, 409),
                (True, {"X-Cutline-Workspace": "another"}, 409), (True, {"X-Cutline-Intent": ""}, 403),
                (True, {"Origin": "https://unrelated.invalid"}, 403)):
            self.assertEqual(self.call(path, method="POST", body=body, headers=headers, authenticated=authenticated)["status"], expected)
        lock_path = Path(self.temp.name) / "release.lock"
        with lock_path.open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.studio.release_lock = str(lock_path)
            self.assertEqual(self.call(path, method="POST", body=body)["status"], 503)
        self.studio.release_lock = None
        self.studio.v3_director_journal_enabled = False
        self.assertEqual(self.call(path, method="POST", body=body)["status"], 404)
        self.assertEqual(before, self.lineage_counts())
        self.studio.v3_director_journal_enabled = True
        plan = self.post(path, self.confirmation())
        self.assertTrue(plan["current_binding"])
        response = self.call(f"/api/v3/director/execution-plans/{plan['plan_id']}")
        self.assertEqual(response["headers"]["Cache-Control"], "private, no-store")
        self.assertEqual(response["headers"]["X-Cutline-Review-Scope"], "owner/default")

    def test_authenticated_private_page_has_bounded_links_and_no_off_switch_bypass(self):
        for path in ("/director", "/director/" + self.ready()):
            self.assertEqual(self.call(path, authenticated=False)["status"], 401)
            response = self.call(path)
            self.assertEqual(response["status"], 200)
            self.assertEqual(response["headers"]["Cache-Control"], "private, no-store")
            self.assertIn('name="director-account" content="owner"', response["body"])
        for query in ("plan=arbitrary", "plan=&plan=", "&".join("x=" + str(i) for i in range(6))):
            self.assertEqual(self.call("/director?" + query)["status"], 400)
        self.assertEqual(self.call("/director?review_scope=another%2Fdefault")["status"], 409)
        settings = self.legacy.workspace(); settings["name"] = '<source>"&'; self.legacy.save_workspace(settings)
        html = self.call("/director")["body"]
        self.assertIn("&lt;source&gt;&quot;&amp;", html)
        self.assertNotIn('<source>"&', html)
        self.studio.v3_director_journal_enabled = False
        self.assertEqual(self.call("/director")["status"], 404)
        self.assertNotIn("Review an imported plan", self.call("/runs")["body"])


@unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")), "Actual local media tools required")
class DirectorLineageMediaTests(BridgeFixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.evidence_root = os.environ.get("CUTLINE_DIRECTOR_EVIDENCE_DIR")
        cls.template = tempfile.TemporaryDirectory()
        cls.cases, cls.edits = corpus()
        cls.case = copy.deepcopy(next(case for case in cls.cases["cases"] if case["id"] == "suspense_door_30"))
        with patch.dict(os.environ, ENVIRONMENT, clear=True), patch("socket.socket", side_effect=AssertionError("No network in actual local lineage fixture")):
            legacy = Store(Path(cls.template.name) / "studio")
            studio = Studio(legacy, "director-fixture-only")
            api = api_for(studio, None, "default", legacy)
            journal = DirectorJournal(api.store)
            context = journal.create_context({"request_id": "original-sources", "sources": cls.case["brief"]["sources"]})
            job = journal.create_job({"request_id": "original-director-job", "mode": "offline_import",
                "source_context_revision_id": context["revision_id"],
                "brief": {k: v for k, v in cls.case["brief"].items() if k != "sources"},
                "responses": [canonical(cls.case["candidate"])]})
            journal.execute(job["job_id"])
            cls.job_id = job["job_id"]
            bridge = DirectorExecution(api.store, admission=api.admission)
            cls.plan = bridge.prepare(cls.job_id, {"request_id": "original-decision", "confirmed_offline": True})
            # The actual authenticated route is used to admit the source run.
            raw = canonical({"api_version": API_VERSION, "request_id": "original-admission", "confirmed_offline": True}).encode()
            env = {"PATH_INFO": f"/api/v3/director/execution-plans/{cls.plan['plan_id']}/admit", "QUERY_STRING": "", "REQUEST_METHOD": "POST",
                "HTTP_AUTHORIZATION": "Basic " + base64.b64encode(b"owner:director-fixture-only").decode(),
                "HTTP_HOST": "localhost", "wsgi.url_scheme": "http", "CONTENT_TYPE": "application/json",
                "HTTP_X_CUTLINE_INTENT": "studio", "HTTP_X_CUTLINE_WORKSPACE": "default", "HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/default",
                "CONTENT_LENGTH": str(len(raw)), "wsgi.input": BytesIO(raw)}
            meta = []
            response = json.loads(b"".join(studio(env, lambda status, headers: meta.append(status))))
            if not meta[0].startswith("201"):
                raise AssertionError(response)
            cls.parent = response["id"]
            Worker(api.store, handlers=offline_handlers()).run_until_idle(cls.parent)
            parent = api.store.get_run(cls.parent)
            if parent["state"] != "hold" or "SPEECH_TIMING_HOLD" not in parent["public_error"]:
                raise AssertionError(parent)
            source_names = {node.asset_id for node in api.store.load_revision(cls.parent).nodes if node.kind in ("video", "audio")}
            cls.source_ids = {name: asset for name, asset in api.store.completed_assets(cls.parent).items() if name in source_names}

    @classmethod
    def tearDownClass(cls):
        cls.template.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, ENVIRONMENT, clear=True); env.start(); self.addCleanup(env.stop)
        network = patch("socket.socket", side_effect=AssertionError("No network in lineage media tests")); network.start(); self.addCleanup(network.stop)
        directory = Path(self.temp.name) / "studio"; shutil.copytree(Path(self.template.name) / "studio", directory)
        self.legacy = Store(directory, require_existing=True)
        self.studio = Studio(self.legacy, "director-fixture-only")
        self.auth = "Basic " + base64.b64encode(b"owner:director-fixture-only").decode(); self.cookie = ""
        self.setup_bridge(); self.store = self.api.store

    def timing_request(self, request="measured-decision"):
        edit = self.edits["cases"]["suspense_door_30"]
        return decisions(self.case["candidate"]["manifest"], self.store.load_revision(self.parent).digest,
                         edit["video_frames"], request_id=request, reason=edit["reason"])

    def timing_plan(self):
        return self.post(f"/api/v3/runs/{self.parent}/timing-plans", self.timing_request())

    def test_generic_and_director_fresh_measured_edits_refuse_before_probe_or_queue(self):
        from dataclasses import replace
        from cutline.v3.plan_assessment import ENVELOPE
        preparation = f"/api/v3/runs/{self.parent}/timing-plans"
        original = self.timing_plan()
        pending = self.post(preparation, self.timing_request("second-measured-decision"))
        def route(plan, director=False):
            return "/api/v3/" + ("director/" if director else "") + f"timing-plans/{plan['plan_id']}/admit"
        receipt = self.post(route(original, True), self.confirmation("kept-measured"))
        before = self.legacy.db.read_bytes()
        with (patch("cutline.v3.timing_revisions.ENVELOPE", replace(ENVELOPE, source_pixel_frames=1)),
              patch("cutline.v3.media_probe.ToolRunner.run", side_effect=AssertionError("no re-decode on refusal")),
              patch.object(self.studio.tenants.admission,"slot", side_effect=AssertionError("no queue")),
              patch("cutline.v3.costing.BudgetLedger.reserve", side_effect=AssertionError("no reserve")),
              patch("cutline.v3.provider_adapters.OmniAdapter.submit", side_effect=AssertionError("no dispatch"))):
            for path, request in ((preparation,self.timing_request("new-oversize")),
                                  (route(pending),self.confirmation("generic-oversize")),
                                  (route(pending,True),self.confirmation("director-oversize"))):
                result = self.call(path,method="POST",body={"api_version":API_VERSION,**request})
                error = json.loads(result["body"])
                self.assertEqual((result["status"],error["code"]),(422,"TIMING_PLAN_INVALID"),error)
                self.assertEqual(error["details"][0]["code"],"PLAN_SOURCE_WORK_LIMIT")
            for path in (route(original),route(original,True)):
                replay = self.post(path,self.confirmation("kept-measured"))
                self.assertEqual((replay["id"],replay["replayed"]),(receipt["id"],True))
        self.assertEqual(before,self.legacy.db.read_bytes())

    def test_routed_measured_child_keeps_original_sources_and_actual_decodable_export(self):
        original = self.bridge.lineage(self.parent)
        proposal = self.timing_plan()
        value = self.post(f"/api/v3/director/timing-plans/{proposal['plan_id']}/admit", self.confirmation("measured-admission"))
        child = value["id"]
        handlers = offline_handlers()
        def no_regeneration(*args, **kwargs):
            raise AssertionError("A measured child must reuse every original source")
        handlers["video"] = handlers["audio"] = no_regeneration
        Worker(self.store, handlers=handlers).run_until_idle(child)
        self.assertEqual(self.store.get_run(child)["state"], "review")
        self.assertEqual(self.store.get_run(self.parent)["state"], "hold")
        lineage = self.bridge.lineage(child)
        self.assertEqual(lineage["origin"]["root_run_id"], self.parent)
        self.assertEqual(lineage["origin"]["edits"][0]["parent_run_id"], self.parent)
        self.assertEqual(lineage["binding"], original["binding"])
        self.assertFalse(lineage["factual_approval"])
        for logical, asset_id in self.source_ids.items():
            self.assertEqual(self.store.artifact_for_run(child, logical), asset_id)
            self.api.assets.path(self.api.assets.get(asset_id), verify=True)
        render = self.api.assets.get(self.store.artifact_for_run(child, "_render"))
        render_path = self.api.assets.path(render, verify=True)
        measured = probe_video(render_path)
        ToolRunner().run("ffmpeg", ["-v", "error", "-i", str(render_path), "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"],
                         cwd=Path(self.temp.name), timeout=60)
        self.assertEqual(measured["frame_count"], sum(self.edits["cases"]["suspense_door_30"]["video_frames"]))
        self.assertEqual(measured["frame_count"], 559)
        self.assertEqual(self.lineage_counts()["budget_records"], 0)
        view = json.loads(self.call(f"/api/v3/runs/{child}")["body"])
        self.assertEqual(view["scope"], {"account_id": "owner", "workspace_id": "default"})
        self.assertEqual(view["execution_digest"], proposal["execution"]["digest"])
        history = json.loads(self.call(f"/api/v3/runs/{child}/reviews")["body"])
        self.assertEqual(history["sessions"], [])
        review = self.post(f"/api/v3/runs/{child}/review-sessions", {"request_id": "read-child-review"})
        self.assertFalse(review["binding"]["context"]["source_map_complete"])
        self.assertIn("SOURCE_CONTEXT_UNAVAILABLE", review["binding"]["holds"])
        retained = self.evidence_root
        if retained:
            self.retain_evidence(Path(retained), child, proposal, lineage, review, measured)

    def retain_evidence(self, output, child, proposal, lineage, review, measured):
        """Optional exact-source fixture output; never modifies an existing dir."""
        root = Path(__file__).resolve().parents[1]
        dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=root, text=True)
        self.assertEqual(dirty, "", "Retained qualification evidence requires a clean frozen source tree")
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
        tree = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=root, text=True).strip()
        objects = subprocess.check_output(["git", "ls-tree", "-rz", "HEAD"], cwd=root).split(b"\0")
        source = {}
        for item in objects:
            if not item: continue
            header, name = item.split(b"\t", 1)
            mode, kind, oid = header.decode().split()
            if kind != "blob": continue
            path = name.decode()
            source[path] = {"git_blob": oid, "sha256": hashlib.sha256((root / path).read_bytes()).hexdigest()}
        output.mkdir(parents=True, exist_ok=False)
        records = {"original-plan.json": self.plan,
            "original-director-evidence.json": DirectorJournal(self.store).view(self.job_id, include_evidence=True),
            "measured-proposal.json": proposal, "child-lineage.json": lineage,
            "child-run.json": self.api.run(child), "quality-session.json": review}
        for name, value in records.items(): (output / name).write_text(canonical(value) + "\n")
        source_inventory = {}
        for logical, asset_id in self.source_ids.items():
            asset = self.api.assets.get(asset_id)
            path = self.api.assets.path(asset, verify=True)
            name = "original-" + logical + path.suffix
            shutil.copyfile(path, output / name)
            source_inventory[logical] = {"revision_id": asset_id, "sha256": asset.sha256,
                "file": name, "child_revision_id": self.store.artifact_for_run(child, logical)}
        for logical, filename in (("_render", "preview.mp4"), ("_captions", "captions.vtt"), ("_verification", "verification.json")):
            asset = self.api.assets.get(self.store.artifact_for_run(child, logical))
            shutil.copyfile(self.api.assets.path(asset, verify=True), output / filename)
        files = {p.name: {"sha256": sha256_file(p), "bytes": p.stat().st_size} for p in sorted(output.iterdir())}
        report = {"schema": "cutline.director-lineage-evidence.v1", "source_commit": commit, "source_tree": tree,
            "source_blobs": source, "files": files, "case": "suspense_door_30", "shot_count": 2,
            "frame_count": measured["frame_count"], "fps_num": measured["fps_num"], "fps_den": measured["fps_den"],
            "original_sources": source_inventory, "source_context_sha256": lineage["binding"]["source_context_sha256"],
            "claims_sha256": lineage["binding"]["claims_sha256"], "parent_run_id": self.parent, "child_run_id": child,
            "decode": "ffmpeg video and audio decode succeeded", "provider_requests": 0, "new_source_generation_during_edit": 0,
            "source_reviewed": False, "creative_quality": "inconclusive", "browser_qualified": False, "production_qualified": False}
        (output / "index.json").write_text(canonical(report) + "\n")

    def test_measured_child_and_lineage_rollback_together_then_exact_retry_is_historical(self):
        proposal = self.timing_plan()
        with patch.object(V3Store, "_event", side_effect=RuntimeError("Fixture stop before edit commit")), self.assertRaises(RuntimeError):
            self.bridge.admit_edit(proposal["plan_id"], self.confirmation("measured-admission"))
        self.assertEqual(self.lineage_counts()["v3_plan_lineage_edits"], 0)
        self.assertEqual(self.lineage_counts()["v3_runs"], 1)
        original = Ticket.confirm
        def lost(ticket, **kwargs):
            original(ticket, **kwargs); raise RuntimeError("Fixture lost edit acknowledgement")
        with patch.object(Ticket, "confirm", lost), self.assertRaises(RuntimeError):
            self.bridge.admit_edit(proposal["plan_id"], self.confirmation("explicit-after-rollback"))
        self.store.cancel(self.parent)
        before = self.lineage_counts()
        replay = self.bridge.admit_edit(proposal["plan_id"], self.confirmation("explicit-after-rollback"))
        self.assertTrue(replay["replayed"])
        self.assertEqual(self.lineage_counts(), before)
        self.assertEqual(self.bridge.lineage(replay["id"])["origin"]["root_run_id"], self.parent)
        self.assertion("LINEAGE_ALREADY_ADMITTED", self.bridge.admit_edit, proposal["plan_id"], self.confirmation("new-request"))

    def test_populated_lineage_guard_upgrade_interrupted_at_commit_keeps_every_row_and_file(self):
        """#76: exercise the one supported DDL upgrade, not host admission."""
        import sys
        from cutline.engine import Engine
        from cutline.v3 import asset_history
        from cutline.restore_gate import restore_held
        from tools.v3_restore_inventory import (backup, check_enrollment, create_fixture_controls, digest,
            inventory, read_json, restore, restore_exclusion, save_new, seal_contract)
        proposal = self.timing_plan()
        child = self.post(f"/api/v3/director/timing-plans/{proposal['plan_id']}/admit",
                          self.confirmation("migration-timing"))["id"]
        Worker(self.store, handlers=offline_handlers()).run_until_idle(child)
        self.assertEqual(self.store.get_run(child)["state"], "review")
        origin = self.bridge.lineage(child)
        self.assertEqual(origin["origin"]["root_run_id"], self.parent)
        self.assertEqual(self.lineage_counts()["v3_plan_lineage_edits"], 1)
        legacy = self.legacy.create("Legacy migration fixture", "Kore", "fixture", 0)
        Engine(self.legacy, allow_live=False).tick()
        self.assertEqual(self.legacy.view(legacy)["state"], "review")
        root = self.legacy.root
        # Include a paused, partly complete run and a never-dispatched run,
        # both pinned to the same *former* synthetic credential. This local
        # submission intent never calls a provider. Keep a separately settled
        # V3 budget record so empty ledgers cannot satisfy the equality test.
        import time
        from cutline.provider_settings import save_settings
        from cutline.v3.costing import BudgetLedger
        from tools.v3_restore_rehearsal import FIXTURE_KEY, FIXTURE_STORAGE
        from test_v3_costing import quote
        self.enterContext(patch.dict(os.environ, {"CUTLINE_STORAGE_ENCRYPTION_KEY": FIXTURE_STORAGE}))
        with self.legacy.tx() as cx:
            save_settings(cx, {"enabled": True, "key": FIXTURE_KEY})
            manifest = cx.execute("SELECT manifest FROM runs WHERE id=?", (legacy,)).fetchone()[0]
        partial = self.legacy.create("Saved partial fixture", "Kore", "live", 550, pin_provider=True)
        pending = self.legacy.create("Never dispatched fixture", "Kore", "live", 550, pin_provider=True)
        with self.legacy.tx() as cx:
            cx.execute("UPDATE runs SET state='running',manifest=? WHERE id=?", (manifest, partial))
            cx.execute("UPDATE runs SET state='hold' WHERE id=?", (pending,))
            pins = [row[0] for row in cx.execute("SELECT provider_key_version FROM runs WHERE mode='live'")]
            self.assertTrue(pins[0] and pins == [pins[0]] * 2)
            save_settings(cx, {"enabled": True, "key": "different-offline-fixture-key-not-for-recovery"})
        self.legacy.step(pending, "script", 0, "gemini", 10)
        self.legacy.step(partial, "script", 0, "gemini", 10)
        self.legacy.dispatch(partial, "script")
        (root / partial).mkdir()
        shutil.copyfile(root / legacy / "script.json", root / partial / "script.json")
        self.legacy.transition(partial, "script", "done", artifact="script.json")
        self.legacy.step(partial, "narration 1", 1, "gemini", 10)
        self.legacy.hold(partial, "Saved script; narration has not started")
        ledger = BudgetLedger(self.legacy, "owner/default")
        attempt = "settled-fixture"
        ledger.reserve(quote(amount=100000), attempt_id=attempt, approved_cents=10, run_cap_cents=100,
                       credential_version=pins[0], provider_model="offline-fixture")
        self.assertTrue(ledger.mark_dispatching(attempt))
        accepted = ledger.record_outcome(attempt, state="accepted", receipt_ref="fixture-settled-receipt")
        ledger.reconcile(attempt, evidence_id="fixture-charge", kind="confirmed_charge", amount_cents=7,
                         actor="fixture", reason="Synthetic settlement only", evidence_ref="fixture:charge",
                         billing_at=int(time.time()), expected_version=accepted["version"])
        contract = seal_contract(root)
        before = inventory(root, contract)
        self.assertEqual({row["run_id"] for row in before["exports"]}, {legacy, child})
        self.assertEqual(before["databases"][0]["exposure_cents"], 17)
        self.assertEqual(before["databases"][0]["tables"]["cutline_provider_versions"]["rows"], 2)
        self.assertEqual(before["databases"][0]["tables"]["budget_records"]["rows"], 1)
        self.assertEqual(before["databases"][0]["tables"]["v3_spend_reservations"]["rows"], 1)
        # Work on an actual enrolled, verified copy. The retained source
        # and backup stay untouched. Only the test reconstructs the one
        # recognized predecessor trigger shape, never an operator tool.
        base = Path(self.temp.name)
        controls, snapshot, restored = base / "controls", base / "snapshot", base / "restored"
        create_fixture_controls(controls)
        saved = backup(root, snapshot, contract)["manifest_sha256"]
        restore(snapshot, restored, saved, contract, controls=controls, image_labels=contract["required_image_labels"])
        source, root = root, restored / "data"
        self.assertTrue(restore_held(root))
        with restore_exclusion(controls) as lease:
            check_enrollment(controls, root, saved, lease)
            self.legacy = Store(root, require_existing=True, allow_legacy_key=False)
            with self.legacy.tx() as cx:
                cx.execute("DROP TRIGGER " + asset_history.GUARD_NAME)
            predecessor = asset_history.inspect_offline(self.legacy, self.store.scope)
            self.assertFalse(predecessor["contract_installed"])
            intent = {"inventory": digest(before), "upgrade": predecessor["inventory_sha256"],
                      "contract": asset_history.GUARD_NAME, "snapshot": saved}
            journal = controls / "migration-intent.json"
            save_new(journal, intent)
        code = r"""
import os, sqlite3, sys
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from cutline.db import Store
from cutline.v3 import asset_history
from cutline.v3.execution import TrustedScope
from tools.v3_restore_inventory import check_enrollment, digest, read_json, restore_exclusion
root = Path(sys.argv[1])
controls = root.parent.parent / "controls"
with patch("socket.socket", side_effect=AssertionError("No migration network")), restore_exclusion(controls) as lease:
    intent = read_json(controls / "migration-intent.json")
    if digest(intent) != sys.argv[3] or intent["contract"] != asset_history.GUARD_NAME:
        raise AssertionError("Migration intent changed")
    check_enrollment(controls, root, intent["snapshot"], lease)
    legacy = Store(root, require_existing=True, allow_legacy_key=False)
    class Interrupted(sqlite3.Connection):
        def commit(self):
            if not self.execute("SELECT 1 FROM sqlite_master WHERE name=?", (asset_history.GUARD_NAME,)).fetchone():
                raise AssertionError("Migration transaction never installed its guard")
            if sys.argv[2] == "before":
                os._exit(81)
            super().commit()
            os._exit(82)
    connect = sqlite3.connect
    with patch.object(sqlite3, "connect", lambda *a, **kw: connect(*a, factory=Interrupted, **kw)):
        asset_history.upgrade_offline(legacy, TrustedScope("owner", "default"),
                                      expected_inventory_sha256=intent["upgrade"])
raise AssertionError("No commit interruption")
"""
        for boundary, exit_code in (("before", 81), ("after", 82)):
            result = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(root), boundary, digest(intent)],
                                    cwd=Path(__file__).resolve().parents[1], env=ENVIRONMENT, text=True,
                                    capture_output=True, timeout=30)
            self.assertEqual(result.returncode, exit_code, result.stderr)
            self.assertTrue(restore_held(root))
            with restore_exclusion(controls) as lease:
                check_enrollment(controls, root, saved, lease)
                observed = asset_history.inspect_offline(self.legacy, self.store.scope)
                self.assertEqual(observed["inventory_sha256"], intent["upgrade"])
                self.assertEqual(observed["contract_installed"], boundary == "after")
                self.assertEqual(read_json(journal), intent)
                if boundary == "before":
                    with self.assertRaises(Conflict):
                        V3Store(self.legacy, self.store.scope)
        with restore_exclusion(controls) as lease:
            check_enrollment(controls, root, saved, lease)
            replay = asset_history.upgrade_offline(self.legacy, self.store.scope,
                                                  expected_inventory_sha256=intent["upgrade"])
            self.assertTrue(replay["replayed"])
            self.store = V3Store(self.legacy, self.store.scope)
            self.assertEqual(DirectorExecution(self.store).lineage(child), origin)
            after = inventory(root, contract)
        self.assertTrue(restore_held(root))
        self.assertEqual(inventory(source, contract), before)
        self.assertEqual(after, before)
        tables = after["databases"][0]["tables"]
        evidence = {"intent": digest(intent), "snapshot": saved, "dispatch_held": True,
                    "graph_inventory_sha256": intent["upgrade"],
                    "before": intent["inventory"], "after": digest(after),
                    "logical_tables_sha256": digest(tables), "tables": len(tables),
                    "rows": sum(proof["rows"] for proof in tables.values()), "files": len(after["files"]),
                    "asset_count": replay["asset_count"], "commit_exit_codes": [81, 82],
                    "legacy_pins": len(pins), "provider_versions": tables["cutline_provider_versions"]["rows"],
                    "pin_manifest_sha256": after["databases"][0]["legacy_pin_manifest_sha256"],
                    "synthetic_exposure_cents": after["databases"][0]["exposure_cents"],
                    "v3_reservations": tables["v3_spend_reservations"]["rows"],
                    "lineage_counts": self.lineage_counts()}
        save_new(controls / "migration-verified.json", evidence)
        print("POPULATED_LINEAGE_UPGRADE " + canonical(evidence))

    def test_preexisting_generic_timing_admission_never_gains_director_lineage(self):
        proposal = self.timing_plan()
        generic = self.bridge.timing.admit(proposal["plan_id"], self.confirmation("generic-timing-admission"))
        self.assertion("LINEAGE_REQUEST_CONFLICT", self.bridge.admit_edit, proposal["plan_id"], self.confirmation("generic-timing-admission"))
        self.assertion("LINEAGE_UNAVAILABLE", self.bridge.lineage, generic["id"])
        self.assertEqual(self.lineage_counts()["v3_plan_lineage_edits"], 0)

    def test_cancel_during_shared_admission_preserves_parent_hold_and_rolls_back_link(self):
        proposal = self.timing_plan()
        actual = self.bridge.timing.admission
        @contextmanager
        def cancel_parent(*args, **kwargs):
            self.store.cancel(self.parent)
            with actual(*args, **kwargs) as ticket:
                yield ticket
        self.bridge.timing.admission = cancel_parent
        from cutline.v3.timing_revisions import TimingError
        with self.assertRaises(TimingError) as caught:
            self.bridge.admit_edit(proposal["plan_id"], self.confirmation("cancel-race-admission"))
        self.assertEqual(caught.exception.code, "TIMING_PARENT_HOLD")
        self.assertEqual(self.lineage_counts()["v3_plan_lineage_edits"], 0)
        self.assertEqual(self.lineage_counts()["v3_runs"], 1)
        self.assertEqual({name: asset for name, asset in self.store.completed_assets(self.parent).items() if name in self.source_ids}, self.source_ids)


if __name__ == "__main__":
    unittest.main()
