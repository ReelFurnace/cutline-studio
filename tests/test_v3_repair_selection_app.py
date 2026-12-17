"""Hosted WSGI tests of the real offline selection boundary; no provider calls."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import patch
from uuid import uuid4

from cutline.db import Conflict, Store
from cutline.server import Studio
from cutline.v3.api import API_VERSION
from cutline.v3.assets import AssetStore
from cutline.v3.continuity import ContinuityService, ReviewPrincipal
from cutline.v3.continuity_repair import ContinuityRepairService
from cutline.v3.execution import TrustedScope
from cutline.v3.repair_selection_journal import EMPTY_SELECTION_VERSION
from cutline.v3.review_service import ReviewService
from cutline.v3.store import V3Store
from tools.v3_render_fixture import fixture_manifest
import test_v3_continuity as continuity_fixtures
import test_v3_continuity_repair as repair_fixtures
import test_v3_review_service as review_fixtures
import test_v3_routes as app_fixtures


class RepairSelectionAppTests(unittest.TestCase):
    call = app_fixtures.V3Routes.call
    bind = repair_fixtures.ContinuityRepairTests.bind
    capture = repair_fixtures.ContinuityRepairTests.capture
    assert_uncharged = repair_fixtures.ContinuityRepairTests.assert_uncharged

    def setUp(self):
        self.temp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", {"CUTLINE_V3_OFFLINE": "1",
            "CUTLINE_V3_REPAIR_SELECTION": "1"}, clear=True))
        self.no_socket = self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))
        self.legacy = Store(Path(self.temp) / "studio")
        self.studio = Studio(self.legacy, "local-offline-fixture")
        self.auth = self.studio.credential
        self.scope = TrustedScope("owner", "default")
        self.store = V3Store(self.legacy, self.scope)
        self.assets = AssetStore(self.store)
        self.service = ContinuityService(self.store)
        self.repair = ContinuityRepairService(self.service)
        self.principal = ReviewPrincipal(self.scope, "test-offline-reviewer", "fixture-review-v1")
        self.bible = self.service.publish_bible("story_entities", continuity_fixtures.entity_records(),
                                               principal=self.principal)
        self.previous = self.bind(fixture_manifest(2), ())
        self.run_id = self.capture(self.previous)
        self.review = self.submit_review(self.run_id)
        self.path = f"/api/v3/runs/{self.run_id}/repair-selection"
        draft = fixture_manifest(2)
        draft["shots"][0]["prompt"] += " Change the framing."
        self.proposed = self.bind(draft, ())
        lineage = self.repair.register_lineage(source_binding=self.previous.asset.revision_id,
            source_run=self.run_id, target_binding=self.proposed.asset.revision_id, principal=self.principal)
        self.impact = self.repair.save_impact(previous_binding=self.previous.asset.revision_id,
            proposed_binding=self.proposed.asset.revision_id, proposed_lineage=lineage.revision_id)

    def submit_review(self, run_id):
        history = ReviewService(self.store)
        session = history.create_session(run_id, {"request_id": "offline-repair-review"})
        return history.submit(run_id, session["session_id"],
            review_fixtures.ReviewServiceTests.ratings(self, session))

    def selection(self, expected=None):
        return {"api_version": API_VERSION, "action": "select", "repair_revision": self.impact.revision_id,
                "session_id": self.review["session_id"], "expected_version": (
                    asdict(EMPTY_SELECTION_VERSION) if expected is None else expected)}

    def counts(self):
        with self.store.tx(False) as cx:
            names = cx.execute("SELECT name FROM sqlite_schema WHERE type='table' "
                               "AND name GLOB 'v3_repair_selection_*' ORDER BY name").fetchall()
            return {name: cx.execute("SELECT count(*) FROM " + name).fetchone()[0] for name, in names}

    def assert_selection(self, response, state, *, generation):
        status, headers, value = response
        self.assertEqual(status, 200, value)
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        self.assertEqual(value["status"], state)
        self.assertEqual(value["version"]["generation"], generation)
        self.assertFalse(value["provider_dispatch_authorized"])
        self.assertFalse(value["quality_accepted"])
        self.assertEqual(value["current_creative_status"], "inconclusive")
        return value

    def test_real_selection_restart_hold_clear_and_preserved_review(self):
        empty = self.assert_selection(self.call(self.path), "empty", generation=0)
        self.assertFalse(self.counts())
        old_review_path = f"/api/v3/runs/{self.run_id}/review-sessions/{self.review['session_id']}"
        _, _, before = self.call(old_review_path)
        selected = self.assert_selection(self.call(self.path, data=self.selection(empty["version"])),
                                         "selected", generation=1)
        self.assertEqual(selected["impact"]["affected_shots"], ["shot_0"])
        self.assertEqual(selected["impact"]["unchanged_shots"], ["shot_1"])
        self.assertTrue(selected["impact"]["export_reassessment_required"])
        self.assertEqual(selected["selection"]["previous"]["decision_id"], self.review["review"]["id"])
        self.studio = Studio(Store(self.legacy.root, require_existing=True), "local-offline-fixture")
        self.assertEqual(self.assert_selection(self.call(self.path), "selected", generation=1), selected)
        self.assertEqual(self.call(old_review_path)[2], before)
        export = self.assets.get(selected["selection"]["previous"]["export_revision_id"])
        file = self.assets.path(export, verify=True)
        original_bytes = file.read_bytes()
        file.write_bytes(b"Hosted fixture corruption")
        held = self.assert_selection(self.call(self.path), "held", generation=1)
        self.assertIsNone(held["impact"])
        self.assertEqual(held["version"], selected["version"])
        cleared = self.assert_selection(self.call(self.path, data={"api_version": API_VERSION, "action": "clear",
            "expected_version": selected["version"]}), "cleared", generation=2)
        self.assertEqual(self.call(self.path, data=self.selection(empty["version"]))[2]["code"],
                         "REPAIR_SELECTION_STALE")
        file.write_bytes(original_bytes)
        self.assertEqual(self.call(old_review_path)[2], before)
        self.assertEqual(self.assert_selection(self.call(self.path), "cleared", generation=2), cleared)
        self.assert_uncharged()

    def test_wsgi_authority_guards_and_same_manifest_other_run(self):
        self.assertEqual(self.call(self.path, headers={"HTTP_AUTHORIZATION": ""})[0], 401)
        self.assertEqual(self.call(self.path, scope="other")[0], 409)
        other_workspace = self.studio.workspaces.create("Separate offline workspace")
        cookie = self.studio.workspaces.cookie(other_workspace).split(";", 1)[0]
        self.assertEqual(self.call(self.path, scope=other_workspace, cookie=cookie)[0], 404)
        self.assertEqual(self.call(self.path, data=self.selection(),
                                   headers={"HTTP_ORIGIN": "https://other.invalid"})[0], 403)
        self.assertEqual(self.call(self.path, data={**self.selection(), "principal_id": "forged"})[0], 400)
        self.assertEqual(self.call(self.path.replace(self.run_id, str(uuid4())), data=self.selection())[0], 404)
        other_run = self.capture(self.previous, request_id="same-manifest-does-not-prove-lineage")
        other = self.submit_review(other_run)
        self.assertEqual(other["binding"]["manifest_sha256"], self.review["binding"]["manifest_sha256"])
        self.assertEqual(self.call(self.path.replace(self.run_id, other_run), data={**self.selection(),
            "session_id": other["session_id"]})[0], 409)
        no_lineage = self.repair.save_impact(previous_binding=self.previous.asset.revision_id,
                                             proposed_binding=self.proposed.asset.revision_id)
        self.assertEqual(self.call(self.path, data={**self.selection(), "repair_revision": no_lineage.revision_id})[0], 409)
        with patch.dict("os.environ", {"CUTLINE_ENABLE_LIVE": "1"}):
            self.assertEqual(self.call(self.path)[0], 404)
        self.studio.v3_repair_selection_enabled = False
        self.assertEqual(self.call(self.path)[0], 404)
        self.assertFalse(self.counts())
        self.assert_uncharged()

    def test_competing_owner_requests_publish_only_one_event_and_stale_ack_cannot_replay(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = tuple(pool.map(lambda _: self.call(self.path, data=self.selection()), range(2)))
        self.assertEqual(sorted([first[0], second[0]]), [200, 409])
        self.assertEqual(self.counts()["v3_repair_selection_events"], 1)
        self.assert_selection(self.call(self.path), "selected", generation=1)
        self.assertEqual(self.call(self.path, data=self.selection())[2]["code"], "REPAIR_SELECTION_STALE")
        self.assert_uncharged()

    def test_failure_after_real_append_rolls_back_schema_head_and_event(self):
        import cutline.v3.repair_selection_service as service
        original = service.append
        def fail_after_append(*args):
            original(*args)
            raise sqlite3.OperationalError("synthetic fault before commit")
        with patch.object(service, "append", side_effect=fail_after_append):
            self.assertEqual(self.call(self.path, data=self.selection())[0], 503)
        self.assertFalse(self.counts())
        self.assert_selection(self.call(self.path, data=self.selection()), "selected", generation=1)
        self.assert_uncharged()

    def test_transaction_shares_exact_reader_and_refuses_nested_writer(self):
        with self.store.tx(share_reads=True) as root:
            with self.store.tx(False) as child:
                self.assertIs(child, root)
            with self.assertRaises(Conflict):
                with self.store.tx():
                    self.fail("A nested writer was admitted")
        with self.store.tx(False) as reopened:
            self.assertIsNot(reopened, root)
