"""Real authenticated WSGI responses drive the repository's bounded DOM harness.

This tests save recovery and scope boundaries, not browser rendering, keyboard
hardware, visual quality or human creative acceptance. All records are isolated
software fixtures; no HTTP server, network, provider or external credential.
"""
import json
import os
import selectors
import shutil
import subprocess
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cutline.v3.execution import canonical
from cutline.v3.store import V3Store
import test_v3_director_execution as fixtures


@unittest.skipUnless(shutil.which("node"), "Node required for the DOM harness")
class DirectorReviewUI(fixtures.BridgeFixture, unittest.TestCase):
    def setUp(self):
        fixtures.fixtures.DirectorJournalTests.setUp(self)
        self.setup_bridge()

    def dom(self, scenario, initial_job=""):
        child = subprocess.Popen(["node", "tests/director-ui.cjs", scenario, initial_job],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        requests, buffered, completed, changed_account = [], b"", False, False
        deadline = time.monotonic() + 40
        selector = selectors.DefaultSelector(); selector.register(child.stdout, selectors.EVENT_READ)
        failure_patch = None
        active_workspace_cookie = None
        try:
            while child.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.fail("DOM/WSGI fixture exceeded its bounded execution time")
                if b"\n" not in buffered:
                    if not selector.select(min(remaining, 0.5)):
                        continue
                    block = os.read(child.stdout.fileno(), 65536)
                    if not block:
                        break
                    buffered += block
                    if b"\n" not in buffered:
                        continue
                raw, buffered = buffered.split(b"\n", 1)
                message = json.loads(raw)
                if message.get("done"):
                    completed = True
                    continue
                if "control" in message:
                    kind = message["control"]
                    payload = {}
                    if kind == "fixture":
                        payload = self.case
                    elif kind == "selection":
                        payload = {"job": self.job_id, "plan": self.plan["plan_id"], "run": self.parent,
                            "lengths": self.edits["cases"]["suspense_door_30"]["video_frames"]}
                    elif kind == "counts":
                        with self.store.tx(False) as cx:
                            payload = {name: cx.execute("SELECT count(*) FROM " + table).fetchone()[0] for name, table in
                                (("contexts", "v3_director_contexts"), ("jobs", "v3_director_jobs"), ("plans", "v3_plan_lineage_plans"),
                                 ("admissions", "v3_plan_lineage_admissions"), ("runs", "v3_runs"), ("money", "budget_records"))}
                            payload["edits"] = cx.execute("SELECT count(*) FROM v3_plan_lineage_edits").fetchone()[0]
                    elif kind == "disable_feature":
                        self.studio.v3_director_journal_enabled = False
                    elif kind == "enable_feature":
                        self.studio.v3_director_journal_enabled = True
                    elif kind == "switch_account_header":
                        # Exercise full authenticated identity mismatch, even
                        # though workspace's visible name remains default.
                        changed_account = True
                    elif kind == "switch_real_workspace":
                        workspace = self.studio.workspaces.create("Synthetic alternate Director workspace")
                        active_workspace_cookie = "reelfurnace-workspace=" + workspace
                    elif kind == "restore_real_workspace":
                        active_workspace_cookie = None
                    elif kind == "rollback_next_admission":
                        from cutline.db import Conflict
                        failure_patch = patch.object(V3Store, "_event", side_effect=Conflict("Fixture transaction refused before commit"))
                        failure_patch.start()
                    elif kind == "clear_admission_failure":
                        if failure_patch:
                            failure_patch.stop(); failure_patch = None
                    else:
                        self.fail("Unsupported isolated DOM control: " + kind)
                    response = {"status": 200, "headers": {}, "body": json.dumps(payload)}
                else:
                    requests.append(message)
                    headers = dict(message.get("headers") or {})
                    if active_workspace_cookie is not None:
                        headers["Cookie"] = active_workspace_cookie
                    response = self.call(message["path"], method=message.get("method", "GET"),
                                         body=message.get("body"), headers=headers)
                    if changed_account and 200 <= response["status"] < 300:
                        response["headers"]["X-Cutline-Review-Scope"] = "different-account/default"
                child.stdin.write(json.dumps({"id": message["id"], **response}) + "\n"); child.stdin.flush()
            child.wait(timeout=3)
            stderr = child.stderr.read()
            self.assertEqual(child.returncode, 0, stderr)
            self.assertTrue(completed, "The DOM harness did not confirm completion: " + stderr)
        finally:
            if failure_patch: failure_patch.stop()
            selector.close()
            if child.poll() is None:
                child.kill(); child.wait(timeout=3)
            for stream in (child.stdin, child.stdout, child.stderr): stream.close()
        return requests

    def test_unrecognised_success_response_cannot_enable_actions(self):
        for scenario in ("future_envelope", "absent_envelope"):
            with self.subTest(scenario=scenario):
                self.assertFalse(any(r.get("method") == "POST" for r in self.dom(scenario)))

    def test_import_renders_real_variable_plan_source_and_narration_choices(self):
        self.dom("import_review")

    def test_saved_prism_compare_narration_with_sources_without_granting_approval(self):
        packet = json.loads((Path(__file__).parent / "fixtures/v3_director/prism-claims-v1.json").read_text())
        self.assertEqual(packet["version"], "prism-claims-v1")
        self.assertEqual(self.case["id"], packet["base_case"])
        self.brief["brief"] = packet["brief"]
        self.sources = packet["sources"]
        context = self.context()
        candidate = self.case["candidate"]
        candidate["claims"] = packet["claims"]
        candidate["manifest"]["shots"][2]["prompt"] = packet["comparison_shot"]
        original = packet["narration"]
        self.assertEqual(original.count(packet["control_line"]), 1)
        reversed_line = original.replace(packet["control_line"], packet["contradiction"])
        prompts, responses = [], []
        for scenario, narration in (("prism_control", original), ("prism_reversed", reversed_line)):
            with self.subTest(scenario=scenario):
                candidate["manifest"]["audio"][0]["text"] = narration
                raw = canonical(candidate)
                job = self.job(context=context, request=scenario, responses=[raw])
                self.assertEqual(self.service.execute(job)["state"], "valid_draft")
                evidence = self.service.view(job, include_evidence=True)
                self.assertEqual(len(evidence["attempts"]), 1)
                attempt = evidence["attempts"][0]
                prompt = attempt["intent"]["request"]
                self.assertEqual(json.loads(prompt["user_message"])["brief"], {**self.brief, "sources": self.sources})
                self.assertEqual(attempt["response"]["text"], raw)
                prompts.append(prompt)
                responses.append(attempt["response"]["sha256"])
                self.assertIn("SOURCE_REVIEW_REQUIRED", evidence["result"]["holds"])
                self.assertFalse(evidence["result"]["execution_binding"]["source_reviewed"])
                self.assertFalse(evidence["provider_dispatch_authorized"])
                self.assertFalse(evidence["production_qualified"])
                self.assertEqual(evidence["provider_requests"], 0)
                counts = self.counts()
                requests = self.dom(scenario, initial_job=job)
                self.assertTrue(all(r["method"] == "GET" for r in requests))
                self.assertEqual(self.service.view(job, include_evidence=True), evidence)
                self.assertEqual(self.counts(), counts)
                self.assertEqual((counts["v3_runs"], counts["budget_records"]), (0, 0))
        self.assertEqual(prompts[0], prompts[1])
        self.assertEqual(prompts[0]["prompt_digest"], packet["director_prompt_sha256"])
        self.assertEqual(responses, [packet["control_response_sha256"], packet["contradiction_response_sha256"]])
        self.assertNotEqual(responses[0], responses[1])

    def test_review_separates_adjacent_speech_silence_and_unlinked_inference(self):
        candidate = self.case["candidate"]
        candidate["claims"][0]["event_ids"] = ["event_1", "event_2"]
        candidate["claims"].append({"id": "guess", "statement": "What might explain the final view?",
                                    "basis": "inference", "event_ids": ["event_4"], "source_ids": []})
        manifest = candidate["manifest"]
        voice, silence = manifest["audio"]
        first, last = manifest["timeline"]["audio"]
        voice.update(text="First passage.", planned_duration_frames=420)
        first.update(duration_frames=420)
        manifest["audio"].insert(1, {**voice, "id": "other", "text": "Next passage.", "planned_duration_frames": 210})
        manifest["timeline"]["audio"].insert(1, {**first, "id": "other_entry", "audio_id": "other",
                                                 "start_frame": 420, "duration_frames": 210})
        silence.update(planned_duration_frames=270)
        last.update(start_frame=630, duration_frames=270)
        self.sources[0]["text"] += " <script>fixture()</script>"
        job = self.ready(responses=[json.dumps(candidate)])
        self.assertTrue(all(r["method"] == "GET" for r in self.dom("adjacent_claims", initial_job=job)))

    def test_saved_rejected_plan_displays_corrective_action_without_another_attempt(self):
        # A normal nonfiction import without a claim map; only its original
        # caller-supplied attempt may exist after the user reopens the review.
        raw = json.dumps({**self.case["candidate"], "claims": []})
        job = self.job(responses=[raw])
        self.assertEqual(self.service.execute(job)["state"], "rejected")
        before = self.service.view(job, include_evidence=True)
        self.assertEqual(before["provider_requests"], 0)
        self.assertEqual(before["attempts"][0]["response"]["text"], raw)
        counts = self.counts()
        requests = self.dom("saved_rejection_action", initial_job=job)
        self.assertTrue(any(r["path"].split("?")[0] == f"/api/v3/director/jobs/{job}/review" for r in requests))
        self.assertTrue(all(r["method"] == "GET" for r in requests))
        self.assertEqual(self.service.view(job, include_evidence=True), before)
        self.assertEqual(self.counts(), counts)
        self.assertEqual((counts["v3_runs"], counts["budget_records"]), (0, 0))

    def test_compiler_hold_explained_without_another_request(self):
        requests = self.dom("compile_hold")
        self.assertFalse(any("/evidence" in req["path"] for req in requests))
        self.assertEqual(self.lineage_counts()["budget_records"], 0)

    def test_duration_import_explains_floor_without_rewriting_the_original_policy(self):
        self.dom("duration_import")

    def test_equal_duration_drafts_show_real_shots_and_non_authorizing_quote_constraints(self):
        from cutline.v3.registry import offline_profiles
        self.assertEqual(tuple(profile.sizes for profile in offline_profiles().values()), (((720, 1280),),))
        response = self.call("/director")
        self.assertEqual(response["status"], 200)
        self.assertIn("720 × 1280 portrait plan using synthetic local media", response["body"])
        self.dom("dynamic_constraints")

    def test_old_form_minimum_is_preserved_but_explicit_opt_out_survives_reload(self):
        self.dom("legacy_minimum")

    def test_lost_source_context_ack_preserves_both_original_stage_identifiers_after_reload(self):
        self.dom("lost_context")

    def test_lost_job_ack_never_replaces_original_body_with_edited_form(self):
        self.dom("lost_job")

    def test_floor_off_lost_context_ack_survives_real_workspace_roundtrip_and_edits(self):
        self.dom("lost_context_floor_off")

    def test_floor_off_lost_job_ack_survives_real_workspace_roundtrip_and_edits(self):
        self.dom("lost_job_floor_off")

    def test_unsupported_manifest_capability_retains_editable_inputs_without_dispatch(self):
        self.dom("unsupported_capability")

    def test_absent_manifest_target_is_not_silently_replaced_by_form_default(self):
        self.dom("absent_manifest_target")

    def test_lost_preview_and_run_acknowledgements_never_duplicate_admission(self):
        self.dom("lost_preview_admission")

    def test_feature_disable_and_reenable_keep_original_pending_save(self):
        self.dom("disabled_pending")

    def test_storage_failure_and_late_scope_responses_cannot_send_or_reveal_another_save(self):
        self.dom("storage_and_scope")

    def test_source_markup_is_text_and_failed_read_preserves_inputs(self):
        self.dom("safe_text_and_read_failure")

    def test_validation_rejection_requires_explicit_revised_request(self):
        self.dom("validation_revision")

    def test_authoritative_nonadmission_is_distinct_from_unknown_conflict(self):
        self.dom("rejected_admission")


@unittest.skipUnless(all(shutil.which(tool) for tool in ("node", "ffmpeg", "ffprobe", "prlimit")), "Node and actual local media tools required")
class DirectorTimingUI(fixtures.BridgeFixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.DirectorLineageMediaTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        cls.template.cleanup()

    setUp = fixtures.DirectorLineageMediaTests.setUp
    dom = DirectorReviewUI.dom

    def test_measured_editor_retains_explicit_decisions_and_original_lineage_across_lost_acks(self):
        self.dom("timing_edit_recovery")


if __name__ == "__main__":
    unittest.main()
