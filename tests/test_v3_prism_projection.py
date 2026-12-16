"""Fixed #73 Interactions example. All replies and counters are hand-authored."""
from contextlib import redirect_stderr, redirect_stdout
import copy
from dataclasses import asdict, replace
from hashlib import sha256
import io
import json
import unittest
from unittest.mock import patch

from cutline.v3.api import API_VERSION
from cutline.v3.execution import canonical
from cutline.v3.provider_adapters import TransportRequest
from cutline.v3.provider_http import validate_request
from tools import v3_prism_projection as prism
from test_v3_director_execution import BridgeFixture
import test_v3_director_journal as journal


def synthetic(text):
    # A documented minimal shape. These integers test arithmetic only; there
    # was no token count request and these are not estimates of the text.
    return {"id": "fixture_prism_1", "object": "interaction", "model": prism.MODEL,
            "status": "completed", "service_tier": "standard",
            "steps": [{"type": "model_output", "content": [{"type": "text", "text": text}]}],
            "usage": {"total_cached_tokens": 0, "total_tool_use_tokens": 0, "total_input_tokens": 5000,
                      "total_output_tokens": 2500, "total_thought_tokens": 100, "total_tokens": 7600}}


class PrismProjectionTests(BridgeFixture, unittest.TestCase):
    def setUp(self):
        journal.DirectorJournalTests.setUp(self)  # no sockets, disposable account, live disabled
        self.setup_bridge()
        brief, self.control = prism.prism()
        self.sources = brief.pop("sources")
        self.brief = brief
        self.packet = json.loads((prism.FIXTURES / "prism-claims-v1.json").read_bytes())
        self.pin = json.loads((prism.FIXTURES / (prism.PROFILE + ".json")).read_bytes())

    def test_exact_bytes_reproduce_authenticated_saved_director_request_without_authority(self):
        control = canonical(self.control)
        ctx = self.post("/api/v3/director/contexts", {"request_id": "sources", "sources": self.sources})
        payload = self.payload(context=ctx, responses=[control])
        job = self.post("/api/v3/director/jobs", payload)
        self.assertEqual(job["state"], "valid_draft")
        evidence = self.service.view(job["job_id"], include_evidence=True)
        self.assertEqual((len(evidence["attempts"]), evidence["provider_requests"]), (1, 0))
        attempt = evidence["attempts"][0]
        request, result = prism.evaluate_fixture_interaction(canonical(synthetic(control)).encode())
        self.assertEqual(asdict(request), attempt["intent"]["request"])
        self.assertEqual(request.prompt_digest, self.packet["director_prompt_sha256"])
        self.assertEqual(attempt["response"]["sha256"], self.packet["control_response_sha256"])
        self.assertEqual(result.attempts[0].provenance, "hand_authored_fixture")
        self.assertEqual(result.outcome, "valid_draft")
        self.assertIn("SOURCE_REVIEW_REQUIRED", result.review_requirements)
        self.assertFalse(result.dispatch_authorized)
        raw = prism.body_bytes(request)
        self.assertEqual((len(raw), sha256(raw).hexdigest()), (self.pin["body_bytes"], self.pin["body_sha256"]))
        self.assertNotEqual(self.pin["body_sha256"], request.prompt_digest)
        self.assertEqual(prism.body_bytes(prism.evaluate(control)[0]), raw)
        # Validate the existing transport's depth, size, header and endpoint restrictions only.
        projected = TransportRequest("POST", self.pin["url"], prism.HEADERS, raw.decode(),
                                     "fixture-only", "fixture-only", 30, 524288)
        self.assertEqual(validate_request(projected), "create")
        denied = self.call("/api/v3/director/jobs", method="POST",
                           body={**payload, "request_id": "not-live", "api_version": API_VERSION, "mode": "live"})
        self.assertEqual((denied["status"], json.loads(denied["body"])["code"]), (409, "DIRECTOR_LIVE_DISABLED"))
        self.assertEqual((self.counts()["v3_runs"], self.counts()["budget_records"]), (0, 0))

    def test_projected_subset_preserves_full_system_contract_and_is_stateless_text_only(self):
        request, _ = prism.evaluate(canonical(self.control))
        body = json.loads(prism.body_bytes(request))
        self.assertEqual(set(body), {"input", "system_instruction", "generation_config", "model",
                                    "service_tier", "store", "background", "stream", "response_format"})
        self.assertEqual((body["model"], body["service_tier"]), ("gemini-3.8-flash", "standard"))
        self.assertTrue(all(body[k] is False for k in ("store", "background", "stream")))
        self.assertEqual(body["generation_config"], {"max_output_tokens": 8192, "thinking_level": "low",
                                                      "thinking_summaries": "none"})
        self.assertEqual(body["system_instruction"], request.system_message)
        self.assertEqual(json.loads(body["input"])["brief"]["sources"], self.packet["sources"])
        fmt = body["response_format"]
        self.assertEqual((fmt["type"], fmt["mime_type"]), ("text", "application/json"))
        for key in ("uniqueItems", "minLength", "maxLength", "pattern", "const", "$schema",
                    "minimum", "maximum", "minItems", "maxItems"):
            self.assertIn('"' + key + '":', request.response_schema_json)
            self.assertNotIn('"' + key + '":', canonical(fmt["schema"]))
        previous = json.loads((prism.FIXTURES / "prism-interactions-projection-v1.json").read_bytes())
        self.assertEqual(previous["director_prompt_sha256"], request.prompt_digest)
        self.assertNotEqual(previous["body_sha256"], self.pin["body_sha256"])
        self.assertLess(self.pin["body_bytes"], previous["body_bytes"])
        fields = fmt["schema"]["properties"]
        self.assertEqual(fields["response_version"], {"enum": ["cutline.director.response.v1"], "type": "string"})
        self.assertEqual(fields["claims"]["items"]["properties"]["basis"]["type"], "string")
        self.assertEqual(fields["manifest"]["properties"]["audio"]["items"]["properties"]
                         ["measured_duration_frames"], {"type": "null"})
        with self.assertRaises(ValueError):
            prism.body_bytes(replace(request, attempt=2))
        with self.assertRaises(ValueError):
            prism.body_bytes(replace(request, response_schema_json='{"unknown":true}'))
        with patch.object(prism, "OUTPUT_LIMIT", 8191), self.assertRaises(ValueError):
            prism.evaluate(canonical(self.control))

    def test_local_revalidation_rejects_unenforced_constraints_in_one_attempt(self):
        invalid = [('{"claims":[],"claims":[]}', "RESPONSE_JSON")]
        for field, value, code in (("source_ids", ["visible_light"] * 2, "CLAIM_REFERENCE"),
                                   ("source_ids", ["invented_source"], "CLAIM_REFERENCE"),
                                   ("event_ids", ["event_1"] * 2, "CLAIM_REFERENCE"),
                                   ("event_ids", [], "CLAIM_EVIDENCE"),
                                   ("statement", "x" * 2049, "CLAIM_CONTENT")):
            candidate = copy.deepcopy(self.control)
            candidate["claims"][0][field] = value
            invalid.append((canonical(candidate), code))
        candidate = copy.deepcopy(self.control)
        candidate["manifest"]["events"][0]["id"] = "9bad"
        invalid.append((canonical(candidate), "INVALID_IDENTIFIER"))
        candidate = copy.deepcopy(self.control)
        candidate["manifest"]["audio"][0]["measured_duration_frames"] = 720
        invalid.append((canonical(candidate), "UNTRUSTED_AUDIO_MEASUREMENT"))
        for text, code in invalid:
            with self.subTest(code=code):
                _, result = prism.evaluate_fixture_interaction(canonical(synthetic(text)).encode())
                self.assertEqual((result.outcome, result.model_calls), ("rejected", 1))
                self.assertIn(code, {i.code for i in result.issues})
                self.assertFalse(result.dispatch_authorized)

    def test_reversed_fact_is_still_held_not_automatically_fact_checked(self):
        text = canonical(self.control).replace(self.packet["control_line"], self.packet["contradiction"])
        self.assertEqual(sha256(text.encode()).hexdigest(), self.packet["contradiction_response_sha256"])
        _, result = prism.evaluate_fixture_interaction(canonical(synthetic(text)).encode())
        self.assertEqual(result.outcome, "valid_draft")
        self.assertIn("SOURCE_REVIEW_REQUIRED", result.review_requirements)
        self.assertFalse(result.dispatch_authorized)

    def test_thoughts_count_towards_the_combined_8192_limit(self):
        reply = synthetic(canonical(self.control))
        usage = reply["usage"]
        usage.update(total_thought_tokens=5692, total_tokens=13192)
        _, result = prism.evaluate_fixture_interaction(canonical(reply).encode())
        self.assertEqual(result.outcome, "valid_draft")
        usage.update(total_thought_tokens=5693, total_tokens=13193)
        with self.assertRaises(ValueError):
            prism.evaluate_fixture_interaction(canonical(reply).encode())

    def test_signed_thought_without_summary_is_held_without_disclosure_or_authority(self):
        # "none" suppresses summaries, not necessarily the signed thought step.
        # The signature is a dummy marker, not a claim about provider encoding.
        reply = synthetic(canonical(self.control))
        before = self.counts()
        for extra in ({}, {"summary": []}):
            with self.subTest(summary_present=bool(extra)):
                thought = {"type": "thought", "signature": "synthetic_marker", **extra}
                raw = canonical({**reply, "steps": [thought, *reply["steps"]]}).encode()
                captured = io.StringIO()
                with (patch.object(prism, "evaluate", side_effect=AssertionError("unexpected candidate")),
                      redirect_stdout(captured), redirect_stderr(captured), self.assertNoLogs(level="DEBUG"),
                      self.assertRaises(ValueError) as held):
                    prism.evaluate_fixture_interaction(raw)
                self.assertEqual(str(held.exception), "Expected one synthetic text response")
                self.assertEqual(captured.getvalue(), "")
                self.assertEqual(self.counts(), before)

    def test_ambiguous_or_unpriced_envelopes_never_reach_the_local_candidate(self):
        reply = synthetic(canonical(self.control))
        bad = [{"id": "wrong"}, {"model": "other"}, {"status": "incomplete"}, {"usage": {}},
               {"service_tier": "priority"}, {"steps": reply["steps"] * 2}, {"continuation_token": "more"},
               {"steps": [{"type": "model_output", "content": [{"type": "video"}]}]}]
        for changed in ({"total_tokens": 7599}, {"total_cached_tokens": 5}, {"total_input_tokens": True},
                        {"total_tool_use_tokens": 1}, {"extra_charge": 1},
                        {"total_input_tokens": 1048577, "total_tokens": 1051177}):
            bad.append({"usage": {**reply["usage"], **changed}})
        with patch.object(prism, "evaluate", side_effect=AssertionError("unexpected candidate")):
            for change in bad:
                with self.subTest(fields=list(change)), self.assertRaises(ValueError):
                    prism.evaluate_fixture_interaction(canonical({**reply, **change}).encode())
            for data in (b'{"id":"x","id":"y"}', b'{"id":NaN}', b'{', b'x' * 524289):
                with self.assertRaises(ValueError):
                    prism.evaluate_fixture_interaction(data)
