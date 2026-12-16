"""Offline hosted fixtures; authenticated synthetic reports are not human grades."""
from dataclasses import replace
import unittest

from cutline.db import Store
from cutline.v3.continuity import ContinuityService
from cutline.v3.continuity_repair import ContinuityRepairService
from cutline.v3.continuity_review_projection import (
    HistoricalReviewPin, SelectedRepairReview, project_repair_review,
)
from cutline.v3.execution import digest_json
from cutline.v3.review_service import ReviewService
from cutline.v3.store import V3Store
from tools.v3_render_fixture import fixture_manifest
import test_v3_continuity as story_fixtures
import test_v3_continuity_repair as fixtures
import test_v3_review_service as review_fixtures


class RepairReviewProjectionTests(unittest.TestCase):
    image = fixtures.ContinuityRepairTests.image
    review = fixtures.ContinuityRepairTests.review
    populate = fixtures.ContinuityRepairTests.populate
    capture = fixtures.ContinuityRepairTests.capture
    bind = fixtures.ContinuityRepairTests.bind
    parse_hold = fixtures.ContinuityRepairTests.parse_hold
    assert_uncharged = fixtures.ContinuityRepairTests.assert_uncharged

    def setUp(self):
        fixtures.ContinuityRepairTests.setUp(self)
        self.history_service = ReviewService(self.store)
        self.populate()
        self.previous = self.bind(fixture_manifest(2), ())
        self.run_id = self.capture(self.previous)
        self.prior = self.submit_review(self.run_id)
        binding, decision = self.prior["binding"], self.prior["review"]
        export = binding["artifacts"]["_render"]
        self.pin = HistoricalReviewPin(self.run_id, self.prior["session_id"], decision["id"],
            digest_json(binding), digest_json(decision), export["revision_id"], export["sha256"])

    def submit_review(self, run_id):
        session = self.history_service.create_session(run_id, {"request_id": "projection-session"})
        ratings = review_fixtures.ReviewServiceTests.ratings(self, session)
        return self.history_service.submit(run_id, session["session_id"], ratings)

    def select(self, proposed):
        impact = self.repair.save_impact(previous_binding=self.previous.asset.revision_id,
                                         proposed_binding=proposed.asset.revision_id)
        report = self.repair.read_impact(impact.revision_id)
        return SelectedRepairReview(impact.revision_id, report["repair_set_digest"],
                                    proposed.asset.revision_id, None, self.pin)

    def project(self, selection):
        return project_repair_review(self.repair, self.history_service, selected=selection)

    def attempts(self):
        with self.store.tx(False) as cx:
            return [tuple(row) for row in cx.execute(
                "SELECT * FROM v3_attempts WHERE run_id=? ORDER BY rowid", (self.run_id,))]

    def test_export_reassessment_and_restart_preserve_exact_historical_review(self):
        active = fixture_manifest(2)
        active["shots"][0]["prompt"] += " Use the newly selected angle."
        selection = self.select(self.bind(active, ()))
        original_history = self.history_service.history(self.run_id)
        original_attempts = self.attempts()
        projection = self.project(selection)
        self.assertEqual(projection.status, "reassessment_required")
        self.assertEqual(projection.affected_shots, ("shot_0",))
        self.assertEqual(projection.historical, self.pin)
        self.assertEqual(projection.historical_creative_status,
                         self.prior["review"]["decision"]["creative_status"])
        self.assertEqual(projection.current_creative_status, "inconclusive")
        self.assertFalse(projection.quality_accepted)
        self.assertFalse(projection.provider_dispatch_authorized)
        reopened = V3Store(Store(self.legacy.root, require_existing=True), self.scope, initialize=False)
        second = project_repair_review(ContinuityRepairService(ContinuityService(reopened)),
                                       ReviewService(reopened), selected=selection)
        self.assertEqual(second, projection)
        self.assertEqual(self.history_service.history(self.run_id), original_history)
        self.assertEqual(self.attempts(), original_attempts)
        self.assertEqual(self.store.artifact_for_run(self.run_id, "_render"), self.pin.export_revision_id)
        self.assets.path(self.assets.get(self.pin.export_revision_id), verify=True)
        self.assert_uncharged()

    def test_selection_refuses_same_manifest_run_or_review_and_no_change_never_upgrades(self):
        selection = self.select(self.previous)
        self.assertEqual(self.project(selection).status, "no_continuity_change_detected")
        self.assertFalse(self.project(selection).quality_accepted)
        alternate = self.capture(self.previous, request_id="separate-execution")
        other = self.submit_review(alternate)
        self.assertEqual(other["binding"]["manifest_sha256"], self.prior["binding"]["manifest_sha256"])
        self.parse_hold("REPAIR_REVIEW_PIN_MISMATCH", lambda: self.project(replace(selection,
            previous=replace(self.pin, run_id=alternate, session_id=other["session_id"]))))
        self.parse_hold("REPAIR_REVIEW_PIN_MISMATCH", lambda: self.project(replace(selection,
            previous=replace(self.pin, export_revision_id=other["binding"]["artifacts"]["_render"]["revision_id"]))))
        self.parse_hold("REPAIR_PLAN_CHANGED", lambda: self.project(replace(selection, repair_set_digest="f" * 64)))
        other_handle = V3Store(Store(self.legacy.root, require_existing=True), self.scope, initialize=False)
        self.parse_hold("TRUSTED_SCOPE_REQUIRED", lambda: project_repair_review(
            self.repair, ReviewService(other_handle), selected=selection))
        self.assert_uncharged()

    def test_export_policy_only_change_holds_and_corrupt_old_media_never_substitutes(self):
        active = fixture_manifest(2, minimum_frames=450)
        selection = self.select(self.bind(active, ()))
        observed = self.project(selection)
        self.assertEqual(observed.status, "reassessment_required")
        self.assertEqual(observed.affected_shots, ())
        proposed = self.bind(story_fixtures.story(), tuple(item.revision_id for item in self.approvals.values()))
        rights_sensitive = self.select(proposed)
        self.assertEqual(self.project(rights_sensitive).status, "reassessment_required")
        self.service.withdraw_reference(self.approvals["alice_and_cup"].revision_id,
            principal=self.principal, statement="Fixture approval withdrawn before reprojection.")
        self.parse_hold("REFERENCE_APPROVAL_SUPERSEDED", lambda: self.project(rights_sensitive))
        render = self.assets.get(self.pin.export_revision_id)
        self.assets.path(render, verify=True).unlink()
        self.parse_hold("REPAIR_REVIEW_UNAVAILABLE", lambda: self.project(selection))
        self.assertEqual(self.history_service.history(self.run_id)["sessions"][0]["review_id"], self.pin.decision_id)
        self.assert_uncharged()
