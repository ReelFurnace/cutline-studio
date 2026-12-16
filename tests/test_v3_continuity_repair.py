"""Exercise #90's production binder and local worker, not a paid substitute."""
from fractions import Fraction
import shutil
import unittest
from unittest.mock import patch

from cutline.db import Store
from cutline.v3.continuity import ContinuityService
from cutline.v3.continuity_repair import ContinuityRepairService
from cutline.v3.execution import canonical, compile_execution
from cutline.v3.provider_adapters import ProviderIdentity
from cutline.v3.registry import offline_profiles
from cutline.v3.render import offline_handlers
from cutline.v3.store import V3Store
from cutline.v3.worker import Worker
from tools.v3_render_fixture import fixture_manifest
import test_v3_continuity as fixtures


class ContinuityRepairTests(unittest.TestCase):
    image = fixtures.ContinuityTests.image
    parse_hold = fixtures.ContinuityTests.assertCode
    review = fixtures.ContinuityTests.review
    populate = fixtures.ContinuityTests.populate

    def setUp(self):
        self.no_socket = self.enterContext(patch("socket.socket", side_effect=AssertionError("No network in continuity repair")))
        fixtures.ContinuityTests.setUp(self)
        self.repair = ContinuityRepairService(self.service)

    def review_frame(self, frame, approval_name):
        _, previous = self.service._load(self.approvals[approval_name].revision_id, "reference")
        return self.service.review_reference(self.bible.revision_id, frame.revision_id, principal=self.principal,
            decision="approved", rights_basis="owner_attested", statement="Synthetic fixture images only.",
            evidence_revisions=(self.evidence.revision_id,), subjects=previous["subjects"]).revision_id

    def capture(self, baseline, *, request_id="lineage-source", finish=True):
        self.assertTrue(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "prlimit")))
        compilation = compile_execution(canonical(baseline.manifest), capabilities=offline_profiles(), scope=self.scope)
        self.assertTrue(compilation.valid, compilation.issues)
        rid = self.store.create(compilation.revision, request_id=request_id)
        worker = Worker(self.store, handlers=offline_handlers())
        if finish:
            worker.run_until_idle(rid)
            self.assertEqual(self.store.get_run(rid)["state"], "review")
        else:
            self.assertTrue(worker.tick(rid))
            self.assertIsNotNone(self.store.artifact_for_run(rid, "shot_0"))
        return rid

    def five_shots(self):
        draft = fixtures.story()
        keep_shots = {"shot_0", "shot_1", "shot_2", "shot_4", "shot_5"}
        draft["shots"] = [shot for shot in draft["shots"] if shot["id"] in keep_shots]
        allowed_events = {event for shot in draft["shots"] for event in shot["event_ids"]}
        draft["events"] = [event for event in draft["events"] if event["id"] in allowed_events]
        for scene in draft["scenes"]:
            scene["event_ids"] = [event for event in scene["event_ids"] if event in allowed_events]
        timeline = draft["timeline"]
        timeline["video"] = [entry for entry in timeline["video"] if entry["shot_id"] in keep_shots]
        for index, entry in enumerate(timeline["video"]):
            entry.update(start_frame=index * 90, duration_frames=90)
        timeline["duration_frames"] = timeline["audio"][0]["duration_frames"] = 450
        draft["audio"][0]["planned_duration_frames"] = draft["duration_policy"]["target_frames"] = 450
        draft["shots"][1]["depends_on"] = ["shot_0"]  # Bare ordering dependency; no conditioned media.
        draft["shots"][2]["depends_on"] = ["shot_0"]
        draft["shots"][4]["depends_on"] = ["shot_2"]
        for state in draft["shots"][4]["entity_states"]:
            state["change_reason"] = "The offscreen handoff is intentional."
        return draft

    def bind(self, draft, approvals):
        return self.service.bind(canonical(draft), bible_revision=self.bible.revision_id,
                                 approval_revisions=tuple(approvals))

    def assert_uncharged(self):
        with self.store.tx(False) as cx:
            for table in ("budget_records", "v3_spend_reservations", "account_suggestion_spend"):
                self.assertEqual(cx.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_attempts WHERE receipt IS NOT NULL "
                                        "OR state IN ('dispatching','accepted','uncertain')").fetchone()[0], 0)
        self.no_socket.assert_not_called()

    def test_five_shot_reference_replacement_marks_only_real_transitive_consumers_after_restart(self):
        self.populate()
        baseline = self.bind(fixture_manifest(4), ())
        source_run = self.capture(baseline)
        earlier = self.repair.extract_reference_frame(source_run, shot_id="shot_0", frame_index=6)
        later = self.repair.extract_reference_frame(source_run, shot_id="shot_2", frame_index=12)
        earlier_origin = earlier.metadata["source_frame"]
        self.assertEqual(earlier_origin["asset"]["revision_id"], self.store.artifact_for_run(source_run, "shot_0"))
        self.assertEqual(Fraction(earlier_origin["timestamp_num"], earlier_origin["timestamp_den"]), Fraction(1, 4))
        self.assertEqual(earlier_origin["frame_index"], 6)
        self.parse_hold("FRAME_INDEX", lambda: self.repair.extract_reference_frame(
            source_run, shot_id="shot_0", frame_index=-1))
        self.parse_hold("FRAME_SOURCE_UNAVAILABLE", lambda: self.repair.extract_reference_frame(
            source_run, shot_id="not_a_shot", frame_index=0))
        draft = self.five_shots()
        shared = [self.review_frame(earlier, "bob_portrait"), self.review_frame(later, "bob_and_cup")]
        first_approval = self.approvals["alice_and_cup"]
        previous = self.bind(draft, [first_approval.revision_id, *shared])
        previous_lineage = self.repair.register_lineage(source_binding=baseline.asset.revision_id, source_run=source_run,
            target_binding=previous.asset.revision_id, principal=self.principal)
        self.parse_hold("LINEAGE_SOURCE_MISMATCH", lambda: self.repair.register_lineage(
            source_binding=previous.asset.revision_id, source_run=source_run,
            target_binding=previous.asset.revision_id, principal=self.principal))
        original_export = self.assets.get(self.store.artifact_for_run(source_run, "_render"))
        # Keep the old reference and its previously approved packet for
        # history. A change in rights cannot silently transfer old consent.
        old_bytes = self.assets.path(previous.asset, verify=True).read_bytes()
        _, first = self.service._load(first_approval.revision_id, "reference")
        self.service.withdraw_reference(first_approval.revision_id, principal=self.principal,
                                        statement="Superseded test reference.")
        new_approval = self.review("alice_and_cup_retake", first["subjects"])
        proposed = self.bind(draft, [new_approval.revision_id, *shared])
        proposed_lineage = self.repair.register_lineage(source_binding=baseline.asset.revision_id, source_run=source_run,
            target_binding=proposed.asset.revision_id, principal=self.principal)
        impact = self.repair.save_impact(previous_binding=previous.asset.revision_id,
            proposed_binding=proposed.asset.revision_id, previous_lineage=previous_lineage.revision_id,
            proposed_lineage=proposed_lineage.revision_id)
        reopened = ContinuityRepairService(ContinuityService(
            V3Store(Store(self.legacy.root, require_existing=True), self.scope, initialize=False)))
        snapshot = reopened.read_impact(impact.revision_id)
        report = reopened.verify_impact(impact.revision_id, expected_digest=snapshot["repair_set_digest"],
            proposed_binding=proposed.asset.revision_id, proposed_lineage=proposed_lineage.revision_id)
        self.assertEqual(report, snapshot)
        self.assertEqual(report["directly_changed_shots"], ["shot_0"])
        self.assertEqual(report["affected_shots"], ["shot_0", "shot_2", "shot_5"])
        self.assertEqual(report["unchanged_shots"], ["shot_1", "shot_4"])
        self.assertEqual(report["after"]["shot_2"]["conditioning_parents"], ["shot_0"])
        self.assertEqual(report["after"]["shot_5"]["conditioning_parents"], ["shot_2"])
        self.assertEqual(report["after"]["shot_1"]["conditioning_parents"], [])
        self.assertEqual(report["after"]["shot_2"]["references"][0]["source_frame"], earlier_origin)
        self.assertEqual(report["after"]["shot_5"]["references"][0]["reference"]["sha256"], later.sha256)
        self.assertTrue(report["export_reassessment_required"])
        self.assertEqual(report["quote"], {"status": "unavailable", "reason": "REFERENCE_EXECUTION_UNQUALIFIED", "ceiling_cents": None})
        self.assertIs(report["provider_dispatch_authorized"], False)
        self.assertEqual(self.assets.path(previous.asset, verify=True).read_bytes(), old_bytes)
        self.assertEqual(self.assets.get(self.store.artifact_for_run(source_run, "_render")), original_export)
        self.assets.path(original_export, verify=True)
        self.assertEqual(len(self.store.list_runs()), 1)

        # Same logical shot AND same execution document (even identical PNG
        # pixels) do not make an independently executed run part of this edit.
        other_run = self.capture(baseline, request_id="unrelated-same-shot-name", finish=False)
        changed_lineage = self.repair.register_lineage(source_binding=baseline.asset.revision_id, source_run=other_run,
            target_binding=proposed.asset.revision_id, principal=self.principal)
        self.parse_hold("REPAIR_PLAN_CHANGED", lambda: reopened.verify_impact(
            impact.revision_id, expected_digest=snapshot["repair_set_digest"],
            proposed_binding=proposed.asset.revision_id, proposed_lineage=changed_lineage.revision_id))
        outside = self.repair.extract_reference_frame(other_run, shot_id="shot_0", frame_index=6)
        self.assertEqual(outside.sha256, earlier.sha256)
        self.assertNotEqual(outside.revision_id, earlier.revision_id)
        detached = self.bind(draft, [new_approval.revision_id, self.review_frame(outside, "bob_portrait"), shared[1]])
        self.parse_hold("LINEAGE_TARGET_MISMATCH", lambda: self.repair.save_impact(
            previous_binding=detached.asset.revision_id, proposed_binding=detached.asset.revision_id,
            proposed_lineage=proposed_lineage.revision_id))
        detached_lineage = self.repair.register_lineage(source_binding=baseline.asset.revision_id, source_run=source_run,
            target_binding=detached.asset.revision_id, principal=self.principal)
        detached_evidence = self.repair.save_impact(previous_binding=detached.asset.revision_id,
            proposed_binding=detached.asset.revision_id, previous_lineage=detached_lineage.revision_id,
            proposed_lineage=detached_lineage.revision_id)
        detached_report = self.repair.read_impact(detached_evidence.revision_id)
        self.assertEqual(detached_report["after"]["shot_2"]["conditioning_parents"], [])
        self.assertEqual(detached_report["after"]["shot_2"]["references"][0]["source_frame"]["run_id"], other_run)
        self.assert_uncharged()

    def test_repair_record_refuses_changed_candidate_or_rights_and_keeps_provider_held(self):
        self.populate()
        draft = fixtures.story()
        approvals = tuple(item.revision_id for item in self.approvals.values())
        first = self.bind(draft, approvals)
        draft["shots"][0]["prompt"] += " Maintain continuous motion."
        second = self.bind(draft, approvals)
        d = self.repair.save_impact(previous_binding=first.asset.revision_id, proposed_binding=second.asset.revision_id)
        record = self.repair.read_impact(d.revision_id)
        expected = record["repair_set_digest"]
        fresh_args = (d.revision_id,)
        self.parse_hold("REPAIR_PLAN_CHANGED", lambda: self.repair.verify_impact(*fresh_args,
            expected_digest=expected, proposed_binding=first.asset.revision_id))
        self.parse_hold("REPAIR_PLAN_CHANGED", lambda: self.repair.verify_impact(*fresh_args,
            expected_digest="f" * 64, proposed_binding=second.asset.revision_id))
        identity = ProviderIdentity(self.scope, "fixture-run", "fixture-execution", "video:shot_0",
                                    "fixture-attempt", "fixture-key-version", "fixture-provider-account")
        self.parse_hold("CONDITIONING_ADAPTER_UNIMPLEMENTED", lambda: self.service.prepare_provider_request(
            second.asset.revision_id, shot_id="shot_0", identity=identity))
        approval = self.approvals["alice_and_cup"].revision_id
        self.service.withdraw_reference(approval, principal=self.principal, statement="No longer approved.")
        self.parse_hold("REFERENCE_APPROVAL_SUPERSEDED", lambda: self.repair.verify_impact(*fresh_args,
            expected_digest=expected, proposed_binding=second.asset.revision_id))
        self.assertEqual(self.repair.read_impact(d.revision_id), record)
        self.assertFalse(self.store.list_runs())
        self.assert_uncharged()

    def test_cycle_concurrent_write_and_interruption_do_not_publish_an_impact(self):
        self.populate()
        draft = fixtures.story()
        approvals = tuple(item.revision_id for item in self.approvals.values())
        good = self.bind(draft, approvals)
        draft["shots"][0]["depends_on"] = ["shot_2"]
        draft["shots"][2]["depends_on"] = ["shot_0"]
        self.parse_hold("INVALID_DRAFT_MANIFEST", lambda: self.bind(draft, approvals))
        second = ContinuityRepairService(ContinuityService(self.store))
        self.service.withdraw_reference(self.approvals["alice_adult"].revision_id, principal=self.principal,
                                        statement="An omitted reference was withdrawn.")
        historical_rule = self.service.revalidate(good.asset.revision_id)
        with second.continuity._review_lock():
            self.assertEqual(second._verify_current_binding_locked(good.asset.revision_id), historical_rule)

        def save():
            return second.save_impact(previous_binding=good.asset.revision_id, proposed_binding=good.asset.revision_id)
        with self.service._review_lock():
            self.parse_hold("REFERENCE_REVIEW_BUSY", save)
        with patch.object(second.continuity.assets, "ingest", side_effect=OSError("simulated interruption")):
            self.parse_hold("REFERENCE_AUTHORITY_UNAVAILABLE", save)
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_assets WHERE asset_id='_continuity_repair'").fetchone()[0], 0)
        saved = save()
        data = self.repair.read_impact(saved.revision_id)
        self.assertEqual(data["affected_shots"], [])
        self.assertIs(data["export_reassessment_required"], False)
        self.assert_uncharged()

    def test_unknown_or_cross_scope_graph_revisions_do_not_leave_records(self):
        self.populate()
        original = self.bind(fixtures.story(), [a.revision_id for a in self.approvals.values()])
        other = fixtures.TrustedScope("separate_owner", "default")
        foreign = ContinuityRepairService(ContinuityService(V3Store(Store(self.root / "other"), other)))
        self.parse_hold("CONTINUITY_RECORD_UNAVAILABLE", lambda: foreign.save_impact(
            previous_binding=original.asset.revision_id, proposed_binding=original.asset.revision_id))
        self.parse_hold("CONTINUITY_RECORD_UNAVAILABLE", lambda: self.repair.save_impact(
            previous_binding=original.asset.revision_id, proposed_binding="asset_" + "f" * 32))
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM v3_assets WHERE asset_id='_continuity_repair'").fetchone()[0], 0)
        self.assert_uncharged()
