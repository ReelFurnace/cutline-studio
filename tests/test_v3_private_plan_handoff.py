"""Private handoff is GET-only and bound to the existing real Studio identity."""
import json
import os
import shutil
import subprocess
import unittest
from unittest.mock import patch

import test_v3_director_execution as fixtures


class PrivatePlanHandoff(fixtures.BridgeFixture, unittest.TestCase):
    def setUp(self):
        fixtures.fixtures.DirectorJournalTests.setUp(self)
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
        self.assertIn('name="create-brief-handoff" content="default"', self.call("/create")["body"])
        self.assertIn('name="director-create-handoff" content="private-offline-v1"', self.call("/director")["body"])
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
            self.assertNotIn('name="create-brief-handoff"', self.call("/create")["body"])
            self.assertEqual(self.call("/director")["status"], 404)

    def test_production_and_public_surfaces_do_not_advertise_handoff(self):
        for mode, guard in (("live startup", patch.dict(os.environ, {"CUTLINE_ENABLE_LIVE": "1"})),
                            ("public studio", patch.object(self.studio.accounts, "public_signup", True))):
            with self.subTest(mode=mode), guard:
                self.assertEqual(self.call("/api/v3/director/create-brief-handoff")["status"], 404)
                self.assertNotIn('name="create-brief-handoff"', self.call("/create")["body"])
                self.assertNotIn('name="director-create-handoff"', self.call("/director")["body"])

    @unittest.skipUnless(shutil.which("node"), "Node is required for the plan handoff harness")
    def test_tab_scope_expiry_and_single_use_claim(self):
        subprocess.run(["node", "tests/private-plan-handoff.cjs"], check=True, timeout=20)
