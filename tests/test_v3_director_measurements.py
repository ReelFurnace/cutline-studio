"""Untrusted planning durations cannot impersonate measured media evidence."""

import copy
import hashlib
import json
import unittest
from unittest.mock import patch

from cutline.v3.director import PROMPT_VERSION, plan_draft, response_json_schema
from cutline.v3.manifest import manifest_json_schema, parse_and_validate_manifest
from test_v3_director import CORPUS, RecordingModel, profiles


class DirectorMeasurementTests(unittest.TestCase):
    def setUp(self):
        self.case = copy.deepcopy(CORPUS["cases"][0])
        self.candidate = self.case["candidate"]
        self.brief = self.case["brief"]
        network = patch("socket.socket", side_effect=AssertionError("No provider traffic in director regression"))
        network.start()
        self.addCleanup(network.stop)

    def run_plan(self, responses, **kwargs):
        model = RecordingModel(responses)
        result = plan_draft(self.brief, model=model, capabilities=profiles(), **kwargs)
        self.assertFalse(result.dispatch_authorized)
        return result, model

    def spoofed_response(self):
        candidate = copy.deepcopy(self.candidate)
        candidate["manifest"]["audio"][0].update(planned_duration_frames=600, measured_duration_frames=720)
        return json.dumps(candidate)

    def test_claimed_measurement_cannot_bypass_planned_duration_correction(self):
        raw = self.spoofed_response()
        seen = []
        result, model = self.run_plan([raw, json.dumps(self.candidate)],
            attempt_observer=lambda request, attempt: seen.append((request, attempt)))
        self.assertEqual(result.outcome, "rejected")
        self.assertIsNone(result.manifest)
        self.assertEqual(result.model_calls, 1)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(len(seen), 1)
        attempt = result.attempts[0]
        self.assertEqual(attempt.raw_response, raw)
        self.assertEqual(attempt.response_digest, hashlib.sha256(raw.encode()).hexdigest())
        self.assertTrue(attempt.response_retained)
        self.assertEqual([issue.code for issue in attempt.issues], ["UNTRUSTED_AUDIO_MEASUREMENT"])
        self.assertEqual(attempt.issues[0].path, "$.manifest.audio[0].measured_duration_frames")
        self.assertEqual(seen[0][1], attempt)

    def test_explicit_correction_uses_original_evidence_and_remains_bounded(self):
        raw = self.spoofed_response()
        corrected = json.dumps(self.candidate)
        result, model = self.run_plan([raw, corrected], max_model_calls=2, correction_limit=1)
        self.assertEqual(result.outcome, "valid_draft", result.to_dict())
        self.assertEqual(result.model_calls, 2)
        self.assertIsNone(result.manifest["audio"][0]["measured_duration_frames"])
        correction = json.loads(model.calls[1].user_message)["correction"]
        self.assertEqual(correction["rejected_candidate"], raw)
        self.assertEqual(correction["findings"][0]["code"], "UNTRUSTED_AUDIO_MEASUREMENT")
        exhausted, calls = self.run_plan([raw, raw, corrected], max_model_calls=2, correction_limit=1)
        self.assertEqual(exhausted.outcome, "rejected")
        self.assertEqual(len(calls.calls), 2)
        self.assertIn("CORRECTION_EXHAUSTED", [issue.code for issue in exhausted.issues])

    def test_removing_measurement_does_not_hide_the_original_illegal_trim(self):
        candidate = json.loads(self.spoofed_response())
        candidate["manifest"]["audio"][0]["measured_duration_frames"] = None
        result, _ = self.run_plan([json.dumps(candidate)])
        self.assertEqual(result.outcome, "rejected")
        self.assertIn("ILLEGAL_TRIM", [issue.code for issue in result.issues])

    def test_narration_and_silence_reject_every_non_null_measurement(self):
        for index in (0, 1):
            for value in (720, 0, -1, True, False, "720", {}, []):
                with self.subTest(kind=self.candidate["manifest"]["audio"][index]["kind"], value=value):
                    candidate = copy.deepcopy(self.candidate)
                    candidate["manifest"]["audio"][index]["measured_duration_frames"] = value
                    result, _ = self.run_plan([json.dumps(candidate)])
                    self.assertEqual(result.outcome, "rejected")
                    self.assertIsNone(result.manifest)
                    findings = [issue for issue in result.issues if issue.code == "UNTRUSTED_AUDIO_MEASUREMENT"]
                    self.assertEqual(len(findings), 1)
                    self.assertEqual(findings[0].path, f"$.manifest.audio[{index}].measured_duration_frames")

    def test_provenance_labels_never_grant_measurement_authority(self):
        for provenance in ("hand_authored_fixture", "recorded_provider_response", "caller_supplied"):
            with self.subTest(provenance=provenance):
                result, _ = self.run_plan([self.spoofed_response()], provenance=provenance)
                self.assertEqual(result.outcome, "rejected")
                self.assertEqual(result.attempts[0].provenance, provenance)
                self.assertIn("UNTRUSTED_AUDIO_MEASUREMENT", [issue.code for issue in result.issues])

    def test_director_schema_is_versioned_without_changing_trusted_manifest_schema(self):
        result, model = self.run_plan([json.dumps(self.candidate)])
        self.assertEqual(result.outcome, "valid_draft")
        self.assertEqual(PROMPT_VERSION, "cutline.director.v3.2")
        self.assertEqual(model.calls[0].prompt_version, PROMPT_VERSION)
        current = model.calls[0].response_schema
        measured = current["properties"]["manifest"]["properties"]["audio"]["items"]["properties"]["measured_duration_frames"]
        self.assertEqual(measured, {"type": "null"})
        measured["type"] = "integer"
        self.assertEqual(response_json_schema()["properties"]["manifest"]["properties"]["audio"]["items"]["properties"]["measured_duration_frames"], {"type": "null"})
        trusted = manifest_json_schema()["properties"]["audio"]["items"]["properties"]["measured_duration_frames"]
        self.assertEqual(trusted["type"], ["integer", "null"])
        # The same measured manifest is still representable at the shared,
        # later-stage boundary; only model responses lose this authority.
        manifest = json.loads(self.spoofed_response())["manifest"]
        validation = parse_and_validate_manifest(json.dumps(manifest), capabilities=profiles())
        self.assertTrue(validation.valid, validation.issues)
        self.assertEqual(validation.manifest["audio"][0]["measured_duration_frames"], 720)

    def test_malformed_audio_shapes_remain_safe_validation_failures(self):
        for audio in (None, {}, 720, "audio", [None], [{}]):
            with self.subTest(audio=audio):
                candidate = copy.deepcopy(self.candidate)
                candidate["manifest"]["audio"] = audio
                result, _ = self.run_plan([json.dumps(candidate)])
                self.assertEqual(result.outcome, "rejected")
                self.assertIsNone(result.manifest)
                self.assertTrue(result.attempts[0].issues)


if __name__ == "__main__":
    unittest.main()
