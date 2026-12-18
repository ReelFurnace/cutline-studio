"""Existing enrolled offline WSGI seam: no scoped domain mutations, not a cold SQLite proof."""
import copy
import json
import os
import unittest
from unittest.mock import patch

from cutline.v3.api import API_VERSION
from cutline.v3.director_duration_proposal import PATH
from cutline.v3.execution import canonical
import test_v3_director_journal as fixtures


class PrivateDirectorDurationProposal(unittest.TestCase):
    def setUp(self):
        fixtures.DirectorJournalTests.setUp(self)

    call = fixtures.DirectorJournalTests.call
    counts = fixtures.DirectorJournalTests.counts
    context = fixtures.DirectorJournalTests.context
    payload = fixtures.DirectorJournalTests.payload
    job = fixtures.DirectorJournalTests.job

    def request_body(self):
        bounds = self.brief["duration_policy"]
        return {"api_version": API_VERSION,
                "duration_intent": {"schema_version": "cutline.duration-intent.v1",
                                    "minimum_frames": bounds["minimum_frames"], "preferred_frames": None},
                "maximum_frames": bounds["maximum_frames"],
                "brief": {k: v for k, v in self.brief.items() if k != "duration_policy"},
                "sources": self.sources, "response": self.raw, "quote_ceiling_cents": 507}

    def enroll(self):
        with patch.dict(os.environ, {"CUTLINE_V3_REVIEW_UI": "1"}):
            self.studio = type(self.studio)(self.legacy, "director-fixture-only")
        self.assertTrue(self.studio.v3_export_technical_status_enabled)

    def logical_snapshot(self):
        # Disposable fixture only. Snapshot exact row values and retained
        # evidence, not just cardinality; this is not a physical DB/WAL test.
        fixed = {"all_exposure", "budget_records", "account_suggestion_spend", "runs", "steps"}
        with self.legacy.tx(False) as cx:
            schema = [tuple(row) for row in cx.execute(
                "SELECT type,name,sql FROM sqlite_master WHERE type IN ('table','view') ORDER BY name")
                if row["name"].startswith("v3_") or row["name"] in fixed]
            self.assertTrue(fixed <= {row[1] for row in schema})
            rows = {}
            for _, name, _ in schema:
                self.assertRegex(name, r"^[a-z0-9_]+$")
                rows[name] = sorted((tuple(row) for row in cx.execute(f'SELECT * FROM "{name}"')), key=repr)
            return schema, rows

    def test_opted_in_response_keeps_authored_preference_null_and_rereads_exact_bytes(self):
        self.enroll()
        original = self.service.execute(self.job())
        self.assertEqual(original["state"], "valid_draft", original)
        self.assertEqual(self.call("/api/v3/director/jobs")[0], 200)  # Qualify warm stock routing.
        body = self.request_body()
        before = self.logical_snapshot()
        status, headers, view = self.call(PATH, data=body)
        self.assertEqual(status, 200, view)
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        bounds = self.case["candidate"]["manifest"]["duration_policy"]
        planned = self.case["candidate"]["manifest"]["timeline"]["duration_frames"]
        self.assertEqual(view, {"api_version": API_VERSION, "scope": {"account_id": "owner", "workspace_id": "default"},
            "schema_version": "cutline.director-duration-proposal.v1", "requested_preferred_frames": None,
            "proposed_preferred_frames": bounds["target_frames"], "planned_frames": planned, "fps": 30,
            "preview_digest": view["preview_digest"], "length_adopted": False, "provider_dispatch_authorized": False})
        self.assertRegex(view["preview_digest"], r"^[0-9a-f]{64}$")
        exact = self.call(PATH, data=body)
        self.assertEqual(exact[2], view)
        spaced = self.call(PATH, data={**body, "response": body["response"] + " "})
        self.assertEqual(spaced[0], 200, spaced[2])
        self.assertNotEqual(spaced[2]["preview_digest"], view["preview_digest"])
        self.assertEqual(self.logical_snapshot(), before)
        reread = self.service.view(original["job_id"])
        self.assertEqual(reread, original)

    def test_invalid_or_changed_duration_never_supplies_a_proposed_value(self):
        self.enroll()
        body = self.request_body()
        absent = copy.deepcopy(self.case["candidate"])
        del absent["manifest"]["duration_policy"]["target_frames"]
        changed = copy.deepcopy(self.case["candidate"])
        changed["manifest"]["duration_policy"]["maximum_frames"] -= 1
        bounds = {**body["duration_intent"]}
        unset = {k: v for k, v in bounds.items() if k != "preferred_frames"}
        bad = [
            ({**body, "response": canonical(absent)}, 422, "DURATION_NO_COMPATIBLE_PROPOSAL"),
            ({**body, "response": canonical(changed)}, 422, "DURATION_CHANGED_BOUNDS"),
            ({**body, "duration_intent": unset}, 400, "INTENT_FIELDS"),
            ({**body, "duration_intent": {**bounds, "preferred_frames": 0}}, 400, "INVALID_FRAMES"),
            ({**body, "duration_intent": {**bounds, "preferred_frames": 450}}, 400, "DURATION_PREFERENCE_SET"),
        ]
        before = self.counts()
        for data, code, reason in bad:
            with self.subTest(reason=reason):
                status, _, view = self.call(PATH, data=data)
                self.assertEqual((status, view["code"]), (code, reason))
                self.assertNotIn("proposed_preferred_frames", view)
        self.assertEqual(self.counts(), before)

    def test_preview_does_not_grant_scope_or_runtime_eligibility(self):
        body = self.request_body()
        before = self.counts()
        self.assertEqual(self.call(PATH, data=body)[0], 404)
        self.enroll()
        self.assertEqual(self.call(PATH, data=body, authenticated=False)[0], 401)
        self.assertEqual(self.call(PATH, data=body, headers={"HTTP_X_CUTLINE_REVIEW_SCOPE": "owner/else"})[0], 409)
        for pref in ("v3_director_journal_enabled", "v3_review_ui_enabled"):
            with patch.object(self.studio, pref, False):
                self.assertEqual(self.call(PATH, data=body)[0], 404)
        with patch.object(self.studio.accounts, "public_signup", True):
            self.assertEqual(self.call(PATH, data=body, headers={"HTTP_ORIGIN": self.studio.accounts.origin,
                "HTTP_X_CUTLINE_WORKSPACE": "owner/default"})[0], 404)
        self.assertEqual(self.counts(), before)
