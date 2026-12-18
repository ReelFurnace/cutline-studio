"""Private handoff is GET-only and bound to the existing real Studio identity."""
import json
import os
import shutil
import subprocess
import unittest
from unittest.mock import patch

from cutline.server import Studio
import test_v3_director_execution as fixtures


class PrivatePlanHandoff(fixtures.BridgeFixture, unittest.TestCase):
    def setUp(self):
        fixtures.fixtures.DirectorJournalTests.setUp(self)
        with patch.dict(os.environ, {"CUTLINE_V3_REVIEW_UI": "1"}):
            self.studio = Studio(self.legacy, "director-fixture-only")
        self.setup_bridge()

    def test_genuine_eligibility_is_read_only_and_scope_exact(self):
        path = "/api/v3/director/create-brief-handoff"
        before = self.counts()
        response = self.call(path)
        self.assertEqual(response["status"], 200)
        self.assertEqual(json.loads(response["body"]), {
            "version": 1, "eligible": True, "account_id": "owner", "workspace_id": "default"})
        self.assertEqual(response["headers"]["Cache-Control"], "private, no-store")
        self.assertEqual(response["headers"]["X-Cutline-Review-Scope"], "owner/default")
        self.assertIn('id="create-brief-handoff" hidden', self.call("/create")["body"])
        self.assertIn('id="director-create-handoff" class="notice" hidden', self.call("/director")["body"])
        self.assertEqual(self.call(path, headers={"X-Cutline-Review-Scope": ""})["status"], 409)
        self.assertEqual(self.call(path, authenticated=False)["status"], 401)
        self.assertEqual(self.call(path, method="POST")["status"], 404)
        other = self.studio.workspaces.create("Fixture alternate")
        with patch.object(self, "cookie", "reelfurnace-workspace=" + other):
            self.assertEqual(self.call(path)["status"], 409)
            self.assertEqual(self.call(path, headers={"X-Cutline-Workspace": other,
                "X-Cutline-Review-Scope": "owner/" + other})["status"], 200)
        self.assertEqual(self.counts(), before)

    def test_disabled_journal_does_not_advertise_a_private_handoff(self):
        with patch.object(self.studio, "v3_director_journal_enabled", False):
            self.assertEqual(self.call("/api/v3/director/create-brief-handoff")["status"], 404)
            self.assertNotIn('href="/director"', self.call("/create")["body"])
            self.assertEqual(self.call("/director")["status"], 404)

    def test_production_public_and_partial_startup_remain_ineligible(self):
        for mode, guard, scope in (
            ("live startup", patch.dict(os.environ, {"CUTLINE_ENABLE_LIVE": "1"}), "default"),
            ("public studio", patch.object(self.studio.accounts, "public_signup", True), "owner/default"),
            ("private Review disabled", patch.object(self.studio, "v3_review_ui_enabled", False), "default"),
        ):
            with self.subTest(mode=mode), guard:
                outcome = self.call("/api/v3/director/create-brief-handoff",
                                    headers={"X-Cutline-Workspace": scope})
                self.assertEqual(outcome["status"], 404, outcome)

    @unittest.skipUnless(shutil.which("node"), "Node is required for the plan handoff harness")
    def test_tab_scope_expiry_and_single_use_claim(self):
        subprocess.run(["node", "tests/private-plan-handoff.cjs"], check=True, timeout=20)
