"""Durable offline director evidence, real WSGI scope and process restart.

All outputs are caller-supplied structural fixtures. Sockets are denied; these
tests do not claim a model generated content or a human accepted its quality.
"""
import base64
from concurrent.futures import ThreadPoolExecutor
import copy
from decimal import localcontext
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3 import director, execution
from cutline.v3.director_journal import DirectorJournal, JournalError, OfflineImportedResponses, _OBJECTS, _expected_schema
from cutline.v3.execution import TrustedScope, canonical, digest_json
from cutline.v3.store import V3Store
import test_v3_director as corpus


class DirectorJournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ, {"PATH": os.environ.get("PATH", os.defpath),
            "CUTLINE_V3_OFFLINE": "1", "CUTLINE_V3_DIRECTOR_JOURNAL": "1", "CUTLINE_ENABLE_LIVE": "0"}, clear=True)
        environment.start(); self.addCleanup(environment.stop)
        network = patch("socket.socket", side_effect=AssertionError("Director journal tests cannot use a network"))
        network.start(); self.addCleanup(network.stop)
        self.legacy = Store(Path(self.temp.name) / "workspace")
        self.store = V3Store(self.legacy, TrustedScope("owner", "default"))
        self.service = DirectorJournal(self.store)
        self.case = copy.deepcopy(corpus.CORPUS["cases"][0])
        self.brief = {k: v for k, v in self.case["brief"].items() if k != "sources"}
        self.sources = self.case["brief"]["sources"]
        self.raw = canonical(self.case["candidate"])
        self.studio = Studio(self.legacy, "director-fixture-only")
        self.auth = "Basic " + base64.b64encode(b"owner:director-fixture-only").decode()
        self.cookie, self.scope = "", "default"

    def context(self, request="source-one", **kw):
        return self.service.create_context({"request_id": request, "sources": self.sources, **kw})

    def payload(self, *, context=None, request="director-one", responses=None, **kw):
        context = context or self.context()
        return {"request_id": request, "mode": "offline_import", "brief": self.brief,
                "source_context_revision_id": context["revision_id"], "responses": responses or [self.raw], **kw}

    def job(self, **kw):
        return self.service.create_job(self.payload(**kw))["job_id"]

    def error(self, code, fn, *args, **kwargs):
        with self.assertRaises(JournalError) as caught:
            fn(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn(str(self.legacy.root), caught.exception.message)

    def call(self, path, *, data=None, authenticated=True, headers=None):
        raw = json.dumps(data or {}).encode()
        env = {"PATH_INFO": path, "QUERY_STRING": "", "REQUEST_METHOD": "GET" if data is None else "POST",
            "HTTP_AUTHORIZATION": self.auth if authenticated else "", "HTTP_COOKIE": self.cookie,
            "HTTP_X_CUTLINE_WORKSPACE": self.scope, "HTTP_X_CUTLINE_INTENT": "studio",
            "HTTP_HOST": "localhost", "wsgi.url_scheme": "http", "CONTENT_TYPE": "application/json",
            "CONTENT_LENGTH": str(len(raw)), "wsgi.input": BytesIO(raw)}
        env.update(headers or {})
        meta = []
        body = b"".join(self.studio(env, lambda status, fields: meta.extend([int(status.split()[0]), dict(fields)])))
        return meta[0], meta[1], json.loads(body)

    def counts(self):
        with self.legacy.tx(False) as cx:
            return {table: cx.execute("SELECT count(*) FROM " + table).fetchone()[0] for table in
                    ("v3_director_contexts", "v3_director_jobs", "v3_director_intents", "v3_director_responses",
                     "v3_director_assessments", "v3_director_results", "v3_runs", "budget_records")}

    def test_bound_source_prompt_claims_and_compiled_revision_remain_offline_unverified(self):
        context = self.context()
        job_id = self.job(context=context)
        value = self.service.execute(job_id)
        self.assertEqual(value["state"], "valid_draft", value)
        result = value["result"]
        self.assertEqual(result["source_context_sha256"], digest_json({k: v for k, v in context.items() if k != "replayed"}))
        self.assertEqual(result["factual_intent"], "nonfiction")
        self.assertEqual(result["source_support"], "unverified")
        self.assertFalse(result["provider_dispatch_authorized"])
        self.assertFalse(result["production_qualified"])
        self.assertFalse(value["newly_model_generated"])
        binding = result["execution_binding"]
        self.assertTrue(binding["valid_offline_structure"])
        self.assertFalse(binding["admitted"])
        self.assertFalse(binding["source_reviewed"])
        self.assertFalse(binding["complete_paid_feasibility"])
        self.assertEqual(binding["timing"], "measured_media_resolution_required")
        self.assertEqual(binding["revision"]["scope"], {"account_id": "owner", "workspace_id": "default"})
        evidence = self.service.view(job_id, include_evidence=True)
        intent = evidence["attempts"][0]["intent"]
        self.assertEqual(json.loads(intent["request"]["user_message"])["brief"]["sources"], self.sources)
        self.assertEqual(evidence["attempts"][0]["response"]["text"], self.raw)
        self.assertEqual(evidence["attempts"][0]["assessment"]["provenance"], "caller_supplied")
        self.assertEqual(self.counts()["v3_runs"], 0)
        self.assertEqual(self.counts()["budget_records"], 0)

    def test_intent_is_durable_before_callback_and_rejection_before_correction(self):
        bad = "not a JSON response"
        job_id = self.job(responses=[bad, self.raw])
        original, seen = OfflineImportedResponses.__call__, []
        def checked(source, request):
            reopened = DirectorJournal(V3Store(Store(self.legacy.root, require_existing=True), self.store.scope))
            view = reopened.view(job_id, include_evidence=True)
            self.assertEqual(len(view["attempts"]), request.attempt)
            self.assertFalse(view["attempts"][-1]["response_recorded"])
            if request.attempt == 2:
                self.assertTrue(view["attempts"][0]["assessment"]["issues"])
                self.assertEqual(view["attempts"][0]["response"]["text"], bad)
                user = json.loads(request.user_message)
                self.assertEqual(user["correction"]["rejected_candidate"], bad)
            seen.append(request.attempt)
            return original(source, request)
        with patch.object(OfflineImportedResponses, "__call__", checked):
            value = self.service.execute(job_id)
        self.assertEqual(seen, [1, 2])
        self.assertEqual(value["state"], "valid_draft")
        self.assertEqual(self.counts()["v3_director_assessments"], 2)

    def test_exact_context_job_and_result_replay_survive_reopen_without_callback(self):
        payload = self.payload()
        job = self.service.create_job(payload)
        first = self.service.execute(job["job_id"])
        before = self.counts()
        self.service = DirectorJournal(V3Store(Store(self.legacy.root, require_existing=True), self.store.scope))
        with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("Replay must not call")):
            self.assertTrue(self.context()["replayed"])
            self.assertEqual(self.service.create_job(payload), {"job_id": job["job_id"], "replayed": True})
            self.assertEqual(self.service.execute(job["job_id"]), first)
        self.assertEqual(self.counts(), before)
        changed = copy.deepcopy(payload); changed["brief"]["brief"] += " Different story."
        self.error("DIRECTOR_REPLAY_CONFLICT", self.service.create_job, changed)
        self.error("DIRECTOR_REPLAY_CONFLICT", self.service.create_context,
                   {"request_id": "source-one", "sources": []})

    def test_queued_job_with_previous_compiler_bytes_is_policy_held_without_rewriting(self):
        previous = Path(__file__).parent / "fixtures/director_predecessor_cf460ca/execution.py"
        # Only the source location used by the real policy hasher changes. A
        # queued journal hasn't compiled a manifest or called the callback yet.
        with patch.object(execution, "__file__", str(previous)):
            job_id = self.job()
            queued = self.service.view(job_id)
            self.assertEqual(queued["state"], "queued")
            self.assertEqual(queued["pins"]["implementation_sha256"]["cutline.v3.execution"],
                             "9c43bba216b3a18e24394591e74343bf2959f0427e205d577a2311970f8dc64e")
        before = self.legacy.db.read_bytes()
        with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("Do not retry")):
            held = self.service.execute(job_id)
        self.assertEqual(held["state"], "policy_hold")
        self.assertEqual(held["pins"], queued["pins"])
        self.assertEqual((held["result"], held["attempts"]), (None, []))
        self.assertEqual(self.legacy.db.read_bytes(), before)

    def test_new_source_revision_never_silently_rebinds_existing_request(self):
        original = self.context()
        job_id = self.job(context=original)
        changed = copy.deepcopy(self.sources); changed[0]["text"] = "A separately supplied revision, still unverified."
        newer = self.service.create_context({"request_id": "source-two", "sources": changed,
            "parent_revision_id": original["revision_id"]})
        self.assertNotEqual(newer["revision_id"], original["revision_id"])
        self.assertEqual(self.service.execute(job_id)["source_context_revision_id"], original["revision_id"])
        self.assertEqual(self.service.context(original["revision_id"])["input"]["sources"], self.sources)

    def test_nonfiction_fabricated_source_and_unsupported_capability_reject_without_dispatch(self):
        bad = copy.deepcopy(self.case["candidate"])
        bad["claims"][0]["source_ids"] = ["invented_source"]
        value = self.service.execute(self.job(responses=[canonical(bad)]))
        self.assertEqual(value["state"], "rejected")
        self.assertIn("CLAIM_REFERENCE", [i["code"] for i in value["result"]["director_result"]["issues"]])
        self.brief["required_video_modes"] = ["reference_to_video"]
        job_id = self.job(request="unsupported")
        with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("Unsupported before callback")):
            unsupported = self.service.execute(job_id)
        self.assertEqual(unsupported["state"], "invalid_request")
        self.assertEqual(unsupported["attempts"], [])
        self.assertEqual(self.counts()["budget_records"], 0)

    def test_correction_limit_retains_every_rejection_without_fallback(self):
        value = self.service.execute(self.job(responses=["bad one", "bad two", "bad three"]))
        self.assertEqual(value["state"], "rejected")
        self.assertEqual(len(value["attempts"]), 3)
        self.assertEqual(self.counts()["v3_director_responses"], 3)
        self.assertIn("CORRECTION_EXHAUSTED", [i["code"] for i in value["result"]["director_result"]["issues"]])
        self.assertIsNone(value["result"]["execution_binding"])
        self.assertEqual(self.counts()["v3_runs"], 0)

    def test_callback_exception_is_redacted_uncertain_and_never_reinvoked(self):
        job_id = self.job(responses=[self.raw, self.raw])
        marker = "private-provider-key-and-filesystem-path"
        with patch.object(OfflineImportedResponses, "__call__", side_effect=RuntimeError(marker)) as callback:
            value = self.service.execute(job_id)
            self.assertEqual(callback.call_count, 1)
        self.assertEqual(value["state"], "uncertain")
        self.assertEqual(len(value["attempts"]), 1)
        self.assertNotIn(marker, canonical(self.service.view(job_id, include_evidence=True)))
        with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("Unknown result cannot retry")):
            self.assertEqual(self.service.execute(job_id), value)
        self.assertEqual(self.counts()["v3_director_intents"], 1)

    def test_concurrent_replay_sees_uncertainty_without_cancelling_original_callback(self):
        job_id = self.job()
        entered, released = threading.Event(), threading.Event()
        original = OfflineImportedResponses.__call__
        calls = []
        def delayed(source, request):
            calls.append(request.attempt); entered.set()
            if not released.wait(5):
                raise AssertionError("Test callback release timed out")
            return original(source, request)
        with patch.object(OfflineImportedResponses, "__call__", delayed), ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.service.execute, job_id)
            self.assertTrue(entered.wait(5))
            try:
                second = self.service.execute(job_id)
                self.assertEqual(second["state"], "uncertain")
                self.assertIsNone(second["result"])
            finally:
                released.set()
            self.assertEqual(first.result(timeout=5)["state"], "valid_draft")
        self.assertEqual(calls, [1])
        self.assertEqual(self.counts()["v3_director_results"], 1)

    def crash(self, job_id, boundary):
        script = '''
import os, sys
from unittest.mock import patch
from cutline.db import Store
from cutline.v3.store import V3Store
from cutline.v3.execution import TrustedScope
from cutline.v3 import director
from cutline.v3.director_journal import DirectorJournal, OfflineImportedResponses
store = V3Store(Store(sys.argv[1], require_existing=True), TrustedScope("owner", "default"))
service = DirectorJournal(store)
boundary = sys.argv[3]
if boundary == "intent":
    OfflineImportedResponses.__call__ = lambda *args: os._exit(79)
elif boundary in ("response", "unknown_response"):
    if boundary == "unknown_response":
        def unknown(*args):
            raise RuntimeError("Local fixture callback outcome unknown")
        OfflineImportedResponses.__call__ = unknown
    original = director.plan_draft
    def after_response(*args, **kwargs):
        kwargs["attempt_observer"] = lambda *unused: os._exit(79)
        return original(*args, **kwargs)
    director.plan_draft = after_response
elif boundary == "assessment":
    service._result = lambda *args: os._exit(79)
elif boundary == "result":
    service.view = lambda *args, **kwargs: os._exit(79)
with patch("socket.socket", side_effect=AssertionError("No network")):
    service.execute(sys.argv[2])
raise AssertionError("Expected process termination at an ordinary journal boundary")
'''
        result = subprocess.run([sys.executable, "-c", script, str(self.legacy.root), job_id, boundary],
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 79, result.stderr)
        self.service = DirectorJournal(V3Store(Store(self.legacy.root, require_existing=True), self.store.scope))

    def test_process_exit_after_intent_holds_exact_original_attempt(self):
        job_id = self.job()
        self.crash(job_id, "intent")
        before = self.counts()
        with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("No repeated callback")):
            value = self.service.execute(job_id)
        self.assertEqual(value["state"], "uncertain")
        self.assertEqual(value["attempts"][0]["number"], 1)
        self.assertFalse(value["attempts"][0]["response_recorded"])
        self.assertEqual(self.counts(), before)

    def test_process_exit_after_response_revalidates_without_callback(self):
        job_id = self.job(); self.crash(job_id, "response")
        self.assertEqual(self.counts()["v3_director_assessments"], 0)
        with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("Use recorded original response")):
            self.assertEqual(self.service.execute(job_id)["state"], "valid_draft")
        self.assertEqual(self.counts()["v3_director_intents"], 1)

    def test_unknown_response_stays_uncertain_before_assessment_commit(self):
        job_id = self.job(); self.crash(job_id, "unknown_response")
        self.assertEqual(self.counts()["v3_director_assessments"], 0)
        self.assertEqual(self.service.view(job_id)["state"], "uncertain")
        with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("Unknown callback must never repeat")):
            value = self.service.execute(job_id)
        self.assertEqual(value["state"], "uncertain")
        self.assertIsNotNone(value["result"])
        self.assertEqual(self.counts()["v3_director_intents"], 1)
        self.assertEqual(self.counts()["v3_director_responses"], 1)

    def test_process_exit_after_assessment_reuses_saved_rejection_and_result_identity(self):
        job_id = self.job(responses=["rejected original"]); self.crash(job_id, "assessment")
        self.assertEqual(self.counts()["v3_director_assessments"], 1)
        with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("No repeated local attempt")):
            value = self.service.execute(job_id)
        self.assertEqual(value["state"], "rejected")
        self.assertEqual(self.counts()["v3_director_intents"], 1)

    def test_process_exit_after_result_is_lost_ack_read_only_replay(self):
        job_id = self.job(); self.crash(job_id, "result")
        before = self.counts()
        with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("No callback for retained result")):
            self.assertEqual(self.service.execute(job_id)["state"], "valid_draft")
        self.assertEqual(self.counts(), before)

    def test_changed_policy_retains_history_but_holds_new_attempts_and_claims(self):
        job_id = self.job(); self.service.execute(job_id); before = self.counts()
        with patch.object(director, "PROMPT_VERSION", "future-incompatible-policy"):
            with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("No new policy callback")):
                value = self.service.execute(job_id)
            self.assertEqual(value["state"], "policy_hold")
            self.assertIsNone(value["result"])
            self.assertEqual(value["recorded_outcome"], "valid_draft")
            self.assertIsNotNone(self.service.view(job_id, include_evidence=True)["recorded_result"])
        self.assertEqual(self.counts(), before)

    def test_immutable_retained_records_refuse_routine_update_delete_and_replace(self):
        self.service.execute(self.job(responses=["bad", self.raw]))
        before = self.counts()
        for table, (kind, _) in _OBJECTS.items():
            if kind != "table":
                continue
            with self.subTest(table=table), self.legacy.tx() as cx:
                with self.assertRaises(sqlite3.IntegrityError):
                    cx.execute(f"INSERT OR REPLACE INTO {table} SELECT * FROM {table} LIMIT 1")
                with self.assertRaises(sqlite3.IntegrityError):
                    cx.execute(f"DELETE FROM {table}")
                with self.assertRaises(sqlite3.IntegrityError):
                    cx.execute(f"UPDATE {table} SET rowid=rowid")
        self.assertEqual(self.counts(), before)

    def test_missing_family_guard_holds_without_automatic_schema_repair(self):
        self.job()
        with self.legacy.tx() as cx:
            cx.execute("DROP TRIGGER v3_director_contexts_no_replace")
        with self.legacy.tx(False) as cx:
            before = list(cx.execute("SELECT name,sql FROM sqlite_master ORDER BY name"))
        self.error("DIRECTOR_SCHEMA_HOLD", DirectorJournal, self.store)
        self.error("DIRECTOR_SCHEMA_HOLD", self.service.history)
        with self.legacy.tx(False) as cx:
            after = list(cx.execute("SELECT name,sql FROM sqlite_master ORDER BY name"))
        self.assertEqual(before, after)

    def test_exact_schema_includes_automatic_primary_and_unique_indexes(self):
        objects = _expected_schema()
        self.assertEqual(len(objects), 37)
        indexes = {name: spec for name, spec in objects.items() if spec[0] == "index"}
        self.assertEqual(len(indexes), 9)
        self.assertTrue(all(name.startswith("sqlite_autoindex_v3_director_") and spec[2] is None
                            for name, spec in indexes.items()))
        # Normal first writes and idempotent access retain the expected family.
        job_id = self.job()
        self.assertEqual(DirectorJournal(self.store).view(job_id)["state"], "queued")

    def test_unprefixed_attached_objects_hold_without_changing_history(self):
        self.job()
        for kind, statement in (
            ("INDEX", "CREATE INDEX extra_context_lookup ON v3_director_contexts(created)"),
            ("TRIGGER", "CREATE TRIGGER extra_context_lookup BEFORE INSERT ON v3_director_contexts BEGIN SELECT 1; END"),
        ):
            with self.subTest(kind=kind):
                with self.legacy.tx() as cx:
                    cx.execute(statement)
                before = self.legacy.db.read_bytes()
                self.error("DIRECTOR_SCHEMA_HOLD", DirectorJournal, self.store)
                self.error("DIRECTOR_SCHEMA_HOLD", self.service.history)
                self.assertEqual(self.legacy.db.read_bytes(), before)
                with self.legacy.tx() as cx:
                    cx.execute("DROP " + kind + " extra_context_lookup")
        self.assertEqual(len(self.service.history()["jobs"]), 1)

    def test_failed_initialization_rolls_back_and_partial_family_is_retained_without_repair(self):
        legacy = Store(Path(self.temp.name) / "schema-boundary")
        store = V3Store(legacy, TrustedScope("owner", "default"))
        broken = {**_OBJECTS, "v3_director_injected_fault": ("table", "CREATE TABLE incomplete (")}
        with patch("cutline.v3.director_journal._OBJECTS", broken):
            with self.assertRaises(sqlite3.OperationalError):
                DirectorJournal(store)
        with legacy.tx() as cx:
            self.assertIsNone(cx.execute("SELECT name FROM sqlite_master WHERE name GLOB 'v3_director_*'").fetchone())
            cx.execute("CREATE TABLE v3_director_contexts (id TEXT)")
            cx.execute("INSERT INTO v3_director_contexts VALUES ('retained-partial-history')")
        self.error("DIRECTOR_SCHEMA_HOLD", DirectorJournal, store)
        with legacy.tx(False) as cx:
            self.assertEqual([r[0] for r in cx.execute("SELECT id FROM v3_director_contexts")], ["retained-partial-history"])
            self.assertEqual([r[0] for r in cx.execute("SELECT name FROM sqlite_master WHERE name GLOB 'v3_director_*'")], ["v3_director_contexts"])

    def test_limits_do_not_delete_history_or_prevent_exact_replay(self):
        payload = self.payload()
        job = self.service.create_job(payload)
        with patch("cutline.v3.director_journal.MAX_JOBS", 1):
            self.assertTrue(self.service.create_job(payload)["replayed"])
            other = {**payload, "request_id": "over-limit"}
            self.error("DIRECTOR_JOB_LIMIT", self.service.create_job, other)
        self.assertEqual(self.counts()["v3_director_jobs"], 1)
        self.assertEqual(self.service.execute(job["job_id"])["state"], "valid_draft")

    def test_caller_cannot_supply_provenance_scope_or_spending_authority(self):
        for field in ("scope", "principal_id", "provenance", "provider", "model", "authorized", "dispatch_authorized"):
            self.error("DIRECTOR_FIELDS", self.service.create_job, self.payload(**{field: True}))
        self.error("DIRECTOR_LIVE_DISABLED", self.service.create_job, {**self.payload(), "mode": "live"})
        self.error("DIRECTOR_RESPONSES", self.service.create_job, self.payload(responses=[self.raw] * 4))
        self.error("DIRECTOR_QUOTE_CONSTRAINT", self.service.create_job, self.payload(quote_ceiling_cents=True))
        self.assertEqual(self.counts()["v3_director_intents"], 0)
        self.assertEqual(self.counts()["budget_records"], 0)

    def test_real_authenticated_wsgi_creation_evidence_replay_and_scope_guards(self):
        route = "/api/v3/director/contexts"
        payload = {"api_version": API_VERSION, "request_id": "api-source", "sources": self.sources}
        self.assertEqual(self.call(route, data=payload, authenticated=False)[0], 401)
        self.assertEqual(self.call(route, data=payload, headers={"HTTP_X_CUTLINE_INTENT": ""})[0], 403)
        self.assertEqual(self.call(route, data=payload, headers={"HTTP_X_CUTLINE_WORKSPACE": "other"})[0], 409)
        self.assertEqual(self.call(route, data=payload, headers={"HTTP_ORIGIN": "https://untrusted.invalid"})[0], 403)
        code, headers, context = self.call(route, data=payload)
        self.assertEqual(code, 201, context)
        self.assertIn("no-store", headers["Cache-Control"])
        job_payload = {"api_version": API_VERSION, **self.payload(context=context, request="api-director", responses=["rejected input", self.raw])}
        code, _, result = self.call("/api/v3/director/jobs", data=job_payload)
        self.assertEqual(code, 201, result)
        self.assertEqual(result["state"], "valid_draft")
        job_route = "/api/v3/director/jobs/" + result["job_id"]
        self.assertEqual(self.call(job_route, authenticated=False)[0], 401)
        self.assertEqual(self.call(job_route + "/evidence")[2]["attempts"][0]["response"]["text"], "rejected input")
        self.studio = Studio(Store(self.legacy.root, require_existing=True), "director-fixture-only")
        with patch.object(OfflineImportedResponses, "__call__", side_effect=AssertionError("HTTP replay must not call")):
            replay = self.call("/api/v3/director/jobs", data=job_payload)
        self.assertEqual(replay[0], 200, replay)
        self.assertEqual(replay[2]["job_id"], result["job_id"])
        self.assertEqual(self.call(job_route + "/resume", data={"api_version": API_VERSION})[2]["state"], "valid_draft")
        self.assertEqual(self.counts()["v3_director_intents"], 2)

    def test_ordinary_v3_preview_matches_saved_execution_binding_but_keeps_source_and_timing_holds(self):
        result = self.service.execute(self.job())["result"]
        code, _, preview = self.call("/api/v3/plans", data={"api_version": API_VERSION,
            "mode": "offline", "manifest": result["director_result"]["manifest"]})
        self.assertEqual(code, 200, preview)
        revision = result["execution_binding"]["revision"]
        self.assertEqual((preview["revision_id"], preview["digest"]), (revision["revision_id"], revision["digest"]))
        self.assertFalse(result["execution_binding"]["source_reviewed"])
        self.assertFalse(result["execution_binding"]["complete_paid_feasibility"])
        self.assertEqual(result["execution_binding"]["timing"], "measured_media_resolution_required")
        self.assertFalse(preview["provider_dispatch_authorized"])
        self.assertEqual(self.counts()["v3_runs"], 0)
        self.assertEqual(self.counts()["budget_records"], 0)

    def test_authenticated_public_accounts_cannot_read_or_reuse_another_source_context(self):
        members = ("a" * 32, "b" * 32)
        self.studio.accounts.public_signup = True
        self.studio.accounts.origin = "http://localhost"
        self.studio.accounts.authenticated = lambda cookie: False
        self.studio.accounts.member = lambda cookie: cookie if cookie in members else None
        self.studio.accounts.members = lambda: members
        self.studio.tenants.members = self.studio.accounts.members
        for member in members:
            self.studio.tenants.workspaces(member).store("default").save_workspace({
                "name": "Director member", "brief": "Private story planning", "voice": "Kore", "cap": 550})
        self.auth = ""
        self.cookie, self.scope = members[0], members[0] + "/default"
        origin = {"HTTP_ORIGIN": "http://localhost"}
        code, _, context = self.call("/api/v3/director/contexts", headers=origin,
            data={"api_version": API_VERSION, "request_id": "private-source", "sources": self.sources})
        self.assertEqual(code, 201, context)
        code, _, job = self.call("/api/v3/director/jobs", headers=origin,
            data={"api_version": API_VERSION, **self.payload(context=context)})
        self.assertEqual(code, 201, job)
        self.cookie, self.scope = members[1], members[1] + "/default"
        for path in ("/api/v3/director/contexts/" + context["revision_id"],
                     "/api/v3/director/jobs/" + job["job_id"] + "/evidence"):
            code, _, value = self.call(path)
            self.assertEqual(code, 404, value)
            self.assertNotIn(self.sources[0]["text"], canonical(value))
        code, _, value = self.call("/api/v3/director/jobs", headers=origin,
            data={"api_version": API_VERSION, **self.payload(context=context)})
        self.assertEqual(code, 404, value)

    def test_all_twelve_supplied_cases_keep_their_independent_story_shapes_in_history(self):
        shapes = set()
        for index, case in enumerate(corpus.CORPUS["cases"]):
            context = self.service.create_context({"request_id": "corpus-source-" + str(index), "sources": case["brief"]["sources"]})
            job = self.service.create_job({"request_id": "corpus-job-" + str(index), "mode": "offline_import",
                "source_context_revision_id": context["revision_id"], "brief": {k: v for k, v in case["brief"].items() if k != "sources"},
                "responses": [canonical(case["candidate"])]})
            result = self.service.execute(job["job_id"])
            self.assertEqual(result["state"], "valid_draft", result)
            plan = result["result"]["director_result"]
            self.assertEqual(plan["manifest"], case["candidate"]["manifest"])
            shapes.add(plan["shape"]["shots"])
            self.assertFalse(result["newly_model_generated"])
            self.assertEqual(result["provider_requests"], 0)
        self.assertTrue({2, 4, 5, 7} <= shapes)
        self.assertEqual(len(self.service.history()["jobs"]), 12)

    def test_quote_constraint_is_exact_under_a_changed_decimal_context(self):
        job_id = self.job(quote_ceiling_cents=550)
        with localcontext() as ctx:
            ctx.prec = 1
            self.assertEqual(self.service.execute(job_id)["state"], "valid_draft")
        evidence = self.service.view(job_id, include_evidence=True)
        self.assertIn('"budget_ceiling_usd":"5.50"', evidence["attempts"][0]["intent"]["request"]["system_message"])

    def test_invalid_brief_is_retained_with_zero_attempts_and_replayable_rejection(self):
        self.brief.pop("genre")
        job_id = self.job()
        value = self.service.execute(job_id)
        self.assertEqual(value["state"], "invalid_request")
        self.assertEqual(value["attempts"], [])
        self.assertIn("BRIEF_FIELDS", [i["code"] for i in value["result"]["director_result"]["issues"]])
        self.assertEqual(self.service.execute(job_id), value)

    def test_flag_disabled_preserves_existing_journal_and_does_not_initialize_fresh_family(self):
        self.service.execute(self.job()); before = self.counts()
        self.studio.v3_director_journal_enabled = False
        self.assertEqual(self.call("/api/v3/director/jobs")[0], 404)
        self.assertEqual(self.counts(), before)
        fresh = Store(Path(self.temp.name) / "disabled")
        with patch.dict(os.environ, {"CUTLINE_V3_DIRECTOR_JOURNAL": "0"}):
            self.studio = Studio(fresh, "director-fixture-only")
        self.assertEqual(self.call("/api/v3/director/jobs")[0], 404)
        with fresh.tx(False) as cx:
            self.assertIsNone(cx.execute("SELECT name FROM sqlite_master WHERE name GLOB 'v3_director_*'").fetchone())

    def test_cross_workspace_evidence_and_source_revision_are_unavailable(self):
        job_id = self.job()
        other = self.studio.workspaces.create("Independent director workspace")
        self.cookie = "reelfurnace-workspace=" + other
        self.scope = other
        self.assertEqual(self.call("/api/v3/director/jobs/" + job_id + "/evidence")[0], 404)
        code, _, value = self.call("/api/v3/director/jobs", data={"api_version": API_VERSION, **self.payload()})
        self.assertEqual(code, 404, value)
        self.assertNotIn(self.sources[0]["text"], canonical(value))

    def test_observer_storage_failure_stops_correction_and_preserves_received_response(self):
        job_id = self.job(responses=["bad", self.raw])
        original = director.plan_draft
        def interrupted(*args, **kw):
            kw["attempt_observer"] = lambda *unused: (_ for _ in ()).throw(OSError("test storage unavailable"))
            return original(*args, **kw)
        with patch.object(director, "plan_draft", interrupted), patch.object(OfflineImportedResponses, "__call__", autospec=True, side_effect=lambda src, req: src.responses[req.attempt-1]) as callback:
            with self.assertRaises(OSError):
                self.service.execute(job_id)
            self.assertEqual(callback.call_count, 1)
        counts = self.counts()
        self.assertEqual(counts["v3_director_responses"], 1)
        self.assertEqual(counts["v3_director_assessments"], 0)
        self.assertEqual(self.service.execute(job_id)["state"], "valid_draft")
        self.assertEqual(self.counts()["v3_director_intents"], 2)


if __name__ == "__main__":
    unittest.main()
